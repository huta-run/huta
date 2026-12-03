"""A full data volume, milestone D1 (docs/PLAN-data-files.md): op data in the protocol, the
confined walker behind `huta data du|ls` (real walks on a temporary tree: openat2, symlinks,
hard links, budgets), the host's answers to a box, the `huta status` data line, the data
warning of `huta monitor tick`, and the registry's browse and warn."""

from __future__ import annotations

import argparse
import dataclasses
import io
import json
import os
import shutil
import tempfile
import time
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from tests._util import etc_copy, load
from tests.fakehost import FakeHost

from huta import cli, client, data as D, datafs as F, datause as DU, proto
from huta import notify as N
from huta.cfg import ConfigError

RLO = "\u202e"


def data_req(action, **fields):
    return {"v": 1, "id": os.urandom(8).hex(), "op": "data", "project": "notes",
            "target": "prod", "action": action, **fields}


def tree(root: Path) -> None:
    """A small volume: sizes that differ by directory, a hard link, a symlink out, a fifo."""
    (root / "uploads" / "2026" / "11").mkdir(parents=True)
    (root / "cache" / "thumbs").mkdir(parents=True)
    (root / "lost+found").mkdir()
    (root / "lost+found" / "hidden.bin").write_bytes(b"x" * 50_000)
    (root / "uploads" / "2026" / "11" / "a.bin").write_bytes(os.urandom(200_000))
    (root / "uploads" / "2026" / "11" / "b.bin").write_bytes(os.urandom(100_000))
    os.link(root / "uploads" / "2026" / "11" / "a.bin", root / "cache" / "a-again.bin")
    for i in range(5):
        (root / "cache" / "thumbs" / f"t{i}.jpg").write_bytes(os.urandom(5_000))
    os.symlink("/etc", root / "etc-link")
    os.mkfifo(root / "cache" / "pipe")
    (root / f"evil{RLO}gpj.exe").write_bytes(b"x")


class Proto(unittest.TestCase):
    def parse(self, action, **fields):
        return proto.parse(json.dumps(data_req(action, **fields)).encode())

    def test_valid(self):
        self.parse("du")
        self.parse("du", dir="uploads/", depth=3)
        self.parse("ls", dir="uploads/2026")

    def test_refused(self):
        for action, fields in (("rm", {}), ("du", {"dir": "/etc"}), ("du", {"dir": "../x"}),
                               ("du", {"dir": "a/./b"}), ("du", {"dir": "a//b"}),
                               ("du", {"dir": "a\0b"}), ("du", {"dir": "x" * 1025}),
                               ("du", {"dir": "y" * 256}), ("du", {"depth": 0}),
                               ("du", {"depth": 5}), ("du", {"depth": "2"}),
                               ("ls", {"depth": 2}), ("du", {"dir": 3}),
                               ("du", {"name": "x"})):
            with self.subTest(action=action, fields=fields), self.assertRaises(proto.RequestError):
                self.parse(action, **fields)


class Walker(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="huta-datafs-"))
        self.root = self.tmp / "vol"
        self.root.mkdir()
        tree(self.root)
        (self.tmp / "outside").mkdir()
        (self.tmp / "outside" / "secret.txt").write_text("not yours\n")
        os.symlink(self.tmp / "outside", self.root / "uploads" / "escape")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_check_rel(self):
        self.assertEqual(F.check_rel(""), [])
        self.assertEqual(F.check_rel("cache/"), ["cache"])
        self.assertEqual(F.check_rel("uploads/2026"), ["uploads", "2026"])
        for bad in ("/x", "..", "a/../b", "./a", "a//b", "a\0", "é" * 600):
            with self.subTest(path=bad), self.assertRaises(F.DataFsError):
                F.check_rel(bad)

    def test_du_counts_hard_links_once_and_skips_lost_found(self):
        ans = F.walk(self.root, "du", depth=3, files=True)
        dirs = {p: (a, s, n) for p, a, s, n in ans["dirs"]}
        self.assertNotIn("lost+found", dirs)
        self.assertEqual(ans["links"], 1)
        # a.bin is counted once: the total is what each inode holds, whatever links name it.
        seen, apparent = set(), 0
        for p in [self.root, *self.root.rglob("*")]:
            if "lost+found" in p.relative_to(self.root).parts:
                continue
            st = os.lstat(p)
            if (st.st_dev, st.st_ino) not in seen:
                seen.add((st.st_dev, st.st_ino))
                apparent += st.st_size
        self.assertEqual(ans["total"][1], apparent)
        self.assertEqual(dirs["cache/thumbs"][2], 5)
        self.assertIn("uploads/2026/11", dirs)
        self.assertNotIn("uploads/2026/11/a.bin", dirs)      # files are never directories
        names = [f[0] for f in ans["files"]]
        self.assertEqual(len([n for n in names if n.endswith("a.bin")]), 1)
        kinds = {f[0]: f[3] for f in ans["files"]}
        self.assertEqual(kinds["cache/pipe"], "p")          # listed, never opened
        self.assertEqual(kinds["etc-link"], "l")            # a symlink as itself
        self.assertEqual(kinds["uploads/escape"], "l")
        self.assertEqual(ans["cut"], "")

    def test_depth_limits_the_rows_not_the_sums(self):
        ans = F.walk(self.root, "du", depth=1)
        dirs = {p: (a, s, n) for p, a, s, n in ans["dirs"]}
        self.assertEqual(set(dirs), {"uploads", "cache"})
        self.assertEqual(dirs["uploads"][2], 3)              # a.bin, b.bin, the escape link
        self.assertEqual(ans["files"], [])                   # names of files: "files" only

    def test_symlinks_are_never_followed(self):
        for rel, why in (("etc-link", "not a directory"), ("etc-link/ssh", "symlink"),
                         ("uploads/escape", "not a directory"),
                         ("uploads/escape/x", "symlink"), ("nothing", "no such directory"),
                         ("uploads/2026/11/a.bin", "not a directory")):
            with self.subTest(rel=rel), self.assertRaisesRegex(F.DataFsError, why):
                F.walk(self.root, "du", rel)
        ans = F.walk(self.root, "ls", "uploads")
        self.assertNotIn("secret.txt", json.dumps(ans))

    def test_openat2_stays_beneath(self):
        fd = os.open(self.root, F.DIR_FLAGS)
        try:
            for name in ("..", "uploads/../..", str(self.tmp)):
                with self.subTest(name=name), self.assertRaises(OSError):
                    os.close(F.openat2(fd, name))
            os.close(F.openat2(fd, "uploads/2026"))
        finally:
            os.close(fd)

    def test_a_foreign_device_is_refused(self):
        with self.assertRaisesRegex(F.DataFsError, "not the data volume"):
            F.walk(self.root, "du", dev=os.stat(self.root).st_dev + 1)
        F.walk(self.root, "du", dev=os.stat(self.root).st_dev)

    def test_budget_cut_marks_at_least(self):
        ans = F.walk(self.root, "du", entries=4)
        self.assertEqual(ans["cut"], "entries")
        self.assertLessEqual(ans["entries"], 4)
        ans = F.walk(self.root, "ls", "cache/thumbs", entries=2)
        self.assertEqual(ans["cut"], "entries")

    def test_ls_largest_first(self):
        ans = F.walk(self.root, "ls", "uploads/2026/11")
        self.assertEqual([r[3] for r in ans["rows"]], ["a.bin", "b.bin"])
        self.assertEqual(ans["rows"][0][0], "f")

    def test_a_slow_child_is_killed_at_the_deadline(self):
        t0 = time.monotonic()
        with self.assertRaisesRegex(F.DataFsError, "timeout"):
            F.in_child(lambda: time.sleep(30) or {}, 0.5)
        self.assertLess(time.monotonic() - t0, 5)
        s = F.statvfs(self.root)
        self.assertGreater(s["size"], 0)
        self.assertEqual(len(F.use(s)), 2)

    def test_the_child_closes_other_fds(self):
        keep = os.open(self.root, os.O_RDONLY)
        try:
            probe = {}
            ans = F.in_child(lambda: {"open": _is_open(keep)},
                             10, confine=F._confine(str(self.root), -1, None, probe))
            self.assertFalse(ans["open"])
        finally:
            os.close(keep)


    def test_statvfs_children_close_fds_too(self):
        # A child stuck on a frozen volume must hold none of the parent's locks.
        seen = {}
        real = F.in_child

        def spy(fn, timeout, confine=None):
            seen["confine"] = confine
            return real(fn, timeout, confine)
        with mock.patch.object(F, "in_child", spy):
            self.assertIsNotNone(F.statvfs(self.root))
        self.assertIs(seen["confine"], F.close_fds)
        keep = os.open(self.root, os.O_RDONLY)
        try:
            self.assertFalse(F.in_child(lambda: {"open": _is_open(keep)}, 10,
                                        confine=F.close_fds)["open"])
        finally:
            os.close(keep)

    def test_the_child_is_not_dumpable(self):
        import ctypes
        ans = F.in_child(lambda: {"d": ctypes.CDLL(None).prctl(3, 0, 0, 0, 0)}, 10,
                         confine=F._confine(str(self.root), -1, None, {}))
        self.assertEqual(ans["d"], 0)

    def test_mounted_reads_mountinfo(self):
        self.assertTrue(D.mounted(Path("/")))
        self.assertTrue(D.mounted(Path("/proc")))
        self.assertFalse(D.mounted(self.root))
        self.assertEqual(D._unescape("/srv/a\\040b"), "/srv/a b")
        with mock.patch.object(D.os.path, "ismount", lambda _p: self.fail("ismount called")):
            D.mounted(self.root)


def _is_open(fd: int) -> bool:
    try:
        os.fstat(fd)
        return True
    except OSError:
        return False


class Text(unittest.TestCase):
    def test_escape(self):
        self.assertEqual(DU.escape(f"a{RLO}b\nc\u200bd"), "a\\u202eb\\u000ac\\u200bd")
        self.assertEqual(DU.escape("uploads/фото.jpg"), "uploads/фото.jpg")

    def test_levels_rearm(self):
        levels = [85, 95, 99]
        keep, new = DU.crossed([], 91, levels)
        self.assertEqual((keep, new), ([85], [85]))
        self.assertEqual(DU.crossed(keep, 88, levels), ([85], []))
        self.assertEqual(DU.crossed(keep, 81, levels), ([85], []))      # within 5 points
        self.assertEqual(DU.crossed(keep, 79.9, levels), ([], []))      # re-armed
        self.assertEqual(DU.crossed([85], 99.5, levels), ([85, 95, 99], [95, 99]))

    def test_human(self):
        self.assertEqual(DU.human(512), "512 B")
        self.assertEqual(DU.human(3 << 29), "1.5 GiB")
        self.assertEqual(DU.gib(2 << 30), "2")


class Registry(unittest.TestCase):
    def setUp(self):
        self.etc = etc_copy()

    def tearDown(self):
        shutil.rmtree(self.etc, ignore_errors=True)

    def edit(self, old, new):
        f = self.etc / "projects.d" / "notes.toml"
        f.write_text(f.read_text().replace(old, new))

    def test_defaults_are_not_written(self):
        _p, reg = load(self.etc)
        d = reg["notes"].targets["prod"].data
        self.assertNotIn("browse", d)
        self.assertNotIn("warn", d)
        self.assertEqual((D.browse(reg["notes"].targets["prod"]),
                          D.warn_at(reg["notes"].targets["prod"])), ("dirs", 85))
        self.edit('concurrent = true }', 'concurrent = true, browse = "dirs", warn = 85 }')
        _p, reg = load(self.etc)
        self.assertEqual(reg["notes"].targets["prod"].data, d)

    def test_set_values(self):
        self.edit('concurrent = true }', 'concurrent = true, browse = "files", warn = 70 }')
        _p, reg = load(self.etc)
        d = reg["notes"].targets["prod"].data
        self.assertEqual((d["browse"], d["warn"]), ("files", 70))

    def test_bad_values(self):
        for bad in ('browse = "all"', "warn = 100", "warn = 49", 'warn = "85"', "warn = 85.5",
                    "maint = \"yes\""):
            with self.subTest(bad=bad):
                etc = etc_copy()
                try:
                    f = etc / "projects.d" / "notes.toml"
                    f.write_text(f.read_text().replace('concurrent = true }',
                                                       f'concurrent = true, {bad} }}'))
                    with self.assertRaises(ConfigError):
                        load(etc)
                finally:
                    shutil.rmtree(etc, ignore_errors=True)


class Host(unittest.TestCase):
    def setUp(self):
        self.h = FakeHost()
        self.registry = dict(self.h.registry)
        self.project = self.registry["notes"]
        self.where = self.h.platform.state_dir / "data" / "notes" / "prod"
        self.where.mkdir(parents=True)
        tree(self.where)
        self.stack = ExitStack()
        self.stack.enter_context(mock.patch.object(D, "mounted", lambda where: Path(where) == self.where))
        self.stack.enter_context(mock.patch.object(D, "volume_dev",
                                                   lambda where: os.stat(where).st_dev))
        self.stack.enter_context(mock.patch.object(cli, "say", lambda *_a, **_k: None))
        self.stack.enter_context(self.h.patched())
        self.st = self.h.store()

    def tearDown(self):
        self.st.db.close()
        self.stack.close()
        self.h.close()

    def set_data(self, **kw):
        t = self.project.targets["prod"]
        t = dataclasses.replace(t, data={**t.data, **kw})
        self.project = dataclasses.replace(self.project, targets={**self.project.targets, "prod": t})
        self.registry["notes"] = self.project

    def ask(self, action, box="dev", **fields):
        req = proto.parse(json.dumps(data_req(action, **fields)).encode())
        return cli.handle_request(self.h.platform, self.registry, self.st, req, "pull", box)

    def events(self, kind):
        return [r["msg"] for r in self.st.db.execute("SELECT msg FROM events WHERE kind=?",
                                                     (kind,)).fetchall()]

    def test_du_with_dirs_names_no_files(self):
        a = self.ask("du")
        text = a["text"]
        self.assertIn("notes/prod data:", text)
        self.assertIn("browse dirs", text)
        self.assertIn("uploads/", text)
        self.assertIn("cache/thumbs/", text)
        self.assertNotIn("a.bin", text)
        self.assertNotIn("lost+found", text)
        self.assertNotIn("largest files", text)
        self.assertIn("counted once", text)
        self.assertFalse(a["at_least"])
        ev = self.events("data-du")
        self.assertEqual(len(ev), 1)
        self.assertIn("box dev (pull)", ev[0])
        self.assertNotIn("uploads", ev[0])

    def test_du_with_files_and_escapes(self):
        self.set_data(browse="files")
        text = self.ask("du", depth=4)["text"]
        self.assertIn("largest files", text)
        self.assertIn("uploads/2026/11/a.bin", text.replace("cache/a-again.bin", "uploads/2026/11/a.bin"))
        self.assertIn("evil\\u202egpj.exe", text)
        self.assertNotIn(RLO, text)
        text = self.ask("ls", dir="uploads/2026/11")["text"]
        self.assertRegex(text, r"f +\d+\.\d KiB +\d{4}-\d\d-\d\d \d\d:\d\d +a\.bin")
        self.assertEqual(len(self.events("data-ls")), 1)

    def test_log_drop_withholds_a_name(self):
        self.set_data(browse="files")
        self.project = dataclasses.replace(self.project, log_drop=("thumbs",))
        self.registry["notes"] = self.project
        text = self.ask("du")["text"]
        self.assertNotIn("thumbs", text)
        self.assertIn("name withheld", text)

    def test_refusals(self):
        with self.assertRaisesRegex(ConfigError, "no project 'notes' for box other"):
            self.ask("du", box="other")
        with self.assertRaisesRegex(ConfigError, 'needs browse = "files"'):
            self.ask("ls", dir="uploads")
        with self.assertRaisesRegex(ConfigError, "--depth must be 1..3"):
            self.ask("du", depth=4)
        with self.assertRaisesRegex(ConfigError, "no such directory"):
            self.ask("du", dir="nope")
        with self.assertRaisesRegex(ConfigError, "symlink"):
            self.ask("du", dir="etc-link/ssh")
        self.set_data(browse="off")
        with self.assertRaisesRegex(ConfigError, "browse is off for notes/prod"):
            self.ask("du")

    def test_not_mounted_and_no_volume(self):
        with mock.patch.object(D, "mounted", lambda where: False):
            with self.assertRaisesRegex(ConfigError, "not mounted"):
                self.ask("du")
        t = dataclasses.replace(self.project.targets["prod"], data=None)
        self.registry["notes"] = dataclasses.replace(
            self.project, targets={**self.project.targets, "prod": t})
        with self.assertRaisesRegex(ConfigError, "has no data volume"):
            self.ask("du")

    def test_busy(self):
        fd = self.st.acquire("notes", "_data-prod")
        try:
            with self.assertRaisesRegex(ConfigError, "a data operation of notes/prod is running; try again"):
                self.ask("du")
        finally:
            os.close(fd)

    def test_refused_reads_are_recorded(self):
        fd = self.st.acquire("notes", "_data-prod")
        try:
            with self.assertRaises(ConfigError):
                self.ask("du")
        finally:
            os.close(fd)
        with mock.patch.object(F, "walk", mock.Mock(side_effect=F.DataFsError("timeout"))):
            with self.assertRaisesRegex(ConfigError, "did not answer"):
                self.ask("du", dir="uploads")
        with self.assertRaises(ConfigError):
            self.ask("du", dir="nope")
        ev = self.events("data-du")
        self.assertEqual(len(ev), 3)
        self.assertIn("refused (busy)", ev[0])
        self.assertIn("refused (timeout)", ev[1])
        self.assertIn("refused (walk refused)", ev[2])
        self.assertFalse(any("uploads" in e or "nope" in e for e in ev))

    def test_budget_says_at_least(self):
        real = F.walk
        with mock.patch.object(F, "walk", lambda *a, **k: real(*a, **k, entries=3)):
            a = self.ask("du")
        self.assertTrue(a["at_least"])
        self.assertIn("AT LEAST", a["text"])
        self.assertIn("cut at the entries budget", self.events("data-du")[0])

    def test_host_cli_ignores_browse(self):
        self.set_data(browse="off")
        out = io.StringIO()
        with mock.patch.object(cli, "ctx", lambda name: (self.h.platform, self.project, self.st)), \
                mock.patch.object(cli, "say", lambda m: out.write(m + "\n")):
            cli.cmd_data(argparse.Namespace(action="ls", project="notes", target="prod",
                                            paths=["uploads/2026/11"], depth=None))
        self.assertIn("a.bin", out.getvalue())
        self.assertIn("host:", self.events("data-ls")[0])

    def test_status_line(self):
        t = self.project.targets["prod"]
        full = {"size": 2 << 30, "used": int(1.8 * 2**30), "avail": 0, "files": 1000, "ffree": 880}
        with mock.patch.object(F, "statvfs", lambda *_a, **_k: full):
            line = DU.use_line(self.h.platform, t)
        self.assertEqual(line, "data: 1.8 GiB used of 2.0 GiB (90 %) ⚠️, inodes 12 % · warning at 85 %")
        with mock.patch.object(F, "statvfs", lambda *_a, **_k: None):
            self.assertIn("no answer", DU.use_line(self.h.platform, t))
        self.assertRegex(DU.use_line(self.h.platform, t), r"^data: .* used of .*, inodes \d+ %$")


class Warning(unittest.TestCase):
    def setUp(self):
        self.h = FakeHost()
        self.where = self.h.platform.state_dir / "data" / "notes" / "prod"
        self.stack = ExitStack()
        self.stack.enter_context(mock.patch.object(D, "mounted", lambda where: Path(where) == self.where))
        self.stack.enter_context(mock.patch.object(D, "max_size", lambda platform, t: 6 << 30))
        self.stack.enter_context(mock.patch.object(D, "disks", lambda platform: []))   # R1: own tests
        self.use = {"size": 2 << 30, "used": 1 << 30, "avail": 1 << 30, "files": 1000, "ffree": 880}
        self.stack.enter_context(mock.patch.object(F, "statvfs", lambda *_a, **_k: dict(self.use)))
        self.st = self.h.store()
        self.sent: list[tuple[str, dict]] = []
        state = self.h.platform.state_dir / "monitor" / "data.json"

        def send(platform, st, text, timeout=15):
            self.sent.append((text, json.loads(state.read_text())))   # written before the send
            return True
        self.stack.enter_context(mock.patch.object(N, "send", send))

    def tearDown(self):
        self.st.db.close()
        self.stack.close()
        self.h.close()

    def tick(self):
        return DU.warn_tick(self.h.platform, self.h.registry, self.st)

    def test_once_per_level_then_rearm(self):
        self.assertEqual(self.tick(), 0)
        self.use["used"] = int(1.82 * 2**30)
        self.assertEqual(self.tick(), 1)
        text, state = self.sent[0]
        self.assertEqual(text, "💾 notes/prod data 91% used (1.8 of 2 GiB, inodes 12%); the host "
                               "disk can grow it to 6 GiB (huta data grow)")
        self.assertEqual(state["notes/prod"]["blocks"], [85])
        self.assertEqual(self.tick(), 0)                       # never twice
        self.use["used"] = int(1.95 * 2**30)
        self.assertEqual(self.tick(), 1)                       # 95 is a new level
        self.use["used"] = int(1.5 * 2**30)                    # 75 %: every level re-arms
        self.assertEqual(self.tick(), 0)
        self.use["used"] = int(1.75 * 2**30)
        self.assertEqual(self.tick(), 1)
        ev = [r["msg"] for r in self.st.db.execute(
            "SELECT msg FROM events WHERE kind='data-warn'").fetchall()]
        self.assertEqual(len(ev), 3)

    def test_a_cursor_takes_volumes_in_turn(self):
        order = []

        def slow(where, *_a, **_k):
            order.append(f"{Path(where).parent.name}/{Path(where).name}")
            time.sleep(0.2)
            return dict(self.use)
        self.stack.enter_context(mock.patch.object(D, "mounted", lambda where: True))
        self.stack.enter_context(mock.patch.object(F, "statvfs", slow))
        self.stack.enter_context(mock.patch.object(DU, "WARN_BUDGET", 0.1))
        for _ in range(3):
            self.tick()
        # One volume per tick fits the budget: each tick starts where the last one stopped.
        self.assertEqual(order, ["notes/prod", "notes/staging", "shop/prod"])
        state = json.loads((self.h.platform.state_dir / "monitor" / "data.json").read_text())
        self.assertEqual(state["cursor"], 3)

    def test_inodes_alone(self):
        self.use["ffree"] = 30
        self.assertEqual(self.tick(), 1)
        self.assertIn("inodes 97%", self.sent[0][0])
        self.assertEqual(self.sent[0][1]["notes/prod"]["inodes"], [85, 95])

    def test_without_telegram_only_the_event(self):
        self.stack.enter_context(mock.patch.object(N, "send", _real_send))   # no [telegram]
        self.use["used"] = int(1.9 * 2**30)
        self.assertEqual(self.tick(), 0)
        self.assertEqual(len(self.st.db.execute(
            "SELECT 1 FROM events WHERE kind='data-warn'").fetchall()), 1)
        self.assertEqual(self.tick(), 0)
        self.assertEqual(len(self.st.db.execute(
            "SELECT 1 FROM events WHERE kind='data-warn'").fetchall()), 1)

    def test_runs_without_monitoring(self):
        self.use["used"] = int(1.9 * 2**30)
        platform = dataclasses.replace(self.h.platform, monitoring={})
        self.assertEqual(DU.warn_tick(platform, self.h.registry, self.st), 1)

    def test_the_text_is_html_escaped(self):
        t = self.h.registry["notes"].targets["prod"]
        self.assertNotIn("<", DU.warn_text(self.h.platform, t, self.use))
        with mock.patch.object(D, "max_size", lambda platform, t: 1 << 30):
            self.assertIn("no room to grow it", DU.warn_text(self.h.platform, t, self.use))


_real_send = N.send


class Client(unittest.TestCase):
    def test_request(self):
        sent = []
        with mock.patch.object(client, "_send", lambda req, wait: sent.append(req) or
                               {"ok": True, "text": "x", "at_least": True}), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
            self.assertEqual(client.main(["data", "du", "notes", "prod", "uploads/", "--depth", "3"]), 0)
            client.main(["data", "ls", "notes", "prod", "uploads"])
        self.assertEqual({k: v for k, v in sent[0].items() if k not in ("id", "v")},
                         {"op": "data", "project": "notes", "target": "prod", "action": "du",
                          "dir": "uploads/", "depth": 3})
        self.assertNotIn("depth", sent[1])
        self.assertIn("at least", err.getvalue())
        proto.parse(json.dumps(sent[0]).encode())


if __name__ == "__main__":
    unittest.main()
