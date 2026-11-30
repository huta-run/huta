"""A full data volume, milestone D3 (docs/PLAN-data-files.md): a box's `huta data rm|prune`
outside the cleanable directories becomes a plan of kind data-rm. The manifest (a real walk on a
temporary tree, as an ordinary user: the uid drop is skipped there), the plan and its Telegram
text, the refusals, approval and its re-checks, the unit's work (stop, copy aside, delete only
what still matches, start), the outcomes, `huta data undo`, `huta data runs`, the sweep, and
reconcile's handling of an approved plan. Crashes after every step are in tests/test_crash.py
(DataDeleteCrash), on the same fixture."""

from __future__ import annotations

import dataclasses
import fcntl
import hashlib
import io
import json
import os
import shutil
import time
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from tests._util import app_toml, etc_copy, load
from tests.fakehost import FakeHost

from huta import cli, client, data as D, datafs as F, dataop as DO, datause as DU, proto
from huta import notify as N
from huta import recipe
from huta import store as S
from huta.cfg import ConfigError

SHA1 = "1" * 40
RLO = "‮"
OLD = time.time() - 30 * 86400


def data_req(action, **fields):
    return {"v": 1, "id": os.urandom(8).hex(), "op": "data", "project": "notes",
            "target": "prod", "action": action, **fields}


def inline(stack: ExitStack) -> None:
    """datafs's children run in this process (crash tests kill the process mid-copy): the
    confinement only opens the fds, there is no fork and no deadline."""
    def confine(root, uid, dev, keep, cpu=0, other=None, write=False):
        def c(_w):
            keep["fd"] = os.open(root, F.DIR_FLAGS)
            if other is not None:
                keep["dst"] = os.open(other, F.DIR_FLAGS)
        return c

    def in_child(fn, timeout, confine=None, max_answer=0):
        if confine is not None:
            confine(None)
        return json.loads(json.dumps(fn()))          # the fds stay open: a test leaks two
    stack.enter_context(mock.patch.object(F, "_confine", confine))
    stack.enter_context(mock.patch.object(F, "in_child", in_child))


class Fixture:
    """notes/prod with release r1 live on the fake host, a real directory as its volume, a
    backup directory, and a tree to delete in."""

    def __init__(self, stack: ExitStack, inline_children: bool = False):
        self.h = FakeHost()
        stack.callback(self.h.close)
        self.h.platform = dataclasses.replace(
            self.h.platform, backup={"dir": self.h.root / "backup", "ship": ["/bin/true"]},
            pull={**(self.h.platform.pull or {}), "container": "dev"})
        self.registry = dict(self.h.registry)
        self.project = self.registry["notes"]
        self.t = self.project.targets["prod"]
        self.where = self.h.platform.state_dir / "data" / "notes" / "prod"
        self.where.mkdir(parents=True)
        self.outside = self.h.root / "outside.txt"
        self.outside.write_text("not yours\n")
        self.tree()
        stack.enter_context(mock.patch.object(D, "mounted", lambda where: Path(where) == self.where))
        stack.enter_context(mock.patch.object(D, "volume_dev", lambda where: os.stat(where).st_dev))
        stack.enter_context(mock.patch.object(cli, "say", lambda *_a, **_k: None))
        self.sent: list[str] = []
        stack.enter_context(mock.patch.object(
            N, "send", lambda platform, st, text, timeout=15: self.sent.append(text) or True))
        if inline_children:
            inline(stack)
        stack.enter_context(self.h.patched())
        self.r1 = self.h.plan(self.project, self.t, app_toml("notes"), SHA1)
        assert self.h.release(self.project, self.t, self.r1) == S.LIVE
        self.st = self.h.store()
        stack.callback(self.st.db.close)
        self.started: list[str] = []

    def tree(self) -> None:
        w = self.where
        (w / "uploads" / "tmp-import" / "sub").mkdir(parents=True)
        (w / "uploads" / "pipes").mkdir()
        (w / "logs").mkdir()
        (w / "lost+found").mkdir()
        (w / "uploads" / "tmp-import" / "a.bin").write_bytes(os.urandom(200_000))
        (w / "uploads" / "tmp-import" / "b.bin").write_bytes(os.urandom(100_000))
        (w / "uploads" / "tmp-import" / "sub" / "c.txt").write_text("c\n")
        (w / "uploads" / "tmp-import" / f"x{RLO}<b>.bin").write_bytes(b"x" * 3000)
        os.symlink(self.outside, w / "uploads" / "tmp-import" / "out-link")
        os.chmod(w / "uploads" / "tmp-import" / "b.bin", 0o640)
        (w / "uploads" / "keep.bin").write_bytes(b"k" * 1000)
        os.mkfifo(w / "uploads" / "pipes" / "pipe")
        for name in ("a.log", "b.log", "new.log"):
            (w / "logs" / name).write_text(f"{name}\n")
        for name in ("a.log", "b.log"):
            os.utime(w / "logs" / name, (OLD, OLD))

    def contents(self, below: str = "uploads/tmp-import") -> dict:
        """path → bytes (files) or "-> target" (symlinks), below a directory of the volume."""
        out = {}
        for p in sorted((self.where / below).rglob("*")):
            rel = str(p.relative_to(self.where))
            if p.is_symlink():
                out[rel] = "-> " + os.readlink(p)
            elif p.is_file():
                out[rel] = p.read_bytes()
        return out

    def ask(self, action, box="dev", **fields):
        req = proto.parse(json.dumps(data_req(action, **fields)).encode())
        return cli.handle_request(self.h.platform, self.registry, self.st, req, "pull", box)

    def plan(self, paths=("uploads/tmp-import/",)) -> str:
        return self.ask("rm", paths=list(paths))["plan"]

    def approve(self, pid: str, via: str = "on the host") -> int:
        with mock.patch.object(DO, "_start_unit", lambda platform, t, p: self.started.append(p)), \
                mock.patch.object(DO, "run_lock_held", lambda platform, p: True):
            return cli._approve_plan(self.h.platform, self.registry, self.st, pid, via)

    def run(self, pid: str) -> int:
        return DO.run_op(self.h.platform, self.registry, self.st, pid, lambda _m: None)

    def row(self, pid):
        return self.st.plan_row(pid)

    def undo_files(self, pid) -> Path:
        return DO.undo_dir(self.h.platform, "notes", "prod", pid) / "files"

    def events(self, kind):
        return [r["msg"] for r in self.st.db.execute(
            "SELECT msg FROM events WHERE kind=? ORDER BY id", (kind,)).fetchall()]

    def set_data(self, **kw):
        t = dataclasses.replace(self.t, data={**self.t.data, **kw})
        self.t = t
        self.project = dataclasses.replace(self.project, targets={**self.project.targets, "prod": t})
        self.registry["notes"] = self.project


class Base(unittest.TestCase):
    inline_children = False

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.f = Fixture(self.stack, self.inline_children)


class Hardening(Base):
    """Codex's review of D3."""

    def test_children_die_with_their_parent(self):
        def pdeathsig():
            import ctypes
            v = ctypes.c_int(0)
            F._LIBC.prctl(2, ctypes.byref(v), 0, 0, 0)          # PR_GET_PDEATHSIG
            return {"sig": v.value, "ppid": os.getppid()}
        ans = F.in_child(pdeathsig, 10, confine=F.close_fds)
        self.assertEqual(ans, {"sig": 9, "ppid": os.getpid()})

    def test_the_plan_records_and_rechecks_the_transport(self):
        f = self.f
        pid = f.plan()
        self.assertEqual(json.loads(f.row(pid)["plan"])["transport"], "pull")
        f.h.platform = dataclasses.replace(f.h.platform, pull={"container": "other"})
        with self.assertRaisesRegex(ConfigError, "box dev is not the configured pull container"):
            f.approve(pid)
        self.assertEqual(f.row(pid)["state"], S.SUPERSEDED)
        req = proto.parse(json.dumps(data_req("rm", paths=["uploads/keep.bin"])).encode())
        with self.assertRaisesRegex(ConfigError, "^there is no push transport on this host"):
            cli.handle_request(f.h.platform, f.registry, f.st, req, "push", "dev")
        with mock.patch.object(DO, "authorized", lambda *a: None):
            f.h.platform = dataclasses.replace(f.h.platform, pull={"container": "dev"})
            pid = f.plan()
            f.approve(pid)
        f.h.platform = dataclasses.replace(f.h.platform, pull={"container": "other"})
        self.assertEqual(f.run(pid), 1)                            # checked again in the unit
        self.assertEqual(f.row(pid)["state"], "failed")
        self.assertTrue((f.where / "uploads" / "tmp-import" / "a.bin").exists())

    def test_push_needs_enrollment(self):
        import types
        from huta import accounts as A
        f = self.f
        plat = types.SimpleNamespace(pull={}, push={"ssh_host": "h"},
                                     secrets_dir=f.h.root / "secrets")
        with mock.patch.object(A, "HOME_ROOT", f.h.root / "ssh"):
            self.assertIn("no longer enrolled", DO.authorized(plat, f.project, "dev", "push"))
            (f.h.root / "ssh" / "dev" / ".ssh").mkdir(parents=True)
            (f.h.root / "ssh" / "dev" / ".ssh" / "authorized_keys").write_text("k\n")
            (f.h.root / "secrets" / "registry").mkdir(parents=True)
            (f.h.root / "secrets" / "registry" / "dev").write_text("pw")
            self.assertIsNone(DO.authorized(plat, f.project, "dev", "push"))
        self.assertIn("no transport", DO.authorized(plat, f.project, "dev", None))

    def test_the_undo_tree_is_fsynced_up_to_the_backup_root(self):
        f = self.f
        seen = []
        real = DO._fsync_dir
        with mock.patch.object(DO, "_fsync_dir", lambda d: seen.append(Path(d)) or real(d)):
            pid = f.plan()
            f.approve(pid)
            f.run(pid)
        u = DO.undo_dir(f.h.platform, "notes", "prod", pid)
        for d in (u / "files", u, u.parent, u.parent.parent, u.parent.parent.parent,
                  f.h.platform.backup["dir"]):
            self.assertIn(Path(d), seen)

    def done(self):
        pid = self.f.plan()
        self.f.approve(pid)
        self.assertEqual(self.f.run(pid), 0)
        return pid

    def test_undo_never_unlinks_an_app_file(self):
        f = self.f
        pid = self.done()
        (f.where / "uploads" / "tmp-import").mkdir()
        for i in range(8):
            (f.where / "uploads" / "tmp-import" / f".huta-undo-{pid}.{i}").write_text("app\n")
        for tmpfile in (True, False):
            with self.subTest(tmpfile=tmpfile), mock.patch.object(F, "USE_TMPFILE", tmpfile):
                for p in (f.where / "uploads" / "tmp-import").glob("*.bin"):
                    p.unlink()
                DO.undo(f.h.platform, f.registry, f.st, pid, lambda _m: None)
                for i in range(8):
                    self.assertEqual((f.where / "uploads" / "tmp-import" /
                                      f".huta-undo-{pid}.{i}").read_text(), "app\n")
                self.assertTrue((f.where / "uploads" / "tmp-import" / "a.bin").exists())
                left = [p.name for p in (f.where / "uploads" / "tmp-import").iterdir()
                        if p.name.startswith(".huta-undo-") and not p.name.startswith(
                            f".huta-undo-{pid}.")]
                self.assertEqual(left, [])

    def test_directories_that_cant_come_back_are_skipped_and_said(self):
        f = self.f
        pid = self.done()
        (f.where / "uploads" / "tmp-import").mkdir()
        (f.where / "uploads" / "tmp-import" / "sub").write_text("a file now\n")
        out = io.StringIO()
        DO.undo(f.h.platform, f.registry, f.st, pid, lambda m: out.write(m + "\n"))
        text = out.getvalue()
        self.assertIn("4 files put back", text)
        self.assertIn("2 skipped", text)
        self.assertIn("skipped uploads/tmp-import/sub: a file or symlink is where its "
                      "directory was", text)
        self.assertIn("skipped uploads/tmp-import/sub/c.txt:", text)
        self.assertIn("2 skipped (2 in the way)", f.events("data-undo")[-1])

    def test_undo_keeps_the_site_stopped_while_its_child_lives(self):
        f = self.f
        pid = self.done()
        with mock.patch.object(F, "put_back", mock.Mock(side_effect=F.DataFsError("timeout"))), \
                mock.patch.object(F, "children_gone", lambda timeout=60: False), \
                self.assertRaisesRegex(ConfigError, "its child process has not ended, so the "
                                                    "site stays stopped"):
            DO.undo(f.h.platform, f.registry, f.st, pid, lambda _m: None)
        self.assertEqual(f.h.running(f.t), {})
        self.assertEqual(recipe._phase_get(f.h.platform, f.t)["op"], "undo")
        f.h.reconcile(f.project, f.t)                            # once it is gone
        self.assertEqual(f.h.running(f.t), {"a": SHA1})
        self.assertIsNone(recipe._phase_get(f.h.platform, f.t))

    def test_the_unit_keeps_the_site_stopped_while_its_child_lives(self):
        f = self.f
        pid = f.plan()
        f.approve(pid)
        with mock.patch.object(F, "delete_exact", mock.Mock(side_effect=F.DataFsError("timeout"))), \
                mock.patch.object(F, "children_gone", lambda timeout=60: False):
            self.assertEqual(f.run(pid), 1)
        self.assertEqual(f.row(pid)["state"], S.NEEDS_HUMAN)       # the outcome is recorded
        self.assertEqual(f.h.running(f.t), {})
        DO.run_op(f.h.platform, f.registry, f.st, pid, lambda _m: None, finish=True)
        self.assertEqual(f.h.running(f.t), {"a": SHA1})          # the unit's ExecStopPost
        self.assertFalse((DO.ops_dir(f.h.platform, pid) / "needs-start").exists())

    def test_children_gone(self):
        self.assertTrue(F.children_gone(0))
        with F._KILLED_LOCK:
            F._KILLED.add(-5)
        try:
            self.assertFalse(F.children_gone(0.3))
        finally:
            with F._KILLED_LOCK:
                F._KILLED.discard(-5)


class Registry(unittest.TestCase):
    def setUp(self):
        self.etc = etc_copy()
        self.addCleanup(shutil.rmtree, self.etc, True)

    def edit(self, new):
        f = self.etc / "projects.d" / "notes.toml"
        f.write_text(f.read_text().replace('concurrent = true }', f'concurrent = true, {new} }}'))
        return load(self.etc)[1]["notes"].targets["prod"]

    def test_default_is_not_written(self):
        t = load(self.etc)[1]["notes"].targets["prod"]
        self.assertNotIn("rm", t.data)
        self.assertTrue(D.rm(t))
        self.assertNotIn("rm", self.edit("rm = true").data)

    def test_off(self):
        t = self.edit("rm = false")
        self.assertIs(t.data["rm"], False)
        self.assertFalse(D.rm(t))

    def test_refused(self):
        with self.assertRaisesRegex(ConfigError, "data.rm must be true or false"):
            self.edit('rm = "yes"')


class Manifest(unittest.TestCase):
    """datafs.manifest on a real tree."""

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.f = Fixture(self.stack)

    def test_rm_lists_files_then_dirs_after_their_content(self):
        m = F.manifest(self.f.where, "rm", [["uploads", "tmp-import"]])
        paths = [e["p"] for e in m["entries"]]
        self.assertEqual(paths[-1], "uploads/tmp-import")
        self.assertLess(paths.index("uploads/tmp-import/sub/c.txt"),
                        paths.index("uploads/tmp-import/sub"))
        self.assertEqual({e["t"] for e in m["entries"]}, {"f", "l", "d"})
        link = next(e for e in m["entries"] if e["p"].endswith("out-link"))
        self.assertEqual(link["t"], "l")                          # listed as itself
        self.assertIn(f"uploads/tmp-import/x{RLO}<b>.bin", paths)  # the exact name
        a = next(e for e in m["entries"] if e["p"].endswith("a.bin"))
        s = os.lstat(self.f.where / "uploads/tmp-import/a.bin")
        self.assertEqual((a["dev"], a["ino"], a["size"], a["mtime_ns"]),
                         (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns))

    def test_a_fifo_is_never_listed_and_keeps_its_dir(self):
        m = F.manifest(self.f.where, "rm", [["uploads", "pipes"]])
        self.assertEqual(m["entries"], [])
        self.assertEqual(m["other"], 1)

    def test_prune_keeps_new_files_and_the_dir(self):
        m = F.manifest(self.f.where, "prune", [["logs"]], older_than=86400, glob="*.log")
        self.assertEqual(sorted(e["p"] for e in m["entries"]), ["logs/a.log", "logs/b.log"])
        self.assertEqual(m["kept"], 1)

    def test_the_cap(self):
        with self.assertRaisesRegex(F.DataFsError, "more than 3 entries|more than 20 000"):
            F.manifest(self.f.where, "rm", [["uploads"]], entries=3)

    def test_missing(self):
        m = F.manifest(self.f.where, "rm", [["nope"], ["uploads", "nope", "x"]])
        self.assertEqual((m["entries"], m["missing"]), ([], 2))


class Request(Base):
    def test_a_plan_not_a_delete(self):
        before = self.f.contents()
        a = self.f.ask("rm", paths=["uploads/tmp-import/"])
        pid = a["plan"]
        self.assertEqual(self.f.contents(), before)               # nothing deleted
        text = a["text"]
        self.assertTrue(text.startswith("notes/prod data rm: uploads/tmp-import/\nPLANNED: plan "
                                        f"{pid} asks the owner to delete 5 files and 2 "
                                        "directories, "), text)
        self.assertIn(f"huta data runs notes prod", text)
        self.assertIn("the operator can put them back for 7 days", text)
        row = self.f.row(pid)
        self.assertEqual((row["kind"], row["state"]), ("data-rm", S.PLANNED))
        plan = json.loads(row["plan"])
        mf = DO.ops_dir(self.f.h.platform, pid) / "manifest.json"
        self.assertEqual(mf.stat().st_mode & 0o777, 0o600)
        self.assertEqual(hashlib.sha256(mf.read_bytes()).hexdigest(), plan["manifest_sha256"])
        self.assertEqual((plan["files"], plan["dirs"], plan["box"], plan["live"]),
                         (5, 2, "dev", self.f.r1))
        self.assertEqual(plan["request"], {"action": "rm", "paths": ["uploads/tmp-import/"],
                                           "older_than": None, "glob": None})
        self.assertEqual(plan["largest"][0], "uploads/tmp-import/a.bin")
        ev = self.f.events("data-rm-plan")
        self.assertRegex(ev[0], r"^box dev \(pull\): rm outside cleanable: 5 files, 2 dirs, \d+ "
                                r"bytes, manifest [0-9a-f]{12}, [\d.]+ s$")
        self.assertNotIn("tmp-import", ev[0])                     # counts, never names

    def test_telegram(self):
        pid = self.f.plan()
        text = N.render_plan(self.f.st, pid)
        lines = text.split("\n")
        self.assertEqual(lines[0], f"🗑 DATA DELETE <b>notes → prod</b>  ·  <code>{pid}</code>")
        self.assertTrue(lines[1].startswith("⚠️ DATA DELETE notes → prod: 5 files, "), lines[1])
        self.assertIn("largest uploads/tmp-import/a.bin, uploads/tmp-import/b.bin, ", lines[1])
        digest = json.loads(self.f.row(pid)["plan"])["manifest_sha256"]
        self.assertIn(f"; manifest {digest[:12]}; the site stops for the delete; the files are "
                      f"copied aside first (undo: huta data undo {pid})", lines[1])
        self.assertEqual(lines[2], "asked by box dev (pull): rm uploads/tmp-import/ · and 2 "
                                   "directories left empty")
        self.assertIn("uploads/tmp-import/x\\u202e&lt;b&gt;.bin · ", text)   # escaped twice
        self.assertNotIn(RLO, text)
        self.assertNotIn("<b>.bin", text)
        self.assertIn(f"<code>sudo huta approve {pid}</code>", text)
        self.assertNotIn("--confirm-data-loss", text)

    def test_buttons_say_delete(self):
        self.assertIn('"data-rm": "✅ Delete (copied aside first)"',
                      Path(N.__file__).read_text())

    def test_names_pass_the_gate(self):
        with mock.patch.object(DU.Namer, "__call__", lambda self, n: "‹gated›"):
            pid = self.f.plan()
        plan = json.loads(self.f.row(pid)["plan"])
        self.assertEqual(plan["largest"], ["‹gated›"] * 3)
        self.assertFalse([x for x in plan["lines"] if "tmp-import" in x])

    def test_one_open_plan_per_target(self):
        pid = self.f.plan()
        with self.assertRaisesRegex(ConfigError, f"^a delete plan of notes/prod is open: {pid} "
                                                 "waits for the owner"):
            self.f.plan(["uploads/keep.bin"])
        # Past its 30 minutes it is superseded and the next request goes through.
        self.f.st.db.execute("UPDATE plans SET created=? WHERE id=?", (time.time() - 1900, pid))
        pid2 = self.f.plan(["uploads/keep.bin"])
        self.assertEqual(self.f.row(pid)["state"], S.SUPERSEDED)
        self.assertEqual(self.f.row(pid2)["state"], S.PLANNED)

    def test_dry_run_makes_no_plan(self):
        text = self.f.ask("rm", paths=["uploads/tmp-import/"], dry_run=True)["text"]
        self.assertIn("DRY RUN: no plan was made", text)
        self.assertIn("5 files and 2 directories", text)
        self.assertEqual(self.f.st.db.execute("SELECT COUNT(*) FROM plans").fetchone()[0], 0)

    def test_prune_outside(self):
        a = self.f.ask("prune", dir="logs/", older_than="7d", glob="*.log")
        plan = json.loads(self.f.row(a["plan"])["plan"])
        self.assertEqual((plan["files"], plan["dirs"]), (2, 0))
        self.assertEqual(plan["request"]["older_than"], 7 * 86400)
        self.assertIn("asked by box dev (pull): prune logs/ older than 7d, names '*.log'",
                      plan["lines"])

    def test_refusals(self):
        f = self.f
        cases = [
            (["uploads/pipes/"], "^notes/prod data rm: uploads/pipes/\nnothing to delete: "
                                 "nothing there matches\nnote: 1 entries are not files"),
            (["nope/"], "nothing to delete: none of the paths exist"),
            (["lost+found"], "lost\\+found is the filesystem's own"),
        ]
        for paths, msg in cases:
            with self.subTest(paths=paths), self.assertRaisesRegex(ConfigError, msg):
                f.ask("rm", paths=paths)
        real = F.manifest
        with mock.patch.object(F, "manifest", lambda *a, **k: real(*a, **k, entries=3)), \
                self.assertRaisesRegex(ConfigError, "covers more than 20 000 entries; narrow it"):
            f.ask("rm", paths=["uploads/"])
        self.assertIn("refused (too many)", f.events("data-rm")[-1])
        f.set_data(rm=False)
        with self.assertRaisesRegex(ConfigError, "^deletes outside the cleanable directories are "
                                                 "off for notes/prod \\(the registry's data.rm\\)"):
            f.ask("rm", paths=["uploads/tmp-import/"])
        f.set_data(rm=True, maint=False)              # maint is for cleanable dirs only
        pid = f.plan()
        self.assertEqual(f.row(pid)["state"], S.PLANNED)
        f.st.plan_transition(pid, S.PLANNED, S.REJECTED, "test")
        with mock.patch.object(DO, "room_needed", lambda size: 1 << 62), \
                self.assertRaisesRegex(ConfigError, "^the backup directory has .* free, too "
                                                    "little to copy .* aside; ask the operator$"):
            f.plan()
        f.h.platform = dataclasses.replace(f.h.platform, backup={})
        with self.assertRaisesRegex(ConfigError, "^nowhere to copy the files aside; ask the "
                                                 "operator$"):
            f.plan()
        self.assertTrue((f.where / "uploads" / "tmp-import" / "a.bin").exists())

    def test_busy_data_lock(self):
        fd = self.f.st.acquire("notes", "_data-prod")
        try:
            with self.assertRaisesRegex(ConfigError, "a data operation of notes/prod is running"):
                self.f.plan()
        finally:
            os.close(fd)


class Approve(Base):
    def test_approve_starts_the_unit(self):
        pid = self.f.plan()
        self.assertEqual(self.f.approve(pid), 0)
        self.assertEqual(self.f.started, [pid])
        self.assertEqual(self.f.row(pid)["state"], S.APPROVED)
        self.assertIn("🔄 approved: the site is stopped", N.render_plan(self.f.st, pid))

    def test_unit_argv(self):
        seen = []
        with mock.patch.object(DO.subprocess, "run", lambda argv, **k: seen.append(argv) or
                               mock.Mock(returncode=0, stdout="", stderr="")):
            self.assertIsNone(DO._start_unit(self.f.h.platform, self.f.t, "0123abcd"))
        self.assertEqual(seen[0][:4], ["systemd-run", "--unit=huta-dataop_notes_prod",
                                       "--collect", "--quiet"])
        self.assertIn("--property=ExecStopPost=-/usr/local/sbin/huta data run-op 0123abcd "
                      "--finish", seen[0])
        self.assertEqual(seen[0][-4:], ["/usr/local/sbin/huta", "data", "run-op", "0123abcd"])

    def test_a_unit_that_never_takes_its_lock_fails_the_plan(self):
        pid = self.f.plan()
        with mock.patch.object(DO, "_start_unit", lambda *a: "Failed to start"), \
                self.assertRaisesRegex(ConfigError, "the delete did not start: Failed to start"):
            cli._approve_plan(self.f.h.platform, self.f.registry, self.f.st, pid, "on the host")
        self.assertEqual(self.f.row(pid)["state"], "failed")

    def test_stale_plans_are_superseded(self):
        f = self.f
        for how, msg in (
                ("manifest", "the manifest changed since planning"),
                ("rm", "deletes outside cleanable directories were turned off"),
                ("box", "box dev is no longer granted notes"),
                ("live", "a release went live since the delete was planned")):
            with self.subTest(how=how):
                pid = f.plan()
                if how == "manifest":
                    mf = DO.ops_dir(f.h.platform, pid) / "manifest.json"
                    mf.write_bytes(mf.read_bytes().replace(b'"size": 3000', b'"size": 3001'))
                elif how == "rm":
                    f.set_data(rm=False)
                elif how == "box":
                    f.project = dataclasses.replace(f.project, boxes=[])
                    f.registry["notes"] = f.project
                else:
                    f.st.set_live("notes", "prod", f.st.new_release(
                        project="notes", target="prod", sha="9" * 40, image_id="i",
                        image_tag="t", app_toml=json.dumps(app_toml("notes")), plan={},
                        plan_hash="0" * 64, built_by="test"), "a")
                with self.assertRaisesRegex(ConfigError, msg):
                    if how == "live":
                        # (cli._approve_plan's reconcile would put the serving r1 back live)
                        DO.approve(f.h.platform, f.st, f.project, f.t, pid,
                                   json.loads(f.row(pid)["plan"]), "on the host", lambda _m: None)
                    else:
                        f.approve(pid)
                self.assertEqual(f.row(pid)["state"], S.SUPERSEDED)
                self.assertFalse(DO.ops_dir(f.h.platform, pid).exists())
                f.set_data(rm=True)
                f.project = dataclasses.replace(f.project, boxes=["dev"])
                f.registry["notes"] = f.project
                f.st.set_live("notes", "prod", f.r1, "a")

    def test_expired(self):
        pid = self.f.plan()
        self.f.st.db.execute("UPDATE plans SET created=? WHERE id=?", (time.time() - 1900, pid))
        with self.assertRaisesRegex(ConfigError, "plan expired"):
            self.f.approve(pid)
        self.assertEqual(self.f.row(pid)["state"], S.SUPERSEDED)


class Run(Base):
    def test_the_whole_delete(self):
        f = self.f
        before = f.contents()
        pid = f.plan()
        f.approve(pid)
        seen = {}
        real_copy = F.copy_aside

        def copy(*a, **k):
            seen["running"] = f.h.running(f.t)                 # the writers are stopped
            seen["phase"] = recipe._phase_get(f.h.platform, f.t)
            return real_copy(*a, **k)
        with mock.patch.object(F, "copy_aside", copy):
            self.assertEqual(f.run(pid), 0)
        self.assertEqual(seen["running"], {})
        self.assertEqual((seen["phase"]["stage"], seen["phase"]["step"]), ("data-op", "copying"))
        self.assertEqual(f.h.running(f.t), {"a": SHA1})          # started again
        self.assertIsNone(recipe._phase_get(f.h.platform, f.t))
        self.assertFalse((f.where / "uploads" / "tmp-import").exists())
        self.assertTrue((f.where / "uploads" / "keep.bin").exists())
        self.assertTrue(f.outside.exists())                       # the link went, not its target
        row = f.row(pid)
        self.assertEqual(row["state"], "applied")
        msg = f.events("applied")[-1]
        self.assertRegex(msg, r"^deleted 5 files and 2 directories \([\d.]+ \S+ unlinked, free "
                              r"space [+−][\d.]+ \S+\); 0 changed and skipped, 0 missing; undo: "
                              f"huta data undo {pid} \\(until ")
        # The undo copy holds every file, byte for byte, with its mtime.
        u = f.undo_files(pid)
        for rel, content in before.items():
            p = u / rel
            got = ("-> " + os.readlink(p)) if p.is_symlink() else p.read_bytes()
            self.assertEqual(got, content, rel)
        self.assertEqual([e for e in ("data-op-start", "data-op-copied", "data-op-deleted",
                                      "data-op-end") if not f.events(e)], [])
        self.assertIn("✅ applied — deleted 5 files", N.render_plan(f.st, pid))

    def test_changed_files_are_kept(self):
        f = self.f
        pid = f.plan()
        f.approve(pid)
        (f.where / "uploads" / "tmp-import" / "b.bin").write_bytes(b"rewritten")
        (f.where / "uploads" / "tmp-import" / "sub" / "new.txt").write_text("new\n")
        self.assertEqual(f.run(pid), 0)
        self.assertEqual((f.where / "uploads" / "tmp-import" / "b.bin").read_bytes(), b"rewritten")
        self.assertTrue((f.where / "uploads" / "tmp-import" / "sub" / "new.txt").exists())
        self.assertFalse((f.where / "uploads" / "tmp-import" / "a.bin").exists())
        self.assertFalse((f.undo_files(pid) / "uploads" / "tmp-import" / "b.bin").exists())
        self.assertIn("1 changed and skipped", f.events("applied")[-1])

    def test_no_room_fails_before_anything_is_deleted(self):
        f = self.f
        before = f.contents()
        pid = f.plan()
        f.approve(pid)
        with mock.patch.object(DO, "room_needed", lambda size: 1 << 62):
            self.assertEqual(f.run(pid), 1)
        self.assertEqual(f.row(pid)["state"], "failed")
        self.assertRegex(f.events("failed")[-1], r"^the backup directory has .* free, too little "
                                                  r"to copy .* aside; nothing was deleted$")
        self.assertEqual(f.contents(), before)
        self.assertEqual(f.h.running(f.t), {"a": SHA1})
        self.assertIsNone(recipe._phase_get(f.h.platform, f.t))

    def test_a_failure_while_deleting_is_needs_human(self):
        f = self.f
        pid = f.plan()
        f.approve(pid)
        with mock.patch.object(F, "delete_exact", mock.Mock(side_effect=F.DataFsError("timeout"))):
            self.assertEqual(f.run(pid), 1)
        self.assertEqual(f.row(pid)["state"], S.NEEDS_HUMAN)
        self.assertIn(f"after deleting started; the undo copy holds every matched file (huta "
                      f"data undo {pid})", f.events(S.NEEDS_HUMAN)[-1])
        self.assertTrue(f.undo_files(pid).is_dir())
        self.assertEqual(f.h.running(f.t), {"a": SHA1})

    def test_the_stopped_marker_is_respected(self):
        f = self.f
        pid = f.plan()
        f.approve(pid)
        with mock.patch.object(cli, "ctx", lambda name: (f.h.platform, f.project, f.st)):
            import argparse
            cli.cmd_stop(argparse.Namespace(project="notes", target="prod"))
        self.assertEqual(f.run(pid), 0)
        self.assertEqual(f.h.running(f.t), {})
        self.assertIn("the target stays stopped", f.events("applied")[-1])

    def test_a_plan_decided_meanwhile_is_left(self):
        f = self.f
        pid = f.plan()
        f.approve(pid)
        f.st.plan_transition(pid, S.APPROVED, "failed", "test")
        self.assertEqual(f.run(pid), 0)
        self.assertTrue((f.where / "uploads" / "tmp-import" / "a.bin").exists())

    def test_finish_reconciles_only_when_needed(self):
        f = self.f
        pid = f.plan()
        f.approve(pid)
        calls = []
        with mock.patch.object(recipe, "reconcile", lambda *a: calls.append(1)):
            DO.run_op(f.h.platform, f.registry, f.st, pid, lambda _m: None, finish=True)
        self.assertEqual(len(calls), 1)                           # still approved: recover
        f.run(pid)
        with mock.patch.object(recipe, "reconcile", lambda *a: calls.append(1)):
            DO.run_op(f.h.platform, f.registry, f.st, pid, lambda _m: None, finish=True)
        self.assertEqual(len(calls), 1)                           # applied: nothing to do


class Reconcile(Base):
    def test_an_approved_plan_whose_unit_holds_its_lock_is_left(self):
        f = self.f
        pid = f.plan()
        f.approve(pid)
        fd = os.open(DO._lock_path(f.h.platform, pid), os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            f.h.reconcile(f.project, f.t)
            self.assertEqual(f.row(pid)["state"], S.APPROVED)
        finally:
            os.close(fd)
        f.h.reconcile(f.project, f.t)
        self.assertEqual(f.row(pid)["state"], "failed")
        self.assertEqual(f.events("failed")[-1], "interrupted before anything was deleted "
                                                 "(reconcile)")

    def test_an_unknown_step_after_deleting_is_needs_human(self):
        f = self.f
        pid = f.plan()
        f.approve(pid)
        DO._phase(f.h.platform, f.t, pid, "deleting", stopped=[])
        f.h.reconcile(f.project, f.t)
        self.assertEqual(f.row(pid)["state"], S.NEEDS_HUMAN)
        self.assertIsNone(recipe._phase_get(f.h.platform, f.t))

    def test_other_mutations_wait_for_the_phase(self):
        f = self.f
        pid = f.plan()
        f.approve(pid)
        DO._phase(f.h.platform, f.t, pid, "copying", stopped=[])
        with self.assertRaisesRegex(ConfigError, "was interrupted"):
            f.ask("rm", paths=["uploads/keep.bin"])


class Undo(Base):
    def deleted(self):
        pid = self.f.plan()
        self.f.approve(pid)
        self.assertEqual(self.f.run(pid), 0)
        return pid

    def undo(self, pid):
        out = io.StringIO()
        DO.undo(self.f.h.platform, self.f.registry, self.f.st, pid,
                lambda m: out.write(m + "\n"))
        return out.getvalue()

    def test_undo_puts_everything_back(self):
        f = self.f
        before = f.contents()
        modes = {r: (f.where / r).lstat().st_mode for r in before}
        mtimes = {r: (f.where / r).lstat().st_mtime_ns for r in before
                  if not (f.where / r).is_symlink()}
        pid = self.deleted()
        text = self.undo(pid)
        self.assertIn(f"notes/prod undo of {pid}: 5 files put back, 2 directories made, "
                      "0 skipped", text)
        self.assertEqual(f.contents(), before)
        self.assertEqual({r: (f.where / r).lstat().st_mode for r in before}, modes)
        self.assertEqual({r: (f.where / r).lstat().st_mtime_ns for r in mtimes}, mtimes)
        self.assertEqual(f.h.running(f.t), {"a": SHA1})
        self.assertEqual(len(f.events("data-undo")), 2)
        self.assertEqual(list((f.where / "uploads" / "tmp-import").glob(".huta-undo-*")), [])

    def test_undo_never_replaces(self):
        f = self.f
        pid = self.deleted()
        (f.where / "uploads" / "tmp-import").mkdir()
        (f.where / "uploads" / "tmp-import" / "a.bin").write_bytes(b"new app data")
        text = self.undo(pid)
        self.assertIn("4 files put back", text)
        self.assertIn("skipped uploads/tmp-import/a.bin: something has that name now", text)
        self.assertEqual((f.where / "uploads" / "tmp-import" / "a.bin").read_bytes(),
                         b"new app data")
        self.assertIn("0 files put back", self.undo(pid))         # again: all there

    def test_undo_refusals(self):
        pid = self.f.plan()
        with self.assertRaisesRegex(ConfigError, "is planned: nothing was deleted"):
            self.undo(pid)
        with self.assertRaisesRegex(ConfigError, "no data delete plan"):
            self.undo("ffffffff")
        self.f.st.plan_transition(pid, S.PLANNED, S.REJECTED, "test")
        pid = self.deleted()
        shutil.rmtree(DO.undo_dir(self.f.h.platform, "notes", "prod", pid))
        with self.assertRaisesRegex(ConfigError, "the undo copy of .* is gone"):
            self.undo(pid)

    def test_cli(self):
        import argparse
        pid = self.deleted()
        out = io.StringIO()
        with mock.patch.object(cli, "ctx", lambda name=None: (self.f.h.platform, self.f.registry,
                                                             self.f.st)), \
                mock.patch.object(cli, "say", lambda m: out.write(m + "\n")):
            self.assertEqual(cli.cmd_data(argparse.Namespace(
                action="undo", project=pid, target=None, paths=[], depth=None,
                older_than=None, name=None, dry_run=False)), 0)
        self.assertIn("5 files put back", out.getvalue())


class Runs(Base):
    def test_box_and_host(self):
        f = self.f
        pid = f.plan()
        text = f.ask("runs")["text"]
        self.assertIn(f"{pid}  ", text)
        self.assertIn("planned      box dev (pull)  rm uploads/tmp-import/: 5 files", text)
        self.assertIn("waits for the owner until", text)
        f.approve(pid)
        f.run(pid)
        f.ask("rm", paths=["uploads/keep.bin"], dry_run=True)
        text = f.ask("runs")["text"]
        self.assertIn("applied", text)
        self.assertIn("deleted 5 files", text)
        self.assertIn(f"undo copy kept until", text)
        self.assertIn("dry run outside cleanable", text)

    def test_proto(self):
        proto.parse(json.dumps(data_req("runs")).encode())
        with self.assertRaises(proto.RequestError):
            proto.parse(json.dumps(data_req("runs", dir="x")).encode())

    def test_client(self):
        sent = []
        with mock.patch.object(client, "_send", lambda req, wait: sent.append(req) or
                               {"ok": True, "text": "x", "plan": "0123abcd"}), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
            self.assertEqual(client.main(["data", "runs", "notes", "prod"]), 0)
            client.main(["data", "rm", "notes", "prod", "uploads/x/"])
        self.assertEqual({k: v for k, v in sent[0].items() if k not in ("id", "v")},
                         {"op": "data", "project": "notes", "target": "prod", "action": "runs"})
        self.assertIn("plan 0123abcd: nothing is deleted until the owner approves it",
                      err.getvalue())


class Sweep(Base):
    def test_expired_plans_and_old_undo_copies(self):
        f = self.f
        pid = f.plan()
        f.approve(pid)
        f.run(pid)
        f.st.db.execute("UPDATE plans SET updated=? WHERE id=?", (time.time() - 8 * 86400, pid))
        p2 = f.plan(["uploads/keep.bin"])
        f.st.db.execute("UPDATE plans SET created=? WHERE id=?", (time.time() - 1900, p2))
        self.assertEqual(DO.sweep(f.h.platform, f.registry, f.st), 2)
        self.assertFalse(DO.undo_dir(f.h.platform, "notes", "prod", pid).exists())
        self.assertFalse(DO.ops_dir(f.h.platform, pid).exists())
        self.assertFalse(DO.ops_dir(f.h.platform, p2).exists())
        self.assertEqual(f.row(p2)["state"], S.SUPERSEDED)
        self.assertIn("the undo copy was removed after 7 days", f.events("data-undo")[-1])
        self.assertEqual(DO.sweep(f.h.platform, f.registry, f.st), 0)

    def test_recent_undo_copies_stay(self):
        f = self.f
        pid = f.plan()
        f.approve(pid)
        f.run(pid)
        self.assertEqual(DO.sweep(f.h.platform, f.registry, f.st), 0)
        self.assertTrue(f.undo_files(pid).is_dir())


if __name__ == "__main__":
    unittest.main()
