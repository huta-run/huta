"""A full data volume, milestone D4 (docs/PLAN-data-files.md): `[[maint]]` in app.toml, its 🛠
plan lines (infra, never one-tap-clean), the registry's data.maint_per_day and data.output,
`huta maint` (list, run, result) for a box and the operator, the request's refusals (grant,
transport, cap, a full volume, anything else holding the data), the unit's work (stop, a quiet
copy pinned as a recovery point, one hardened container with no network or secrets on the live
volume, start), its outcomes (applied with the exit code, failed when the copy fails,
needs-human on a timeout with the site left stopped), the stored output and who may read it,
`huta data undo` of a run, `huta data runs`, and the sweep. Docker's `run`, `kill`, `rm` and
`ps` for the maint container are faked here (MaintDocker); crashes after every durable step are
in tests/test_crash.py (MaintCrash), on the same fixture."""

from __future__ import annotations

import argparse
import dataclasses
import io
import json
import os
import shutil
import time
import unittest
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from unittest import mock

from tests._util import IMAGE, ROOT, SHA, etc_copy, load
from tests.fakehost import FakeHost
from tests.test_data_rm import Fixture, data_req

from huta import cfg, cli, client, data as D, datafs as F, dataop as DO, maint as M, proto
from huta import recipe
from huta import store as S
from huta import watch as W
from huta.cfg import ConfigError, parse_app_toml

SHA1 = "1" * 40
RLO = "‮"
COMPACT = {"name": "compact", "cmd": ["python", "/app/app.py", "compact"], "timeout": 600}
SLOW = {"name": "slow", "cmd": ["/app/slow.sh", "--all"], "timeout": 60, "room": 0}


def real_statvfs(path, timeout=5):
    s = os.statvfs(path)
    return {"size": s.f_blocks * s.f_frsize, "used": (s.f_blocks - s.f_bfree) * s.f_frsize,
            "avail": s.f_bavail * s.f_frsize, "files": s.f_files, "ffree": s.f_ffree}


class MaintDocker:
    """The maint container, in a file so a forked (crashing) child and the parent agree:
    whether it exists, what each run was given, and what it wrote to the fake data model. A
    run writes "maint:<name>" to the target's data (as a maint does), and fails the test's
    invariant if no kept recovery point of the run exists when it starts."""

    def __init__(self, host: FakeHost, fixture):
        self.h, self.f = host, fixture
        self.path = host.root / "maint-docker.json"
        self._save({"present": False, "running": False, "runs": [], "no_point": [],
                    "overlap": []})
        real_started = host._started

        def started(cid):
            # An app container starting while a maint container exists: never allowed.
            if self.present():
                v = self._load()
                v["overlap"].append(cid)
                self._save(v)
            return real_started(cid)
        host._started = started
        self.exit, self.timeout, self.output = 0, False, b"done: 3 files compacted\n"
        self.sticky = False                   # a container that never goes away
        self.linger = False                   # exited, but --rm hasn't removed it yet
        self.keeps_running = False            # the client ended, the container didn't

    def _load(self):
        return json.loads(self.path.read_text())

    def _save(self, v):
        tmp = self.path.with_name(f".maint.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(v))
        os.replace(tmp, self.path)

    def present(self) -> bool:
        return self._load()["present"]

    def runs(self) -> list:
        return self._load()["runs"]

    def docker(self, args, timeout=60):
        v = self._load()
        if args[0] == "kill" and not self.sticky:
            v["running"] = False
            self._save(v)
            return 0, ""
        if args[0] == "rm" and not self.sticky:
            v["present"] = v["running"] = False
            self._save(v)
            return 0, ""
        if args[0] == "ps":
            return 0, "cid-maint\n" if v["present"] else ""
        if args[0] == "inspect":
            if not v["present"]:
                return 1, ""
            return 0, "true\n" if v["running"] else "false\n"
        return 0, ""

    def container(self, args, env, timeout, name):
        st = self.h.store()
        try:
            point = st.db.execute("SELECT * FROM restore_points WHERE kind='maint' AND"
                                  " state='kept' ORDER BY created DESC LIMIT 1").fetchone()
        finally:
            st.db.close()
        v = self._load()
        if point is None:
            v["no_point"].append(name)
        v["present"] = v["running"] = True
        v["runs"].append({"args": args, "env": env, "timeout": timeout, "name": name})
        self._save(v)
        self.h._op("maint container started")
        d = self.h._load("data")
        e = d.setdefault("notes/prod", {"writes": [], "copy": None, "overlaps": []})
        e["writes"].append(f"maint:{env['HUTA_MAINT']}")
        self.h._save("data", d)
        self.h._op("maint wrote")
        if self.timeout:
            return {"exit": 124, "seconds": float(timeout), "output": b"partial\n", "cut": False,
                    "timed_out": True}
        v = self._load()
        if self.linger:
            v["running"] = False
        elif not self.keeps_running:
            v["present"] = v["running"] = False   # --rm
        self._save(v)
        self.h._op("maint container exited")
        return {"exit": self.exit, "seconds": 2.5, "output": self.output, "cut": False,
                "timed_out": False}


class MaintFixture(Fixture):
    """D3's notes/prod fixture (release r1 live on slot a, a real directory as the volume, a
    backup directory), with [[maint]] in the live release and the maint container faked."""

    def __init__(self, stack: ExitStack, inline_children: bool = False, maint=(COMPACT, SLOW)):
        super().__init__(stack, inline_children)
        rel = self.st.release(self.r1)
        app = json.loads(rel["app_toml"])
        app["maint"] = [dict(m) for m in maint]
        self.st.db.execute("UPDATE releases SET app_toml=? WHERE id=?", (json.dumps(app), self.r1))
        self.docker = MaintDocker(self.h, self)
        stack.enter_context(mock.patch.object(M, "_docker", self.docker.docker))
        stack.enter_context(mock.patch.object(M, "_container", self.docker.container))
        stack.enter_context(mock.patch.object(M, "time", _fast_time()))
        stack.enter_context(mock.patch.object(F, "statvfs", real_statvfs))
        self.units: list[str] = []

    def maint(self, name="compact", box="dev", transport="pull"):
        """A box's request (op maint), its unit not started: returns the run id."""
        with mock.patch.object(M, "_start_unit",
                               lambda platform, t, pid, timeout: self.units.append(pid)), \
                mock.patch.object(M, "run_lock_held", lambda platform, pid: True):
            req = proto.parse(json.dumps({"v": 1, "id": os.urandom(8).hex(), "op": "maint",
                                          "project": "notes", "target": "prod",
                                          "maint": name}).encode())
            return cli.handle_request(self.h.platform, self.registry, self.st, req, transport,
                                      box)["run"]

    def ask_maint(self, box="dev", **fields):
        req = proto.parse(json.dumps({"v": 1, "id": os.urandom(8).hex(), "op": "maint",
                                      "project": "notes", "target": "prod", **fields}).encode())
        return cli.handle_request(self.h.platform, self.registry, self.st, req, "pull", box)

    def run_unit(self, pid) -> int:
        return DO.run_op(self.h.platform, self.registry, self.st, pid, lambda _m: None)

    def state(self, pid):
        return self.st.plan_row(pid)["state"]

    def writes(self):
        return self.h.data_state(self.t)["writes"]

    def set_project(self, **kw):
        self.project = dataclasses.replace(self.project, **kw)
        self.registry["notes"] = self.project
        self.t = self.project.targets["prod"]


def _fast_time():
    import types
    ns = types.SimpleNamespace(**{n: getattr(time, n) for n in dir(time) if not n.startswith("_")})
    ns.sleep = lambda _s: None
    return ns


class Base(unittest.TestCase):
    inline_children = False

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.f = MaintFixture(self.stack, self.inline_children)


# ------------------------------------------------------------------ app.toml

class Contract(unittest.TestCase):
    BASE = (ROOT / "examples/notes/deploy/app.toml").read_text().split("\n# A data snapshot")[0]

    def parse(self, maint: str, base: str | None = None):
        return parse_app_toml((base or self.BASE) + "\n" + maint, "notes")

    def test_parsed(self):
        app = self.parse('[[maint]]\nname = "compact"\ncmd = ["node", "scripts/compact.js"]\n'
                         'timeout = "15m"\nroom = "200m"\n\n'
                         '[[maint]]\nname = "vacuum"\ncmd = ["/usr/bin/sqlite3", "x"]\n'
                         'room = "0"\ncomponent = "web"\n')
        self.assertEqual(app["maint"], [
            {"name": "compact", "cmd": ["node", "scripts/compact.js"], "timeout": 900,
             "room": 200 << 20},
            {"name": "vacuum", "cmd": ["/usr/bin/sqlite3", "x"], "timeout": 600, "room": 0,
             "component": "web"}])

    def test_absent_or_empty_adds_no_key(self):
        self.assertNotIn("maint", parse_app_toml(self.BASE, "notes"))
        app = parse_app_toml(self.BASE.replace('order = ["web"]\n',
                                               'order = ["web"]\nmaint = []\n', 1), "notes")
        self.assertNotIn("maint", app)

    def test_refusals(self):
        cases = {
            'name = "Bad"\ncmd = ["x"]': "unique lowercase name",
            'name = "a"\ncmd = []': "argv list",
            'name = "a"\ncmd = "x --y"': "argv list",
            'name = "a"\ncmd = ["x\\u0000"]': "argv list",
            'name = "a"\ncmd = ["/data/run.sh"]': "lies on the data volume",
            'name = "a"\ncmd = ["/data"]': "lies on the data volume",
            'name = "a"\ncmd = ["/app/../data/x"]': "lies on the data volume",
            'name = "a"\ncmd = ["bin/x"]': "is relative",
            'name = "a"\ncmd = ["x"]\ntimeout = "31m"': "out of range",
            'name = "a"\ncmd = ["x"]\nroom = "5%"': "size like",
            'name = "a"\ncmd = ["x"]\ncomponent = "nope"': "component must be one of",
            'name = "a"\ncmd = ["x"]\nshell = true': "keys are name, cmd",
        }
        for body, why in cases.items():
            with self.subTest(body=body), self.assertRaisesRegex(ConfigError, why):
                self.parse(f"[[maint]]\n{body}\n")
        with self.assertRaisesRegex(ConfigError, "unique"):
            self.parse('[[maint]]\nname = "a"\ncmd = ["x"]\n[[maint]]\nname = "a"\ncmd = ["y"]\n')
        with self.assertRaisesRegex(ConfigError, "at most 10"):
            self.parse("".join(f'[[maint]]\nname = "m{i}"\ncmd = ["x"]\n' for i in range(11)))
        # /data2 is not under /data.
        self.assertEqual(self.parse('[[maint]]\nname = "a"\ncmd = ["/data2/x"]\n')["maint"][0]
                         ["cmd"], ["/data2/x"])

    def test_needs_data_state_and_a_data_component(self):
        stateless = self.BASE.replace('data = "/data"', "").replace('kind = "data"',
                                                                   'kind = "none"')
        with self.assertRaisesRegex(ConfigError, r'\[\[maint\]\] needs \[state\] kind = "data"'):
            self.parse('[[maint]]\nname = "a"\ncmd = ["x"]\n', stateless)


class Registry(unittest.TestCase):
    def setUp(self):
        self.etc = etc_copy()
        self.addCleanup(shutil.rmtree, self.etc, True)

    def edit(self, new):
        f = self.etc / "projects.d" / "notes.toml"
        f.write_text(f.read_text().replace('concurrent = true }', f'concurrent = true, {new} }}'))
        return load(self.etc)[1]["notes"].targets["prod"]

    def test_defaults_are_not_written(self):
        t = load(self.etc)[1]["notes"].targets["prod"]
        self.assertNotIn("maint_per_day", t.data)
        self.assertNotIn("output", t.data)
        self.assertEqual((D.maint_per_day(t), D.output(t)), (12, False))
        t = self.edit("maint_per_day = 12, output = false")
        self.assertNotIn("maint_per_day", t.data)
        self.assertNotIn("output", t.data)

    def test_set(self):
        t = self.edit("maint_per_day = 3, output = true")
        self.assertEqual((t.data["maint_per_day"], t.data["output"]), (3, True))
        self.assertEqual((D.maint_per_day(t), D.output(t)), (3, True))

    def test_bad(self):
        for bad in ("maint_per_day = 0", "maint_per_day = 101", 'maint_per_day = "3"',
                    'output = "yes"'):
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                self.edit(bad)


class PlanLines(unittest.TestCase):
    def test_lines(self):
        self.assertEqual(M.plan_lines([COMPACT], [dict(COMPACT)]), [])
        new = M.plan_lines([], [COMPACT])
        self.assertEqual(len(new), 1)
        self.assertTrue(new[0].startswith("🛠 maint compact (new, "))
        self.assertIn("a box may run it on the live data at any time, without a tap; the site "
                      "stops while it runs", new[0])
        self.assertIn("Runs python /app/app.py compact;", new[0])
        self.assertIn("at most 10 min, needs 5 % of the volume (default) free", new[0])
        changed = M.plan_lines([COMPACT], [{**COMPACT, "cmd": ["python", "x y", f"a{RLO}b"]}])
        self.assertIn("(changed, ", changed[0])
        self.assertIn("python 'x y' 'a\\u202eb'", changed[0])      # quoted, bidi escaped
        self.assertNotIn(RLO, changed[0])
        self.assertEqual(M.plan_lines([COMPACT], []), ["🛠 maint compact removed"])
        self.assertIn("needs none free", M.plan_lines([], [SLOW])[0])

    def test_a_release_adding_maint_is_infra_and_not_one_tap(self):
        from huta import notify as N, runtime as R
        etc = etc_copy()
        h = FakeHost()
        try:
            _plat, reg = load(etc)
            project, t = reg["notes"], reg["notes"].targets["prod"]
            base = Contract.BASE + "\n"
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
                    r0 = cli.plan_release(h.platform, project, st, t, "c" * 40, IMAGE,
                                          "huta-build/notes:z", gh)
                    p0 = json.loads(st.release(r0)["plan"])
                    self.assertEqual(p0["changes"], [])
                    gh.read_file.return_value = base + (
                        '\n[[maint]]\nname = "compact"\ncmd = ["python", "/app/app.py", '
                        '"compact"]\n')
                    r2 = cli.plan_release(h.platform, project, st, t, "b" * 40, IMAGE,
                                          "huta-build/notes:y", gh)
                    p2 = json.loads(st.release(r2)["plan"])
                    self.assertEqual(p2["class"], "infra")
                    self.assertEqual([c for c in p2["changes"] if c.startswith("🛠")],
                                     M.plan_lines([], [COMPACT]))
                    self.assertEqual(p2["effective"], p0["effective"])   # not in effective
                    self.assertEqual(W.one_tap_clean(t, st.release(r2)),
                                     (False, "the plan changes more than code"))
                    self.assertIn("🛠 maint compact (new, ", N.render(st, r2))
                    self.assertIn("python /app/app.py compact", N.render(st, r2))
                finally:
                    st.db.close()
        finally:
            h.close()
            shutil.rmtree(etc, ignore_errors=True)


class Proto(unittest.TestCase):
    def req(self, **f):
        return json.dumps({"v": 1, "id": "0" * 16, "op": "maint", "project": "notes",
                           "target": "prod", **f}).encode()

    def test_shapes(self):
        self.assertEqual(proto.parse(self.req())["op"], "maint")
        self.assertEqual(proto.parse(self.req(maint="compact"))["maint"], "compact")
        self.assertEqual(proto.parse(self.req(run="0a1b2c3d"))["run"], "0a1b2c3d")
        for bad in ({"maint": "Bad"}, {"run": "xyz"}, {"maint": "a", "run": "0a1b2c3d"},
                    {"cmd": ["x"]}, {"maint": 3}):
            with self.subTest(bad=bad), self.assertRaises(proto.RequestError):
                proto.parse(self.req(**bad))


# ------------------------------------------------------------------ the request

class Request(Base):
    def test_a_run_is_recorded_and_its_unit_started(self):
        f = self.f
        pid = f.maint()
        self.assertEqual(f.units, [pid])
        row = f.st.plan_row(pid)
        self.assertEqual((row["kind"], row["state"]), ("maint", S.APPROVED))
        plan = json.loads(row["plan"])
        self.assertEqual((plan["name"], plan["box"], plan["transport"], plan["live"]),
                         ("compact", "dev", "pull", f.r1))
        self.assertTrue(M.run_dir(f.h.platform, pid).is_dir())
        self.assertEqual(f.writes().count("maint:compact"), 0)     # nothing ran yet
        self.assertIn("accepted as run", f.events("maint-run")[-1])

    def test_the_answer_says_what_happens(self):
        f = self.f
        with mock.patch.object(M, "_start_unit", lambda *a: None), \
                mock.patch.object(M, "run_lock_held", lambda *a: True):
            ans = f.ask_maint(maint="compact")
        self.assertIn(f"run {ans['run']} started in its own unit", ans["text"])
        self.assertIn("python /app/app.py compact with no network and no secrets", ans["text"])
        self.assertIn(f"huta maint notes prod --result {ans['run']}", ans["text"])
        self.assertIn("its output stays on the host", ans["text"])

    def refused(self, why, **kw):
        with self.assertRaisesRegex(ConfigError, why):
            self.f.maint(**kw)

    def test_refusals(self):
        f = self.f
        self.refused("the live release of notes/prod has no maint 'nope' \\(it has: compact, "
                     "slow\\)", name="nope")
        f.set_data(maint=False)
        self.refused("maint is off for notes/prod \\(the registry's data.maint\\)")
        f.set_data(maint=True)
        f.h.platform = dataclasses.replace(f.h.platform, pull={"container": "other"})
        self.refused("box dev is not the configured pull container")
        f.h.platform = dataclasses.replace(f.h.platform, pull={"container": "dev"})
        backup = f.h.platform.backup
        f.h.platform = dataclasses.replace(f.h.platform, backup=None)
        self.refused("nowhere to pin a recovery point")
        f.h.platform = dataclasses.replace(f.h.platform, backup=backup)
        with mock.patch.object(D, "mounted", lambda where: False):
            self.refused("is not mounted")
        self.assertEqual(f.st.db.execute("SELECT COUNT(*) FROM plans WHERE kind='maint'")
                         .fetchone()[0], 0)
        self.assertTrue(any("refused (maint off)" in m for m in f.events("maint-refused")))

    def test_busy_refusals(self):
        f = self.f
        with f.st.lock("notes", "prod"):
            self.refused("busy: a release, backup or job of notes/prod is running")
        with f.st.lock("notes", "_data-prod"):
            self.refused("a data operation of notes/prod is running")
        recipe._phase_set(f.h.platform, f.t, stage="data-op", op="rm", rid="0" * 8)
        self.refused("was interrupted")
        recipe._phase_clear(f.h.platform, f.t)
        recipe.import_marker(f.h.platform, f.t).write_text("x\n")
        self.refused("a data import of notes/prod was interrupted")
        recipe.import_marker(f.h.platform, f.t).unlink()
        base = D.backup_dir(f.h.platform, f.t)
        base.mkdir(parents=True)
        with D.publish_lock(base):
            self.refused("being rotated or pinned")
        pid = f.maint()
        self.refused(f"a maint run of notes/prod is being applied \\({pid}\\)")

    def test_full_inodes(self):
        f = self.f
        full = {"size": 100 << 20, "used": 10 << 20, "avail": 90 << 20, "files": 1000,
                "ffree": 5}
        with mock.patch.object(F, "statvfs", lambda *a, **k: full):
            self.refused("has 100 % of its inodes used \\(5 free\\) and maint compact needs "
                         "room to write")
            pid = f.maint(name="slow")                     # room = "0": it only deletes
        self.assertEqual(f.state(pid), S.APPROVED)

    def test_a_fast_unit_that_already_ended_counts_as_started(self):
        f = self.f

        def unit(platform, t, pid, timeout):
            DO.run_op(f.h.platform, f.registry, f.st, pid, lambda _m: None)
            return None
        with mock.patch.object(M, "_start_unit", unit):
            res = M.request(f.h.platform, f.st, f.project, f.t, "compact", "box dev",
                            box="dev", transport="pull")
        self.assertEqual(f.state(res["run"]), "applied")
        self.assertFalse(f.events("failed"))

    def test_full_volume(self):
        f = self.f
        full = {"size": 100 << 20, "used": 99 << 20, "avail": 1 << 20, "files": 10, "ffree": 5}
        with mock.patch.object(F, "statvfs", lambda *a, **k: full):
            self.refused("is 99 % full \\(1.0 MiB free\\) and maint compact needs 5.0 MiB free")
            pid = f.maint(name="slow")                     # room = "0": runs anyway
        self.assertEqual(f.state(pid), S.APPROVED)
        with mock.patch.object(F, "statvfs", lambda *a, **k: None):
            f.st.db.execute("UPDATE plans SET state='failed' WHERE id=?", (pid,))
            self.refused("did not answer")

    def test_cap_counts_every_run_and_not_the_operators(self):
        f = self.f
        f.set_data(maint_per_day=2)
        a = f.maint()
        f.st.plan_transition(a, S.APPROVED, "failed", "test")
        b = f.maint()
        f.st.plan_transition(b, S.APPROVED, "applied", "test")
        self.refused("had 2 maint runs in the last 24 hours, the most the registry allows "
                     "\\(data.maint_per_day = 2, failures included\\)")
        with mock.patch.object(M, "_start_unit", lambda *a: None), \
                mock.patch.object(M, "run_lock_held", lambda *a: True):
            res = M.request(f.h.platform, f.st, f.project, f.t, "compact", "operator root")
        self.assertEqual(f.state(res["run"]), S.APPROVED)
        f.st.db.execute("UPDATE plans SET created=created-90000 WHERE id IN (?, ?)", (a, b))
        f.st.plan_transition(res["run"], S.APPROVED, "applied", "test")
        f.maint()                                          # a day later: room again

    def test_a_unit_that_does_not_start_fails_the_run(self):
        f = self.f
        with mock.patch.object(M, "_start_unit", lambda *a: "Failed to start"), \
                self.assertRaisesRegex(ConfigError, "did not start: Failed to start; nothing ran"):
            M.request(f.h.platform, f.st, f.project, f.t, "compact", "box dev", box="dev",
                      transport="pull")
        row = f.st.db.execute("SELECT * FROM plans WHERE kind='maint'").fetchone()
        self.assertEqual(row["state"], "failed")
        self.assertIn("did not start", f.events("maint-end")[-1])
        self.assertTrue(f.sent)


# ------------------------------------------------------------------ the unit

class Unit(Base):
    def test_applied(self):
        f = self.f
        pid = f.maint()
        self.assertEqual(f.run_unit(pid), 0)
        self.assertEqual(f.state(pid), "applied")
        self.assertIsNone(recipe._phase_get(f.h.platform, f.t))
        self.assertEqual(f.h.running(f.t), {"a": SHA1})              # started again
        self.assertIn("maint:compact", f.writes())
        self.assertFalse(f.docker.present())
        self.assertEqual(f.docker._load()["no_point"], [])
        self.assertEqual(f.docker._load()["overlap"], [])
        pt = f.st.db.execute("SELECT * FROM restore_points WHERE id=?", (pid,)).fetchone()
        self.assertEqual((pt["kind"], pt["state"], pt["release_id"]), ("maint", "kept", f.r1))
        msg = f.events("applied")[-1]
        self.assertIn("exit 0 after 2 s", msg)
        self.assertIn(f"undo: huta data undo {pid}", msg)
        self.assertIn(f"output 1 line kept 24 h (huta data result {pid})", msg)
        self.assertTrue(f.events("maint-start"))
        self.assertIn("applied", f.events("maint-end")[-1])
        self.assertTrue(any("🛠 maint compact on notes/prod (box dev" in s and "applied" in s
                            for s in f.sent))
        # The order of things on the host: stopped, copied, pinned, then the container.
        ops = f.h.ops()
        i = ops.index("maint container started")
        self.assertLess(ops.index("restore point pinned"), i)
        self.assertLess(ops.index("data copy"), ops.index("restore point pinned"))
        self.assertTrue(any(o.startswith("docker stop") for o in ops[:i]))

    def test_the_container(self):
        f = self.f
        pid = f.maint()
        f.run_unit(pid)
        run = f.docker.runs()[-1]
        args, env = run["args"], run["env"]
        self.assertEqual(args[:3], ["docker", "run", "--rm"])
        for flag in (["--name", "huta-maint_notes_prod"], ["--network", "none"],
                     ["--user", "29002:29002"], ["--read-only"], ["--cap-drop", "ALL"],
                     ["--security-opt", "no-new-privileges:true"], ["--memory", "512m"],
                     ["--cpus", "2.0"], ["--pids-limit", "256"],
                     ["--tmpfs", f"/tmp:size={64 << 20},mode=1777"], ["--pull", "never"],
                     ["--log-driver", "none"], ["--no-healthcheck"],
                     ["--label", "run.huta.project=notes"],
                     ["--label", "run.huta.target=prod"], ["--label", "run.huta.maint=compact"],
                     ["--mount", f"type=bind,source={f.where},target=/data"]):
            i = args.index(flag[0]) if len(flag) == 1 else next(
                i for i in range(len(args)) if args[i:i + len(flag)] == flag)
            self.assertGreaterEqual(i, 0, flag)
        self.assertNotIn("readonly", " ".join(a for a in args if a.startswith("type=bind")))
        image = f.st.release(f.r1)["image_id"]
        e = args.index("--entrypoint")
        self.assertEqual(args[e:], ["--entrypoint", "python", image, "/app/app.py", "compact"])
        self.assertEqual(run["timeout"], 600)
        self.assertEqual(set(env), {"NOTES_TITLE", "PRICE", "RELEASE_SHA", "HUTA_PROJECT",
                                    "HUTA_TARGET", "HUTA_MAINT"})        # no secrets
        self.assertNotIn("NOTES_TOKEN", " ".join(args))
        for k in env:
            self.assertIn(["--env", k], [args[i:i + 2] for i in range(len(args))])
        self.assertNotIn("$5", args)                                # values never on argv
        self.assertEqual(env["HUTA_MAINT"], "compact")

    def test_a_failing_command_is_applied_with_its_exit(self):
        f = self.f
        f.docker.exit = 3
        pid = f.maint()
        self.assertEqual(f.run_unit(pid), 0)
        self.assertEqual(f.state(pid), "applied")
        self.assertIn("exit 3 after", f.events("applied")[-1])
        self.assertEqual(f.h.running(f.t), {"a": SHA1})

    def test_a_timeout_leaves_the_site_stopped(self):
        f = self.f
        f.docker.timeout = True
        pid = f.maint(name="slow")
        self.assertEqual(f.run_unit(pid), 1)
        self.assertEqual(f.state(pid), S.NEEDS_HUMAN)
        self.assertEqual(f.h.running(f.t), {})
        self.assertFalse(f.docker.present())
        self.assertIsNone(recipe._phase_get(f.h.platform, f.t))
        self.assertEqual(recipe.stopped_marker(f.h.platform, f.t).read_text(), M.marker_text(pid))
        msg = f.events(S.NEEDS_HUMAN)[-1]
        self.assertIn("killed after its 1 min timeout", msg)
        self.assertIn("huta start notes prod", msg)
        self.assertIn(f"huta data undo {pid}", msg)
        self.assertTrue(any(s.startswith("⚠️ 🛠 maint slow") and "huta start notes prod" in s
                            for s in f.sent))
        f.h.reconcile(f.project, f.t)                       # stays stopped
        self.assertEqual(f.h.running(f.t), {})
        # The first way on: keep what it did.
        with mock.patch.object(cli, "ctx", lambda *a: (f.h.platform, f.project, f.st)), \
                mock.patch.object(cli, "settle_due", lambda *a: None):
            cli.cmd_start(argparse.Namespace(project="notes", target="prod", cmd="start"))
        self.assertIn(SHA1, f.h.running(f.t).values())

    def test_a_client_that_ends_while_the_container_runs_is_not_an_exit(self):
        f = self.f
        f.docker.keeps_running = True
        pid = f.maint()
        with mock.patch.object(M, "CONFIRM_SECONDS", 0):
            self.assertEqual(f.run_unit(pid), 1)
        self.assertEqual(f.state(pid), S.NEEDS_HUMAN)
        self.assertIn("the end of the maint container could not be confirmed",
                      f.events(S.NEEDS_HUMAN)[-1])
        self.assertFalse(f.docker.present())                 # killed and removed
        self.assertEqual(f.h.running(f.t), {})                # the app was never started
        self.assertNotIn("docker start a", f.h.ops()[f.h.ops().index("maint container started"):])

    def test_a_killed_client_or_a_docker_error_is_not_an_exit(self):
        for code in (-9, 125):
            with self.subTest(code=code):
                f = self.f
                f.docker.exit = code
                pid = f.maint()
                self.assertEqual(f.run_unit(pid), 1)
                self.assertEqual(f.state(pid), S.NEEDS_HUMAN)
                self.assertEqual(f.h.running(f.t), {})
                recipe.stopped_marker(f.h.platform, f.t).unlink()
                f.h.reconcile(f.project, f.t)

    def test_an_exited_container_not_yet_removed_is_confirmed(self):
        f = self.f
        f.docker.linger = True
        pid = f.maint()
        self.assertEqual(f.run_unit(pid), 0)
        self.assertEqual(f.state(pid), "applied")
        self.assertFalse(f.docker.present())

    def test_reconcile_does_not_trust_a_recorded_exit_with_a_container_there(self):
        f = self.f
        pid = f.maint()
        DO._stop_all(f.t)
        DO._phase(f.h.platform, f.t, pid, "exited", op="maint",
                  counts={"exit": 0, "seconds": 1.0, "free": 0})
        v = f.docker._load()
        v["present"] = v["running"] = True
        f.docker._save(v)
        f.h.reconcile(f.project, f.t)
        self.assertEqual(f.state(pid), S.NEEDS_HUMAN)
        self.assertFalse(f.docker.present())
        self.assertEqual(f.h.running(f.t), {})

    def test_operator_stop_survives_timeout_and_undo(self):
        f = self.f
        with mock.patch.object(cli, "ctx", lambda *a: (f.h.platform, f.project, f.st)):
            cli.cmd_stop(argparse.Namespace(project="notes", target="prod"))
        marker = recipe.stopped_marker(f.h.platform, f.t)
        f.docker.timeout = True
        pid = f.maint()
        f.run_unit(pid)
        self.assertEqual(f.state(pid), S.NEEDS_HUMAN)
        self.assertEqual(marker.read_text(), "stopped by the operator\n")    # not overwritten
        f.h.reconcile(f.project, f.t)
        DO.undo(f.h.platform, f.registry, f.st, pid, lambda _m: None)
        self.assertNotIn("maint:compact", f.writes())
        self.assertEqual(f.h.running(f.t), {})                 # still the operator's stop
        self.assertEqual(marker.read_text(), "stopped by the operator\n")

    def test_the_copy_and_the_undo_compare_content(self):
        f = self.f
        seen = {}
        real_copy, real_restore = D.copy_consistent, D.restore_pin
        with mock.patch.object(D, "copy_consistent", lambda *a, **k: seen.update(copy=k)
                               or real_copy(*a, **k)), \
                mock.patch.object(D, "restore_pin", lambda *a, **k: seen.update(restore=k)
                                  or real_restore(*a, **k)):
            pid = f.maint()
            f.run_unit(pid)
            DO.undo(f.h.platform, f.registry, f.st, pid, lambda _m: None)
        self.assertEqual(seen["copy"], {"quiet": True, "checksum": True})
        self.assertEqual(seen["restore"], {"checksum": True})

    def test_a_timeout_whose_container_stays_keeps_the_phase(self):
        f = self.f
        f.docker.timeout = True
        f.docker.sticky = True
        pid = f.maint(name="slow")
        f.run_unit(pid)
        self.assertEqual(f.state(pid), S.NEEDS_HUMAN)
        self.assertIn("would not go away", f.events(S.NEEDS_HUMAN)[-1])
        self.assertEqual(recipe._phase_get(f.h.platform, f.t)["step"], "running")
        with self.assertRaisesRegex(recipe.RecipeError, "would not go away"):
            f.h.reconcile(f.project, f.t)
        f.docker.sticky = False
        f.h.reconcile(f.project, f.t)
        self.assertIsNone(recipe._phase_get(f.h.platform, f.t))
        self.assertEqual(f.h.running(f.t), {})               # still stopped (needs-human)

    def test_a_failed_copy_runs_nothing(self):
        f = self.f
        pid = f.maint()
        with mock.patch.object(D, "copy_consistent",
                               mock.Mock(side_effect=D.DataError("rsync: no space"))):
            self.assertEqual(f.run_unit(pid), 1)
        self.assertEqual(f.state(pid), "failed")
        self.assertIn("the copy before the maint failed: DataError: rsync: no space; nothing ran",
                      f.events("failed")[-1])
        self.assertEqual(f.docker.runs(), [])
        self.assertEqual(f.h.running(f.t), {"a": SHA1})
        self.assertIsNone(recipe._phase_get(f.h.platform, f.t))

    def test_rechecks_in_the_unit(self):
        f = self.f
        pid = f.maint()
        rel = f.st.release(f.r1)
        app = json.loads(rel["app_toml"])
        app["maint"][0]["cmd"] = ["python", "other.py"]
        f.st.db.execute("UPDATE releases SET app_toml=? WHERE id=?", (json.dumps(app), f.r1))
        self.assertEqual(f.run_unit(pid), 1)
        self.assertEqual(f.state(pid), "failed")
        self.assertIn("the live release's maint compact changed; nothing ran",
                      f.events("failed")[-1])
        self.assertEqual(f.docker.runs(), [])
        self.assertEqual(f.h.running(f.t), {"a": SHA1})

    def test_the_image_is_checked(self):
        f = self.f
        pid = f.maint()
        with mock.patch.object(recipe, "check_image",
                               mock.Mock(side_effect=recipe.RecipeError("image runs as root"))):
            self.assertEqual(f.run_unit(pid), 1)
        self.assertIn("the live image: image runs as root", f.events("failed")[-1])
        self.assertEqual(f.docker.runs(), [])

    def test_an_operator_stopped_target_stays_stopped(self):
        f = self.f
        with mock.patch.object(cli, "ctx", lambda *a: (f.h.platform, f.project, f.st)):
            cli.cmd_stop(argparse.Namespace(project="notes", target="prod"))
        pid = f.maint()
        self.assertEqual(f.run_unit(pid), 0)
        self.assertIn("the target stays stopped", f.events("applied")[-1])
        self.assertEqual(f.h.running(f.t), {})

    def test_finish_reconciles_a_killed_unit(self):
        f = self.f
        pid = f.maint()
        DO._phase(f.h.platform, f.t, pid, "running", op="maint")
        DO.run_op(f.h.platform, f.registry, f.st, pid, lambda _m: None, finish=True)
        self.assertEqual(f.state(pid), S.NEEDS_HUMAN)
        self.assertIsNone(recipe._phase_get(f.h.platform, f.t))

    def test_reconcile_fails_a_run_that_never_started(self):
        f = self.f
        pid = f.maint()
        with mock.patch.object(M, "run_lock_held", lambda *a: True):
            f.h.reconcile(f.project, f.t)
        self.assertEqual(f.state(pid), S.APPROVED)            # its unit waits for the lock
        f.h.reconcile(f.project, f.t)
        self.assertEqual(f.state(pid), "failed")
        self.assertIn("interrupted before it started", f.events("failed")[-1])


class Output(Base):
    def done(self, output=b"line one\nsecret dropme here\nline three\n"):
        f = self.f
        f.set_project(log_drop=("dropme",))
        f.docker.output = output
        pid = f.maint()
        f.run_unit(pid)
        return pid

    def test_stored_through_the_gate_root_only(self):
        f = self.f
        pid = self.done()
        out = M.run_dir(f.h.platform, pid) / "output.txt"
        self.assertEqual(out.read_text(), "line one\nline three")
        self.assertEqual(out.stat().st_mode & 0o777, 0o600)

    def test_the_box_sees_no_output_by_default(self):
        f = self.f
        pid = self.done()
        ans = f.ask_maint(run=pid)
        self.assertEqual(ans["state"], "applied")
        self.assertIn("exit 0 after", ans["text"])
        self.assertIn("free space", ans["text"])
        self.assertNotIn("line one", ans["text"])
        self.assertIn("kept on the host only (the registry's data.output is off)", ans["text"])
        f.set_data(output=True)
        ans = f.ask_maint(run=pid)
        self.assertIn("line one\nline three", ans["text"])
        self.assertNotIn("dropme", ans["text"])

    def test_the_host_reads_it(self):
        f = self.f
        pid = self.done()
        out = io.StringIO()
        with mock.patch.object(cli, "ctx", lambda *a: (f.h.platform, f.registry, f.st)), \
                mock.patch.object(cli, "say", lambda m: out.write(m + "\n")):
            cli.cmd_data(argparse.Namespace(action="result", project=pid, target=None,
                                            paths=[]))
        self.assertIn("line one", out.getvalue())
        with mock.patch.object(cli, "ctx", lambda *a: (f.h.platform, f.registry, f.st)), \
                self.assertRaisesRegex(ConfigError, "no maint run 0000000a"):
            cli.cmd_data(argparse.Namespace(action="result", project="0000000a", target=None,
                                            paths=[]))

    def test_another_targets_run_is_not_shown(self):
        f = self.f
        pid = self.done()
        other = f.project.targets["staging"]
        with self.assertRaisesRegex(ConfigError, f"no maint run {pid} of notes/staging"):
            M.result_text(f.h.platform, f.st, f.project, other, pid, box=True)



class Views(Base):
    def test_list_and_runs(self):
        f = self.f
        pid = f.maint()
        f.run_unit(pid)
        text = f.ask_maint()["text"]
        self.assertIn(f"notes/prod maint of the live release {f.r1}", text)
        self.assertIn("compact: python /app/app.py compact", text)
        self.assertIn("slow: /app/slow.sh --all", text)
        self.assertIn("at most 1 min, needs none free", text)
        self.assertIn("1 of 12 runs used in the last 24 hours", text)
        self.assertIn(f"{pid}", text)
        runs = DO.runs_text(f.h.platform, f.st, f.project, f.t)
        self.assertIn("notes/prod maint runs (newest first):", runs)
        self.assertIn(pid, runs)

    def test_client(self):
        sent = []
        answers = [{"ok": True, "text": "started", "run": "0a1b2c3d"},
                   {"ok": True, "text": "still", "state": "approved"},
                   {"ok": True, "text": "done", "state": "applied"}]
        with mock.patch.object(client, "_send", lambda req, wait: sent.append(req) or
                               answers.pop(0)), \
                mock.patch.object(client, "_after_command", lambda: None), \
                mock.patch.object(client.time, "sleep", lambda s: None), \
                redirect_stdout(io.StringIO()) as out:
            self.assertEqual(client.main(["maint", "notes", "prod", "compact", "--wait"]), 0)
        self.assertEqual(sent[0]["maint"], "compact")
        self.assertEqual(sent[1]["run"], "0a1b2c3d")
        self.assertIn("done", out.getvalue())
        with mock.patch.object(client, "_send", lambda req, wait: sent.append(req) or
                               {"ok": True, "text": "x"}), \
                mock.patch.object(client, "_after_command", lambda: None), \
                redirect_stdout(io.StringIO()):
            client.main(["maint", "notes", "prod"])
            self.assertNotIn("maint", sent[-1])
            client.main(["maint", "notes", "prod", "--result", "0a1b2c3d"])
            self.assertEqual(sent[-1]["run"], "0a1b2c3d")

    def test_host_cli(self):
        f = self.f
        out = io.StringIO()
        with mock.patch.object(cli, "ctx", lambda *a: (f.h.platform, f.project, f.st)), \
                mock.patch.object(cli, "say", lambda m: out.write(m + "\n")), \
                mock.patch.object(M, "_start_unit", lambda *a: None), \
                mock.patch.object(M, "run_lock_held", lambda *a: True):
            cli.cmd_maint(argparse.Namespace(project="notes", target="prod", name=None))
            self.assertIn("compact: python /app/app.py compact", out.getvalue())
            cli.cmd_maint(argparse.Namespace(project="notes", target="prod", name="compact"))
        self.assertIn("outcome: huta data result ", out.getvalue())
        row = f.st.db.execute("SELECT * FROM plans WHERE kind='maint'").fetchone()
        self.assertIsNone(json.loads(row["plan"])["box"])


class Undo(Base):
    def test_undo_after_applied(self):
        f = self.f
        pid = f.maint()
        before = list(f.writes())
        f.run_unit(pid)
        self.assertIn("maint:compact", f.writes())
        DO.undo(f.h.platform, f.registry, f.st, pid, lambda _m: None)
        self.assertNotIn("maint:compact", f.writes())
        self.assertEqual(f.writes()[:len(before)], before)
        self.assertEqual(f.h.running(f.t), {"a": SHA1})
        self.assertIsNone(recipe._phase_get(f.h.platform, f.t))
        self.assertFalse(recipe.stopped_marker(f.h.platform, f.t).exists())
        self.assertIn("end: the volume is back", f.events("maint-undo")[-1])

    def test_undo_after_needs_human_starts_the_site(self):
        f = self.f
        f.docker.timeout = True
        pid = f.maint()
        f.run_unit(pid)
        self.assertEqual(f.h.running(f.t), {})
        DO.undo(f.h.platform, f.registry, f.st, pid, lambda _m: None)
        self.assertNotIn("maint:compact", f.writes())
        self.assertEqual(f.h.running(f.t), {"a": SHA1})

    def test_an_interrupted_undo_keeps_the_site_stopped(self):
        f = self.f
        pid = f.maint()
        f.run_unit(pid)
        with mock.patch.object(D, "restore_pin", mock.Mock(side_effect=D.DataError("rsync"))), \
                self.assertRaisesRegex(ConfigError, f"run huta data undo {pid} again"):
            DO.undo(f.h.platform, f.registry, f.st, pid, lambda _m: None)
        self.assertEqual(f.h.running(f.t), {})
        self.assertIsNone(recipe._phase_get(f.h.platform, f.t))
        f.h.reconcile(f.project, f.t)
        self.assertEqual(f.h.running(f.t), {})
        DO.undo(f.h.platform, f.registry, f.st, pid, lambda _m: None)
        self.assertEqual(f.h.running(f.t), {"a": SHA1})

    def test_refusals(self):
        f = self.f
        pid = f.maint()
        with mock.patch.object(D, "copy_consistent", mock.Mock(side_effect=D.DataError("x"))):
            f.run_unit(pid)
        with self.assertRaisesRegex(ConfigError, "is failed: the command never ran"):
            DO.undo(f.h.platform, f.registry, f.st, pid, lambda _m: None)
        pid = f.maint()
        f.run_unit(pid)
        f.st.db.execute("UPDATE restore_points SET state='dropped' WHERE id=?", (pid,))
        with self.assertRaisesRegex(ConfigError, "recovery point of maint run .* is gone"):
            DO.undo(f.h.platform, f.registry, f.st, pid, lambda _m: None)


class Sweep(Base):
    def test_outputs_and_points_go(self):
        f = self.f
        pid = f.maint()
        f.run_unit(pid)
        out = M.run_dir(f.h.platform, pid) / "output.txt"
        now = time.time()
        M.sweep(f.h.platform, f.registry, f.st, now=now + 3600)
        self.assertTrue(out.exists())
        M.sweep(f.h.platform, f.registry, f.st, now=now + M.OUTPUT_KEEP + 60)
        self.assertFalse(out.exists())
        self.assertEqual(f.st.db.execute("SELECT state FROM restore_points WHERE id=?", (pid,))
                         .fetchone()[0], "kept")
        dropped = []
        with mock.patch.object(D, "drop_pin", lambda platform, t, rid: dropped.append(rid)):
            self.assertEqual(M.sweep(f.h.platform, f.registry, f.st,
                                     now=now + M.PIN_KEEP + 60), 1)
        self.assertEqual(dropped, [pid])
        self.assertEqual(f.st.db.execute("SELECT state FROM restore_points WHERE id=?", (pid,))
                         .fetchone()[0], "dropped")
        self.assertFalse(M.run_dir(f.h.platform, pid).exists())
        self.assertIn("removed after 7 days", f.events("maint-undo")[-1])

    def test_a_stale_run_is_failed(self):
        f = self.f
        pid = f.maint()
        M.sweep(f.h.platform, f.registry, f.st, now=time.time() + 60)
        self.assertEqual(f.state(pid), S.APPROVED)
        M.sweep(f.h.platform, f.registry, f.st, now=time.time() + 700)
        self.assertEqual(f.state(pid), "failed")

    def test_release_restore_points_ignore_maint_points(self):
        f = self.f
        for _ in range(max(2, f.t.keep_releases) + 1):
            pid = f.maint()
            f.run_unit(pid)
        recipe.prune_restore_points(f.h.platform, f.st, f.t, lambda _m: None)
        self.assertEqual(f.st.db.execute("SELECT COUNT(*) FROM restore_points WHERE kind='maint'"
                                         " AND state='kept'").fetchone()[0],
                         max(2, f.t.keep_releases) + 1)


class Container(unittest.TestCase):
    """The real runner, on a plain process instead of docker run."""

    def test_output_is_capped_and_drained(self):
        with mock.patch.object(M, "_docker", lambda *a, **k: (0, "")):
            res = M._container(["python3", "-c", "import sys; sys.stdout.write('y' * 600000)"],
                               {}, 30, "x")
        self.assertEqual((res["exit"], res["timed_out"], res["cut"]), (0, False, True))
        self.assertEqual(len(res["output"]), M.OUT_MAX)

    def test_timeout_kills(self):
        killed = []
        with mock.patch.object(M, "_docker", lambda args, timeout=60: killed.append(args)
                               or (0, "")):
            res = M._container(["sleep", "0.5"], {}, 0.1, "huta-maint_x_y")
        self.assertTrue(res["timed_out"])
        self.assertEqual(res["exit"], 124)
        self.assertEqual(killed, [["kill", "huta-maint_x_y"]])


if __name__ == "__main__":
    unittest.main()
