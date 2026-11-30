"""A full data volume, milestone D2 (docs/PLAN-data-files.md): [state] cleanable in app.toml
and its 🧹 plan line, `huta data rm|prune` (real deletes on a temporary tree as an ordinary
user: the uid drop is skipped there, everything else is the same code), the box's rules (live
release, data.maint, locks), the answers, events, the owner's 🧹 notice and its throttle, and
du's cleanable marks and the warning's cleanable clause."""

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

from tests._util import IMAGE, ROOT, SHA, etc_copy, load
from tests.fakehost import FakeHost

from huta import cfg, cli, client, data as D, datafs as F, datause as DU, proto, recipe
from huta import notify as N
from huta import watch as W
from huta.cfg import ConfigError

OLD = time.time() - 30 * 86400


def old(path: Path) -> None:
    os.utime(path, (OLD, OLD), follow_symlinks=False)


def tree(root: Path, outside: Path) -> None:
    """cache/ with files, a nested dir, a symlink to a file outside and a fifo; logs/ with old
    and new logs; uploads/ that is not cleanable; cache-old/ that cache/ must not cover."""
    (root / "cache" / "thumbs" / "deep").mkdir(parents=True)
    (root / "logs" / "2026").mkdir(parents=True)
    (root / "uploads").mkdir()
    (root / "cache-old").mkdir()
    (root / "lost+found").mkdir()
    for i in range(4):
        (root / "cache" / "thumbs" / f"t{i}.jpg").write_bytes(os.urandom(8192))
    (root / "cache" / "thumbs" / "deep" / "x.bin").write_bytes(os.urandom(4096))
    (root / "cache" / "page.html").write_bytes(b"x" * 5000)
    os.symlink(outside, root / "cache" / "out-link")
    os.symlink(outside.parent, root / "cache" / "out-dir")
    os.mkfifo(root / "cache" / "pipe")
    (root / "uploads" / "keep.bin").write_bytes(b"k" * 1000)
    os.link(root / "uploads" / "keep.bin", root / "cache" / "keep-link.bin")
    (root / "cache-old" / "keep.txt").write_text("keep\n")
    for name in ("a.log", "b.log", "c.txt"):
        (root / "logs" / name).write_text("old\n")
        old(root / "logs" / name)
    (root / "logs" / "new.log").write_text("new\n")
    (root / "logs" / "2026" / "d.log").write_text("old\n")
    old(root / "logs" / "2026" / "d.log")


APP_TOML = """schema = 1
project = "notes"
order = ["web"]

[images.web]
dockerfile = "Dockerfile"

[components.web]
image = "web"
data = "/data"

[state]
kind = "data"
"""


class Contract(unittest.TestCase):
    def parse(self, extra: str, kind: str = "data"):
        text = APP_TOML.replace('kind = "data"', f'kind = "{kind}"') + extra
        if kind != "data":
            text = text.replace('data = "/data"\n', "")
        return cfg.parse_app_toml(text, "notes")

    def test_absent_adds_no_key(self):
        self.assertEqual(self.parse("")["state"], {"kind": "data"})
        self.assertEqual(self.parse("cleanable = []\n")["state"], {"kind": "data"})

    def test_valid(self):
        app = self.parse('cleanable = ["cache/", "tmp/uploads/", "logs/", "cache-old/", "a.b_c-1/"]\n')
        self.assertEqual(app["state"]["cleanable"],
                         ["cache/", "tmp/uploads/", "logs/", "cache-old/", "a.b_c-1/"])
        self.assertEqual(DU.cleanable(app), app["state"]["cleanable"])

    def test_refused(self):
        for bad in ('"cache"', '"/cache/"', '"./cache/"', '"a/../b/"', '"a//b/"', '"../x/"',
                    '"."', '"/"', '"é/"', '"a b/"', f'"{"x" * 65}/"', '"cache/", "cache/"',
                    '"cache/", "cache/thumbs/"', '"cache/thumbs/", "cache/"', '3',
                    ", ".join(f'"d{i}/"' for i in range(21))):
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                self.parse(f"cleanable = [{bad}]\n")
        with self.assertRaises(ConfigError):
            self.parse('cleanable = "cache/"\n')
        with self.assertRaisesRegex(ConfigError, "lost\\+found/ is the filesystem's own"):
            self.parse('cleanable = ["lost+found/"]\n')
        with self.assertRaisesRegex(ConfigError, 'cleanable needs kind = "data"'):
            self.parse('cleanable = ["cache/"]\n', kind="none")

    def test_plan_line(self):
        self.assertIsNone(cli.cleanable_line(["a/", "b/"], ["b/", "a/"]))
        self.assertIsNone(cli.cleanable_line([], []))
        line = cli.cleanable_line(["old/", "logs/"], ["logs/", "cache/"])
        self.assertTrue(line.startswith("🧹 cleanable: +cache/ −old/; a box may empty"))
        self.assertEqual(cli.cleanable_line(["old/"], []), "🧹 cleanable: −old/")

    def test_a_release_changing_cleanable_is_infra_and_not_one_tap(self):
        from huta import runtime as R, store as S
        etc = etc_copy()
        h = FakeHost()
        try:
            _plat, reg = load(etc)
            project, t = reg["notes"], reg["notes"].targets["prod"]
            base = (ROOT / "examples/notes/deploy/app.toml").read_text().split(
                "\n# A data snapshot")[0] + "\n"
            gh = mock.Mock()
            gh.compare.return_value = {"status": "ahead", "ahead": 1, "behind": 0}
            with mock.patch.object(S, "assert_root_dir", lambda _p: None), \
                    mock.patch.object(recipe, "check_image_map", lambda *a, **k: None), \
                    mock.patch.object(R, "secret_value", lambda *a: "x" * 16), \
                    mock.patch.object(R, "staged", lambda *a: {}), \
                    mock.patch.object(R, "staged_list", lambda *a: []), \
                    mock.patch.object(R, "live_versions", lambda *a: {}), \
                    mock.patch.object(recipe, "migration", lambda *a: None):
                st = h.store()
                try:
                    gh.read_file.return_value = base
                    r1 = cli.plan_release(h.platform, project, st, t, SHA, IMAGE,
                                          "huta-build/notes:x", gh)
                    st.db.execute("UPDATE releases SET state='live' WHERE id=?", (r1,))
                    st.set_live("notes", "prod", r1, "a")
                    self.assertFalse([c for c in json.loads(st.release(r1)["plan"])["changes"]
                                      if c.startswith("🧹")])
                    # The same app.toml again: nothing changes, so it may be one tap.
                    r0 = cli.plan_release(h.platform, project, st, t, "c" * 40, IMAGE,
                                          "huta-build/notes:z", gh)
                    p0 = json.loads(st.release(r0)["plan"])
                    self.assertEqual(p0["changes"], [])
                    gh.read_file.return_value = base.replace(
                        '[state]\nkind = "data"\n', '[state]\nkind = "data"\ncleanable = ["cache/"]\n')
                    r2 = cli.plan_release(h.platform, project, st, t, "b" * 40, IMAGE,
                                          "huta-build/notes:y", gh)
                    p2 = json.loads(st.release(r2)["plan"])
                    self.assertEqual(p2["class"], "infra")
                    self.assertEqual([c for c in p2["changes"] if c.startswith("🧹")],
                                     [cli.cleanable_line([], ["cache/"])])
                    self.assertEqual(p2["effective"], p0["effective"])   # not in effective
                    self.assertEqual(W.one_tap_clean(t, st.release(r2)),
                                     (False, "the plan changes more than code"))
                finally:
                    st.db.close()
        finally:
            h.close()
            shutil.rmtree(etc, ignore_errors=True)


class Registry(unittest.TestCase):
    def setUp(self):
        self.etc = etc_copy()

    def tearDown(self):
        shutil.rmtree(self.etc, ignore_errors=True)

    def edit(self, new):
        f = self.etc / "projects.d" / "notes.toml"
        f.write_text(f.read_text().replace('concurrent = true }', f'concurrent = true, {new} }}'))
        return load(self.etc)[1]["notes"].targets["prod"]

    def test_default_is_not_written(self):
        t = load(self.etc)[1]["notes"].targets["prod"]
        self.assertNotIn("maint", t.data)
        self.assertTrue(D.maint(t))
        self.assertNotIn("maint", self.edit("maint = true").data)

    def test_off(self):
        t = self.edit("maint = false")
        self.assertEqual(t.data["maint"], False)
        self.assertFalse(D.maint(t))


class Deleter(unittest.TestCase):
    """datafs.clean on a real tree."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="huta-clean-"))
        self.root = self.tmp / "vol"
        self.root.mkdir()
        self.outside = self.tmp / "outside" / "precious.txt"
        self.outside.parent.mkdir()
        self.outside.write_text("not yours\n")
        tree(self.root, self.outside)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def rm(self, *items, **kw):
        return F.clean(self.root, "rm", [{"base": b, "rel": r} for b, r in items], **kw)

    def test_rm_root_keeps_it_and_never_follows_symlinks(self):
        ans = self.rm((["cache"], []))
        self.assertTrue((self.root / "cache").is_dir())
        self.assertEqual(os.listdir(self.root / "cache"), [])
        self.assertTrue(self.outside.exists())                # the symlinks went, not targets
        self.assertTrue((self.tmp / "outside").is_dir())
        self.assertTrue((self.root / "uploads" / "keep.bin").exists())   # the other hard link
        self.assertTrue((self.root / "cache-old" / "keep.txt").exists())
        # page, 4 thumbs, x.bin, 2 symlinks, the fifo, the hard link
        self.assertEqual((ans["files"], ans["dirs"]), (10, 2))
        self.assertEqual(ans["links"], 1)
        self.assertEqual(ans["errors"], {})
        self.assertEqual(ans["cut"], "")
        self.assertGreater(ans["bytes"], 5 * 4096)
        self.assertIn("avail", ans["before"])
        again = self.rm((["cache"], []))                       # idempotent
        self.assertEqual((again["files"], again["dirs"], again["errors"]), (0, 0, {}))

    def test_rm_one_entry_and_missing(self):
        ans = self.rm((["cache"], ["thumbs"]), (["cache"], ["page.html"]), (["cache"], ["nope"]),
                      (["tmp"], []))
        self.assertFalse((self.root / "cache" / "thumbs").exists())
        self.assertFalse((self.root / "cache" / "page.html").exists())
        self.assertTrue((self.root / "cache" / "out-link").is_symlink())
        self.assertEqual(ans["missing"], 2)                   # nope, and tmp/ isn't there
        self.assertEqual(ans["errors"], {})

    def test_rm_a_symlink_names_itself(self):
        self.rm((["cache"], ["out-dir"]))
        self.assertFalse(os.path.lexists(self.root / "cache" / "out-dir"))
        self.assertTrue(self.outside.exists())

    def test_a_path_through_a_symlink_is_refused(self):
        ans = self.rm((["cache"], ["out-dir", "outside", "precious.txt"]))
        self.assertEqual(ans["errors"], {"symlink": 1})
        self.assertTrue(self.outside.exists())

    def test_a_cleanable_root_that_is_a_symlink_is_refused(self):
        shutil.rmtree(self.root / "cache")
        os.symlink(self.tmp / "outside", self.root / "cache")
        ans = self.rm((["cache"], []))
        self.assertEqual(ans["errors"], {"not a directory": 1})
        self.assertTrue(self.outside.exists())

    def test_dry_run_removes_nothing(self):
        before = sorted(str(p) for p in self.root.rglob("*"))
        ans = self.rm((["cache"], []), dry_run=True)
        self.assertEqual(sorted(str(p) for p in self.root.rglob("*")), before)
        real = self.rm((["cache"], []))
        self.assertEqual((ans["files"], ans["dirs"], ans["bytes"]),
                         (real["files"], real["dirs"], real["bytes"]))

    def test_prune_by_age_and_name(self):
        ans = F.clean(self.root, "prune", [{"base": ["logs"], "rel": []}], older_than=14 * 86400,
                      glob="*.log")
        left = sorted(p.name for p in (self.root / "logs").iterdir())
        self.assertEqual(left, ["c.txt", "new.log"])          # 2026/ emptied, then removed
        self.assertEqual((ans["files"], ans["dirs"]), (3, 1))
        self.assertTrue((self.root / "logs").is_dir())        # the dir itself stays
        F.clean(self.root, "prune", [{"base": ["logs"], "rel": []}], older_than=14 * 86400)
        self.assertEqual(sorted(p.name for p in (self.root / "logs").iterdir()), ["new.log"])

    def test_prune_keeps_fifos_and_new_files(self):
        for p in (self.root / "cache").rglob("*"):
            old(p)
        (self.root / "cache" / "fresh").write_text("new\n")
        F.clean(self.root, "prune", [{"base": ["cache"], "rel": []}], older_than=86400)
        self.assertEqual(sorted(p.name for p in (self.root / "cache").iterdir()), ["fresh", "pipe"])
        self.assertTrue(self.outside.exists())

    def test_prune_dry_run(self):
        ans = F.clean(self.root, "prune", [{"base": ["logs"], "rel": []}], older_than=86400,
                      dry_run=True)
        self.assertEqual((ans["files"], ans["dirs"]), (4, 1))
        self.assertEqual(len(list((self.root / "logs").rglob("*"))), 6)

    def test_budget_cut_then_run_again(self):
        ans = self.rm((["cache"], []), entries=3)
        self.assertEqual(ans["cut"], "entries")
        self.assertTrue((self.root / "cache").exists())
        for _ in range(20):
            ans = self.rm((["cache"], []), entries=3)
            if not ans["cut"]:
                break
        self.assertEqual(os.listdir(self.root / "cache"), [])

    def test_operator_top_skips_lost_found(self):
        ans = F.clean(self.root, "prune", [{"base": [], "rel": []}], older_than=86400)
        self.assertTrue((self.root / "lost+found").is_dir())
        self.assertEqual(ans["errors"], {})
        for item in (([], ["lost+found"]), ([], ["lost+found", "x"]), (["lost+found"], [])):
            ans = self.rm(item)
            self.assertEqual(list(ans["errors"]), ["lost+found is the filesystem's"])
        self.assertTrue((self.root / "lost+found").is_dir())

    def test_a_directory_renamed_out_is_left_alone(self):
        """The app moves cache/thumbs/ to uploads/ while it is being emptied: nothing more is
        removed through the open fd, and the subtree counts as "moved"."""
        real = F._Clean.empty
        thumbs = os.stat(self.root / "cache" / "thumbs").st_ino
        done = []

        def empty(c, fd, depth, top):
            if not done and os.fstat(fd).st_ino == thumbs:
                done.append(1)
                os.rename(self.root / "cache" / "thumbs", self.root / "uploads" / "thumbs")
            return real(c, fd, depth, top)
        with mock.patch.object(F._Clean, "empty", empty):
            ans = self.rm((["cache"], []))
        self.assertEqual(ans["errors"], {"moved": 1})
        moved = self.root / "uploads" / "thumbs"
        self.assertEqual(sorted(p.name for p in moved.iterdir()),
                         ["deep", "t0.jpg", "t1.jpg", "t2.jpg", "t3.jpg"])
        self.assertTrue((moved / "deep" / "x.bin").exists())
        self.assertFalse((self.root / "cache" / "page.html").exists())   # the rest went

    def test_a_deeper_rename_stops_at_the_level_that_moved(self):
        real = F._Clean.empty
        deep = os.stat(self.root / "cache" / "thumbs" / "deep").st_ino
        done = []

        def empty(c, fd, depth, top):
            if not done and os.fstat(fd).st_ino == deep:
                done.append(1)        # inside deep/: its parent thumbs/ moves away
                os.rename(self.root / "cache" / "thumbs", self.root / "uploads" / "thumbs")
            return real(c, fd, depth, top)
        with mock.patch.object(F._Clean, "empty", empty):
            ans = self.rm((["cache"], []))
        self.assertEqual(ans["errors"], {"moved": 1})
        self.assertTrue((self.root / "uploads" / "thumbs" / "deep" / "x.bin").exists())

    def test_reruns_progress_with_many_subdirs(self):
        for i in range(30):
            (self.root / "tmp" / f"d{i}").mkdir(parents=True)
            (self.root / "tmp" / f"d{i}" / "f").write_text("x")
        for run in range(40):
            ans = F.clean(self.root, "rm", [{"base": ["tmp"], "rel": []}], entries=3)
            if not ans["cut"]:
                break
            self.assertGreater(ans["files"] + ans["dirs"], 0)
        self.assertEqual(os.listdir(self.root / "tmp"), [])

    def test_reruns_progress_when_kept_entries_come_first(self):
        (self.root / "logs" / "many").mkdir()
        for i in range(50):
            (self.root / "logs" / "many" / f"new{i}.log").write_text("new\n")
        for i in range(5):
            f = self.root / "logs" / "many" / f"old{i}.log"
            f.write_text("old\n")
            old(f)
        for run in range(10):
            ans = F.clean(self.root, "prune", [{"base": ["logs"], "rel": ["many"]}],
                          older_than=86400, entries=1)
            if not ans["cut"]:
                break
            self.assertEqual(ans["files"], 1)          # a cut run still removed one
        self.assertEqual(sorted(p.name for p in (self.root / "logs" / "many").iterdir()),
                         sorted(f"new{i}.log" for i in range(50)))

    def test_a_foreign_device_is_refused(self):
        with self.assertRaisesRegex(F.DataFsError, "not the data volume"):
            self.rm((["cache"], []), dev=os.stat(self.root).st_dev + 1)
        self.assertTrue((self.root / "cache" / "page.html").exists())


def data_req(action, **fields):
    return {"v": 1, "id": os.urandom(8).hex(), "op": "data", "project": "notes",
            "target": "prod", "action": action, **fields}


class Proto(unittest.TestCase):
    def parse(self, action, **fields):
        return proto.parse(json.dumps(data_req(action, **fields)).encode())

    def test_valid(self):
        self.parse("rm", paths=["cache/", "logs/a.log"])
        self.parse("rm", paths=["cache/"], dry_run=True)
        self.parse("prune", dir="logs/", older_than="14d", glob="*.log", dry_run=False)

    def test_refused(self):
        for action, fields in (("rm", {}), ("rm", {"paths": []}), ("rm", {"paths": "cache/"}),
                               ("rm", {"paths": [""]}), ("rm", {"paths": ["/etc"]}),
                               ("rm", {"paths": ["a/../b"]}), ("rm", {"paths": ["x"] * 101}),
                               ("rm", {"paths": ["x"], "dir": "x"}),
                               ("rm", {"paths": ["x"], "older_than": "1d"}),
                               ("rm", {"paths": ["x"], "dry_run": "yes"}),
                               ("prune", {"dir": "logs/"}), ("prune", {"older_than": "1d"}),
                               ("prune", {"dir": "logs/", "older_than": "14 days"}),
                               ("prune", {"dir": "logs/", "older_than": "1d", "glob": "a/b"}),
                               ("prune", {"dir": "logs/", "older_than": "1d", "glob": "x" * 65}),
                               ("prune", {"dir": "logs/", "older_than": "1d", "depth": 2}),
                               ("du", {"paths": ["x"]}), ("ls", {"dry_run": True})):
            with self.subTest(action=action, fields=fields), self.assertRaises(proto.RequestError):
                self.parse(action, **fields)


class Box(unittest.TestCase):
    """The host's answers: handle_request for a box, cmd_data for the operator."""

    def setUp(self):
        self.h = FakeHost()
        self.registry = dict(self.h.registry)
        self.project = self.registry["notes"]
        self.where = self.h.platform.state_dir / "data" / "notes" / "prod"
        self.where.mkdir(parents=True)
        self.outside = self.h.platform.state_dir / "outside.txt"
        self.outside.write_text("not yours\n")
        tree(self.where, self.outside)
        self.stack = ExitStack()
        self.stack.enter_context(mock.patch.object(D, "mounted", lambda where: Path(where) == self.where))
        self.stack.enter_context(mock.patch.object(D, "volume_dev",
                                                   lambda where: os.stat(where).st_dev))
        self.stack.enter_context(mock.patch.object(cli, "say", lambda *_a, **_k: None))
        self.sent: list[str] = []
        self.stack.enter_context(mock.patch.object(
            N, "send", lambda platform, st, text, timeout=15: self.sent.append(text) or True))
        self.stack.enter_context(self.h.patched())
        self.st = self.h.store()
        self.go_live(["cache/", "logs/"])

    def tearDown(self):
        self.st.db.close()
        self.stack.close()
        self.h.close()

    def go_live(self, cleanable):
        app = {"state": {"kind": "data", **({"cleanable": cleanable} if cleanable else {})}}
        rid = self.st.new_release(project="notes", target="prod", sha="a" * 40, image_id="i",
                                  image_tag="t", app_toml=json.dumps(app), plan={},
                                  plan_hash="0" * 64, built_by="test")
        self.st.set_live("notes", "prod", rid, "a")
        return rid

    def set_data(self, **kw):
        t = self.project.targets["prod"]
        t = dataclasses.replace(t, data={**t.data, **kw})
        self.project = dataclasses.replace(self.project, targets={**self.project.targets, "prod": t})
        self.registry["notes"] = self.project

    def ask(self, action, box="dev", **fields):
        req = proto.parse(json.dumps(data_req(action, **fields)).encode())
        return cli.handle_request(self.h.platform, self.registry, self.st, req, "pull", box)

    def events(self, kind):
        return [r["msg"] for r in self.st.db.execute(
            "SELECT msg FROM events WHERE kind=? ORDER BY rowid", (kind,)).fetchall()]

    def test_rm_in_cleanable(self):
        a = self.ask("rm", paths=["cache/"])
        self.assertFalse(a["cut"])
        text = a["text"]
        self.assertTrue(text.startswith("notes/prod data rm: cache/\nremoved: 10 files and 2 "
                                        "directories, "), text)
        self.assertIn("free space: ", text)
        self.assertIn("1 files have other hard links", text)
        self.assertTrue((self.where / "cache").is_dir())
        self.assertEqual(os.listdir(self.where / "cache"), [])
        self.assertTrue(self.outside.exists())
        ev = self.events("data-rm")
        self.assertEqual(len(ev), 2)
        self.assertEqual(ev[0], "box dev (pull): start rm in cache/ (1 paths)")
        self.assertRegex(ev[1], r"^box dev \(pull\): end \(done\) rm in cache/ \(1 paths\): 10 "
                                r"files, 2 dirs, \d+ bytes unlinked, [\d.]+ s$")
        self.assertEqual(len(self.sent), 1)
        self.assertRegex(self.sent[0], r"^🧹 box dev unlinked [\d.]+ KiB in notes/prod cache/ "
                                       r"\(10 files, free space [+−][\d.]+ \S+\)$")

    def test_prune_in_cleanable(self):
        text = self.ask("prune", dir="logs/2026", older_than="14d", glob="*.log")["text"]
        self.assertIn("older than 14d, names '*.log'", text)
        self.assertFalse((self.where / "logs" / "2026" / "d.log").exists())
        self.assertTrue((self.where / "logs" / "2026").is_dir())   # the named dir stays
        self.assertTrue((self.where / "logs" / "a.log").exists())  # not below logs/2026
        self.assertEqual(len(self.events("data-prune")), 2)

    def test_dry_run_deletes_nothing_and_says_so(self):
        before = sorted(str(p) for p in self.where.rglob("*"))
        text = self.ask("rm", paths=["cache/", "logs/a.log"], dry_run=True)["text"]
        self.assertEqual(sorted(str(p) for p in self.where.rglob("*")), before)
        self.assertIn("DRY RUN: nothing was removed", text)
        self.assertIn("would remove: 11 files", text)
        self.assertIn("without --dry-run", text)
        self.assertEqual(self.sent, [])
        ev = self.events("data-rm")
        self.assertEqual(len(ev), 1)
        self.assertIn("dry run (done)", ev[0])

    def test_mixed_in_and_out_is_refused_whole(self):
        before = sorted(str(p) for p in self.where.rglob("*"))
        for paths in (["cache/", "uploads/"], ["logs/a.log", "lo"],
                      ["cache/", "uploads/keep.bin"]):
            with self.subTest(paths=paths), self.assertRaisesRegex(
                    ConfigError, r"is not in a cleanable directory of the live release \("
                                 r"cleanable: cache/, logs/\) and the other paths are: a request "
                                 r"can't mix them .*Nothing was removed$"):
                self.ask("rm", paths=paths)
        # Wholly outside: a delete the owner approves (D3, tests/test_data_rm.py); this host
        # has no [backup], so there is nowhere to copy the files aside.
        for paths in (["cache-old/"], ["cachex"]):
            with self.subTest(paths=paths), self.assertRaisesRegex(
                    ConfigError, "^nowhere to copy the files aside; ask the operator$"):
                self.ask("rm", paths=paths)
        with self.assertRaisesRegex(ConfigError, "^nowhere to copy"):
            self.ask("prune", dir="uploads/", older_than="1d")
        self.assertEqual(sorted(str(p) for p in self.where.rglob("*")), before)
        self.assertEqual(self.events("data-rm")[-1], "box dev (pull): refused (no backup) "
                                                     "after " + self.events("data-rm")[-1].split(
                                                         "after ")[1])
        self.assertIn("refused (mixed)", self.events("data-rm")[0])
        self.assertFalse(any("uploads" in e for e in self.events("data-rm")))

    def test_no_cleanable_in_the_live_release(self):
        self.go_live(None)
        # Nothing is cleanable, so cache/ is a delete elsewhere (a plan; no [backup] here).
        with self.assertRaisesRegex(ConfigError, "^nowhere to copy the files aside"):
            self.ask("rm", paths=["cache/"])
        self.st.db.execute("DELETE FROM live")
        with self.assertRaisesRegex(ConfigError, "nothing is live for notes/prod"):
            self.ask("rm", paths=["cache/"])

    def test_the_live_release_is_checked_again_under_the_locks(self):
        real = DU.live_cleanable
        calls = []

        def flip(st, t):
            calls.append(1)
            if len(calls) == 2:          # a release without cache/ went live meanwhile
                self.go_live(["logs/"])
            return real(st, t)
        with mock.patch.object(DU, "live_cleanable", flip):
            with self.assertRaisesRegex(ConfigError, "cache/ is not in a cleanable directory"):
                self.ask("rm", paths=["cache/"])
        self.assertEqual(len(calls), 2)
        self.assertTrue((self.where / "cache" / "page.html").exists())

    def test_maint_off(self):
        self.set_data(maint=False)
        with self.assertRaisesRegex(ConfigError, "^maint is off for notes/prod"):
            self.ask("rm", paths=["cache/"])
        self.assertTrue((self.where / "cache" / "page.html").exists())

    def test_locks(self):
        fd = self.st.acquire("notes", "prod")
        try:
            with self.assertRaisesRegex(ConfigError, "^busy: a release, backup or job of "
                                                     "notes/prod is running; try again$"):
                self.ask("rm", paths=["cache/"])
        finally:
            os.close(fd)
        fd = self.st.acquire("notes", "_data-prod")
        try:
            with self.assertRaisesRegex(ConfigError, "a data operation of notes/prod is running"):
                self.ask("rm", paths=["cache/"])
        finally:
            os.close(fd)
        self.assertTrue((self.where / "cache" / "page.html").exists())
        self.assertIn("refused (busy)", self.events("data-rm")[0])

    def test_phase_import_and_publish_refuse(self):
        t = self.project.targets["prod"]
        recipe._phase_file(self.h.platform, t).write_text("{}")
        with self.assertRaisesRegex(ConfigError, "was interrupted; the operator runs huta reconcile"):
            self.ask("rm", paths=["cache/"])
        recipe._phase_file(self.h.platform, t).unlink()
        recipe.import_marker(self.h.platform, t).write_text("")
        with self.assertRaisesRegex(ConfigError, "a data import of notes/prod was interrupted"):
            self.ask("rm", paths=["cache/"])
        recipe.import_marker(self.h.platform, t).unlink()
        if self.h.platform.backup:
            base = D.backup_dir(self.h.platform, t)
            base.mkdir(parents=True, exist_ok=True)
            with D.publish_lock(base):
                with self.assertRaisesRegex(ConfigError, "being rotated or pinned"):
                    self.ask("rm", paths=["cache/"])
        self.assertTrue((self.where / "cache" / "page.html").exists())

    def test_open_files_note(self):
        real = F.clean

        def held(*a, **k):
            ans = real(*a, **k)
            ans["bytes"] = 200 << 20                  # unlinked, but the room didn't come back
            ans["after"] = dict(ans["before"])
            return ans
        with mock.patch.object(F, "clean", held):
            text = self.ask("rm", paths=["cache/"])["text"]
        self.assertIn("some deleted files are still open by a running process", text)

    def test_cut_says_run_again(self):
        real = F.clean
        with mock.patch.object(F, "clean", lambda *a, **k: real(*a, **k, entries=2)):
            a = self.ask("rm", paths=["cache/"])
        self.assertTrue(a["cut"])
        self.assertIn("stopped at the budget (500 000 removals or 20 s); run it again to go on",
                      a["text"])
        self.assertIn("end (cut)", self.events("data-rm")[1])

    def test_duplicates_and_nested_paths_count_once(self):
        one = self.ask("rm", paths=["cache/"], dry_run=True)["text"].split("\n")[2]
        many = self.ask("rm", paths=["cache/", "cache/thumbs/", "cache/", "cache/thumbs/deep/x.bin"],
                        dry_run=True)["text"].split("\n")[2]
        self.assertTrue(one.startswith("would remove: 10 files and 2 directories"), one)
        self.assertEqual(many, one)

    def test_lost_found_is_refused(self):
        with self.assertRaisesRegex(ConfigError, "^lost\\+found/x: lost\\+found is the "
                                                 "filesystem's own"):
            self.ask("rm", paths=["cache/", "lost+found/x"])
        with mock.patch.object(cli, "ctx", lambda name: (self.h.platform, self.project, self.st)):
            with self.assertRaisesRegex(ConfigError, "lost\\+found is the filesystem's own"):
                cli.cmd_data(argparse.Namespace(action="rm", project="notes", target="prod",
                                                paths=["lost+found"], depth=None,
                                                older_than=None, name=None, dry_run=False))
        self.assertTrue((self.where / "cache" / "page.html").exists())

    def test_box_budget_is_short_operator_long(self):
        seen = []
        real = F.clean
        with mock.patch.object(F, "clean", lambda *a, **k: seen.append(k["seconds"]) or real(*a, **k)), \
                mock.patch.object(cli, "ctx", lambda name: (self.h.platform, self.project, self.st)):
            self.ask("rm", paths=["cache/page.html"])
            cli.cmd_data(argparse.Namespace(action="rm", project="notes", target="prod",
                                            paths=["cache/thumbs"], depth=None,
                                            older_than=None, name=None, dry_run=False))
        self.assertEqual(seen, [F.BOX_CLEAN_SECONDS, F.CLEAN_SECONDS])
        self.assertEqual(F.BOX_CLEAN_SECONDS, 20)

    def test_a_killed_run_ends_in_an_event(self):
        self.ask("du")
        t = self.project.targets["prod"]
        self.assertIsNotNone(DU.known_cleanable(self.h.platform, self.st, t))
        with mock.patch.object(F, "clean", mock.Mock(side_effect=F.DataFsError("timeout"))):
            with self.assertRaisesRegex(ConfigError, "part may be removed: run it again to go on"):
                self.ask("prune", dir="logs/", older_than="90m")
        ev = self.events("data-prune")
        self.assertEqual(len(ev), 2)
        self.assertEqual(ev[0], "box dev (pull): start prune in logs/ older than 90m")
        self.assertRegex(ev[1], r"^box dev \(pull\): end \(timeout\) after [\d.]+ s, totals "
                                r"unknown; owner told$")
        self.assertEqual(self.sent, ["🧹 box dev cleaned in notes/prod logs/: interrupted "
                                     "(timeout), totals unknown"])
        self.assertIsNone(DU.known_cleanable(self.h.platform, self.st, t))   # dropped first

    def test_notice_throttle_folds_runs(self):
        self.ask("rm", paths=["cache/thumbs/"])
        self.ask("rm", paths=["cache/page.html"])
        self.ask("prune", dir="logs/", older_than="1d")
        self.assertEqual(len(self.sent), 1)                     # one per 10 minutes
        state = json.loads((self.h.platform.state_dir / "monitor" / "data-clean.json").read_text())
        pend = state["notes/prod"]["pending"]
        self.assertEqual((pend["runs"], pend["files"], pend["dirs"]), (2, 5, ["cache/", "logs/"]))
        self.assertEqual(DU.flush_notices(self.h.platform, self.st), 0)   # not due yet
        self.assertEqual(DU.flush_notices(self.h.platform, self.st,
                                          now=time.time() + DU.NOTICE_EVERY + 1), 1)
        self.assertRegex(self.sent[1], r"^🧹 box dev unlinked .* in notes/prod cache/, logs/ "
                                       r"\(5 files, free space [+−][\d.]+ \S+, 2 runs\)$")
        self.assertEqual(DU.flush_notices(self.h.platform, self.st,
                                          now=time.time() + DU.NOTICE_EVERY + 2), 0)

    def test_nothing_freed_sends_nothing(self):
        self.ask("rm", paths=["cache/nope"])
        self.assertEqual(self.sent, [])

    def test_operator_anywhere(self):
        out = io.StringIO()
        with mock.patch.object(cli, "ctx", lambda name: (self.h.platform, self.project, self.st)), \
                mock.patch.object(cli, "say", lambda m: out.write(m + "\n")):
            cli.cmd_data(argparse.Namespace(action="rm", project="notes", target="prod",
                                            paths=["uploads/keep.bin"], depth=None,
                                            older_than=None, name=None, dry_run=False))
            cli.cmd_data(argparse.Namespace(action="prune", project="notes", target="prod",
                                            paths=[""], depth=None, older_than="7d",
                                            name="*.log", dry_run=False))
        self.assertFalse((self.where / "uploads" / "keep.bin").exists())
        self.assertFalse((self.where / "logs" / "a.log").exists())
        self.assertTrue((self.where / "lost+found").is_dir())
        self.assertTrue((self.where / "logs" / "new.log").exists())
        self.assertIn("notes/prod data rm: uploads/keep.bin", out.getvalue())
        self.assertEqual(self.sent, [])                          # the operator: no notice
        self.assertTrue(self.events("data-rm")[0].startswith("host: start rm in the volume"))

    def test_du_marks_cleanable_and_feeds_the_warning(self):
        text = self.ask("du")["text"]
        self.assertRegex(text, r"in cleanable dirs \(cache/, logs/\): [\d.]+ KiB allocated, \d+ files")
        rows = {line.split()[-2] if line.endswith("[cleanable]") else line.split()[-1]:
                line.endswith("[cleanable]") for line in text.splitlines()
                if line.rstrip().endswith("/") or line.endswith("[cleanable]")}
        self.assertTrue(rows["cache/"])
        self.assertTrue(rows["cache/thumbs/"])
        self.assertFalse(rows["cache-old/"])
        self.assertFalse(rows["uploads/"])
        t = self.project.targets["prod"]
        known = DU.known_cleanable(self.h.platform, self.st, t)
        self.assertGreater(known, 0)
        use = {"size": 2 << 30, "used": int(1.9 * 2**30), "avail": 0, "files": 1000, "ffree": 900}
        with mock.patch.object(D, "max_size", lambda platform, t: None):
            self.assertIn("; in cleanable dirs: 0 GiB (huta data rm|prune)",
                          DU.warn_text(self.h.platform, t, use, 1 << 20))
            self.assertNotIn("cleanable", DU.warn_text(self.h.platform, t, use, None))
        self.go_live(["logs/"])                                   # other dirs: not quoted
        self.assertIsNone(DU.known_cleanable(self.h.platform, self.st, t))
        self.go_live(["cache/", "logs/"])
        self.assertIsNotNone(DU.known_cleanable(self.h.platform, self.st, t))
        self.ask("rm", paths=["cache/page.html"])                 # a delete makes it stale
        self.assertIsNone(DU.known_cleanable(self.h.platform, self.st, t))
        text = self.ask("du", dir="uploads")["text"]
        self.assertIn("(none below this directory)", text)
        text = self.ask("du", dir="cache/thumbs")["text"]
        self.assertIn("in cleanable dirs (cache/)", text)


class Client(unittest.TestCase):
    def run_client(self, *argv):
        sent = []
        with mock.patch.object(client, "_send", lambda req, wait: sent.append(req) or
                               {"ok": True, "text": "x", "cut": True}), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
            rc = client.main(list(argv))
        return rc, sent, err.getvalue()

    def test_requests(self):
        rc, sent, err = self.run_client("data", "rm", "notes", "prod", "cache/", "tmp/x", "--dry-run")
        self.assertEqual(rc, 0)
        self.assertEqual({k: v for k, v in sent[0].items() if k not in ("id", "v")},
                         {"op": "data", "project": "notes", "target": "prod", "action": "rm",
                          "paths": ["cache/", "tmp/x"], "dry_run": True})
        self.assertIn("run the same command again", err)
        proto.parse(json.dumps(sent[0]).encode())
        _rc, sent, _err = self.run_client("data", "prune", "notes", "prod", "logs/",
                                          "--older-than", "14d", "--name", "*.log")
        self.assertEqual({k: v for k, v in sent[0].items() if k not in ("id", "v")},
                         {"op": "data", "project": "notes", "target": "prod", "action": "prune",
                          "dir": "logs/", "older_than": "14d", "glob": "*.log"})
        proto.parse(json.dumps(sent[0]).encode())

    def test_usage(self):
        for argv in (("data", "prune", "notes", "prod", "logs/"),
                     ("data", "rm", "notes", "prod"),
                     ("data", "rm", "notes", "prod", "x", "--older-than", "1d"),
                     ("data", "du", "notes", "prod", "a", "b")):
            with self.subTest(argv=argv):
                rc, sent, _err = self.run_client(*argv)
                self.assertNotEqual(rc, 0)
                self.assertEqual(sent, [])


if __name__ == "__main__":
    unittest.main()
