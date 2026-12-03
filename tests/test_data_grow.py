"""The disk reserve and growing a data volume with one tap (docs/PLAN-data-grow.md, R1-R3).

R1: [disk] reserve, data.room() (the right filesystem, hard links once), snapprep's room check,
the host-disk warning. R2: `huta data grow` (the refusals, the plan and its Telegram card,
approval with its re-check, the grow file and the size that counts, Reject, expiry, the rate
limit, the sweep). R3: the release plan's 💾 line and its plan-time refusal. Crashes after
every grow step are in tests/test_crash.py (DataGrowCrash), on GrowFixture."""

from __future__ import annotations

import dataclasses
import io
import json
import os
import subprocess
import time
import types
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from tests._util import app_toml, etc_copy, load
from tests.test_data_rm import Fixture, data_req

from huta import cli, client, data as D, datagrow as DG, datause as DU, proto
from huta import notify as N
from huta import snapprep as SP
from huta import store as S
from huta.cfg import ConfigError

GIB = 1 << 30


class FakeLoop:
    """The loop device and filesystem of a volume, as D._run sees them (findmnt, blockdev,
    losetup -c, dumpe2fs, resize2fs), kept in a file so a crashed child's work survives."""

    def __init__(self, host, img: Path):
        self.host, self.img = host, img
        self.path = host.root / "loop.json"
        n = img.stat().st_size
        self._save({"dev": n, "fs": n})

    def _load(self):
        return json.loads(self.path.read_text())

    def _save(self, v):
        tmp = self.path.with_name(f".loop.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(v))
        os.replace(tmp, self.path)

    def state(self) -> dict:
        return self._load()

    def run(self, cmd, timeout=300, check=True, env=None, input_=None):
        v = self._load()

        def ok(out=""):
            return subprocess.CompletedProcess(cmd, 0, out, "")
        if cmd[0] == "findmnt":
            return ok("/dev/loop7\n")
        if cmd[0] == "blockdev":
            return ok(f"{v['dev']}\n")
        if cmd[0] == "losetup":
            v["dev"] = self.img.stat().st_size
            self._save(v)
            self.host._op("losetup -c")
            return ok()
        if cmd[0] == "dumpe2fs":
            return ok(f"Block count: {v['fs'] // 4096}\nBlock size: 4096\n")
        if cmd[0] == "resize2fs":
            v["fs"] = v["dev"]
            self._save(v)
            self.host._op("resize2fs")
            return ok()
        raise AssertionError(f"unexpected command {cmd}")


class GrowFixture(Fixture):
    """notes/prod (registry data.size 2g) live on the fake host, with a sparse 2 GiB image, a
    fake loop device, a disk with `free` bytes free and every grow step recorded as an op."""

    def __init__(self, stack: ExitStack, inline_children: bool = False):
        super().__init__(stack, inline_children)
        self.img, _where = D.data_paths(self.h.platform, self.t)
        with open(self.img, "wb") as fh:
            fh.truncate(2 * GIB)
        self.loop = FakeLoop(self.h, self.img)
        self.free = 300 * GIB
        host = self.h
        real_grow, real_write = D._grow_image, D.write_grow

        def grow_image(img, n):
            real_grow(img, n)
            host._op(f"truncate {n >> 30}g")

        def write_grow(platform, t, n, pid):
            real_write(platform, t, n, pid)
            host._op("grow file written")
        self.units: list[str] = []          # recovery units started (datagrow._start_unit)
        for obj, name, new in (
                (DG, "_start_unit", lambda platform, t, pid: self.units.append(pid)),
                (D, "_run", self.loop.run), (D, "_grow_image", grow_image),
                (D, "write_grow", write_grow), (D, "_free", lambda path: self.free),
                (D, "usage", lambda platform, t: (GIB, int(1.9 * GIB)))):
            stack.enter_context(mock.patch.object(obj, name, new))

    def grow(self, size="12g", box="dev"):
        return self.ask("grow", box=box, size=size)

    def approve(self, pid: str, via: str = "on the host") -> int:
        return cli._approve_plan(self.h.platform, self.registry, self.st, pid, via)

    def run_units(self) -> None:
        """What the started recovery units do, one after another (huta data run-op <id>)."""
        st = self.h.store()
        try:
            while self.units:
                DG.run_unit(self.h.platform, self.registry, st, self.units.pop(0),
                            lambda _m: None)
        finally:
            st.db.close()


_real_start = DG._start_unit
_real_ensure = D.ensure          # the fake host replaces it while patched


class Base(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.f = GrowFixture(self.stack)


# ------------------------------------------------------------------ R1

class Reserve(unittest.TestCase):
    def platform(self, extra: str):
        etc = etc_copy()
        self.addCleanup(lambda: __import__("shutil").rmtree(etc, ignore_errors=True))
        p = etc / "huta.toml"
        p.write_text(p.read_text() + extra)
        return load(etc)[0]

    def test_default_and_parsing(self):
        self.assertEqual(self.platform("").disk_reserve, 10 * GIB)
        self.assertEqual(self.platform('\n[disk]\nreserve = "4g"\n').disk_reserve, 4 * GIB)
        for bad in ('"512m"', '"501g"', '"lots"', "4"):
            with self.assertRaises(ConfigError, msg=bad):
                self.platform(f"\n[disk]\nreserve = {bad}\n")
        with self.assertRaisesRegex(ConfigError, "accepts reserve"):
            self.platform('\n[disk]\nkeep = "4g"\n')


class RoomRule(unittest.TestCase):
    def setUp(self):
        from tests.fakehost import FakeHost
        self.h = FakeHost()
        self.addCleanup(self.h.close)
        self.base = self.h.platform.state_dir / "data"
        for name, size in (("a", 4), ("b", 3)):
            d = self.base / name
            d.mkdir(parents=True)
            with open(d / "prod.img", "wb") as fh:
                fh.truncate(size * GIB)

    def test_counts_the_same_filesystem_once(self):
        with mock.patch.object(D, "_free", lambda p: 100 * GIB):
            r = D.room(self.h.platform, self.base)
            self.assertEqual((r.free, r.reserve), (100 * GIB, 10 * GIB))
            self.assertGreater(r.outstanding, 7 * GIB - (1 << 20))
            os.link(self.base / "a" / "prod.img", self.base / "a" / "copy.img")
            self.assertEqual(D.room(self.h.platform, self.base).outstanding, r.outstanding)
            ex = D.room(self.h.platform, self.base, exclude=self.base / "a" / "copy.img")
            self.assertLess(ex.outstanding, 3 * GIB + 1)          # its hard link is it, too

    def test_images_on_another_filesystem_are_not_counted(self):
        real = os.lstat
        other = self.base / "b" / "prod.img"

        def lstat(p, *a, **k):
            s = real(p, *a, **k)
            if Path(p) == other:
                return types.SimpleNamespace(st_mode=s.st_mode, st_dev=s.st_dev + 1,
                                             st_ino=s.st_ino, st_size=s.st_size,
                                             st_blocks=s.st_blocks)
            return s
        with mock.patch.object(D, "_free", lambda p: 100 * GIB), \
                mock.patch.object(D.os, "lstat", lstat):
            r = D.room(self.h.platform, self.base)
        self.assertLess(r.outstanding, 4 * GIB + 1)
        self.assertGreater(r.outstanding, 4 * GIB - (1 << 20))

    def test_check_room_and_max_size_use_the_reserve(self):
        t = self.h.registry["notes"].targets["prod"]
        img, _w = D.data_paths(self.h.platform, t)
        img.parent.mkdir(parents=True, exist_ok=True)
        with open(img, "wb") as fh:
            fh.truncate(2 * GIB)
        plat = dataclasses.replace(self.h.platform, disk_reserve=4 * GIB)
        with mock.patch.object(D, "_free", lambda p: 20 * GIB):
            # 20 free - 7 the others may allocate - 4 reserve (+ what it uses now: ~0)
            self.assertLess(abs(D.max_size(plat, t) - 9 * GIB), 1 << 20)
            D._check_room(plat, 9 * GIB - (1 << 20), img)
            with self.assertRaisesRegex(D.DataError, r"not enough disk for a 12g volume: 20 GiB "
                                        r"free, 23 GiB needed \(every volume full, plus the 4 GiB "
                                        r"reserve\)"):
                D._check_room(plat, 12 * GIB, img)

    def test_disks_backup_dir_on_the_same_filesystem(self):
        plat = dataclasses.replace(self.h.platform, backup={"dir": self.h.root / "bk" / "x",
                                                           "ship": []})
        with mock.patch.object(D, "_free", lambda p: 100 * GIB):
            self.assertEqual([r.path for r in D.disks(plat)], [plat.state_dir])   # same fs

    def test_snapprep_uses_room(self):
        t = dataclasses.replace(self.h.registry["notes"].targets["prod"],
                                snapshot={"scratch": 2 * GIB, "max": GIB})
        with mock.patch.object(D, "room", lambda platform, p, exclude=None:
                               D.Room(Path(p), 15 * GIB, 10 * GIB, 3 * GIB)):
            with self.assertRaisesRegex(SP.Refused, "15 GiB free, 16 GiB needed"):
                SP.room_check(self.h.platform, t)
        with mock.patch.object(D, "room", lambda platform, p, exclude=None:
                               D.Room(Path(p), 16 * GIB, 10 * GIB, 3 * GIB)):
            SP.room_check(self.h.platform, t)


class HostDisk(unittest.TestCase):
    def setUp(self):
        from tests.fakehost import FakeHost
        self.h = FakeHost()
        self.addCleanup(self.h.close)
        self.st = self.h.store()
        self.addCleanup(self.st.db.close)
        self.sent = []
        self.rooms = []
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(mock.patch.object(N, "send", lambda platform, st, text, timeout=15:
                                              self.sent.append(text) or True))
        stack.enter_context(mock.patch.object(D, "disks", lambda platform: list(self.rooms)))

    def tick(self, free, outstanding=0, path="/srv/state"):
        self.rooms = [D.Room(Path(path), free, 10 * GIB, outstanding)]
        return DU.warn_tick(self.h.platform, {}, self.st)

    def test_both_messages_once_each_then_rearm(self):
        self.assertEqual(self.tick(50 * GIB, 22 * GIB), 0)
        self.assertEqual(self.tick(28 * GIB, 22 * GIB), 1)
        self.assertEqual(self.sent[-1], "⚠️ host disk /srv/state: 28 GiB free; huta's data "
                         "volumes may still grow into 22 GiB and the reserve is 10 GiB. If they "
                         "fill, every volume and the host run out of space together. Free space "
                         "on this disk or move something off it.")
        self.assertEqual(self.tick(27 * GIB, 22 * GIB), 0)            # once
        self.assertEqual(self.tick(int(7.9 * GIB), 22 * GIB), 1)
        self.assertEqual(self.sent[-1], "🟥 host disk /srv/state: 7.9 GiB free, under the "
                         "10 GiB reserve huta keeps for releases, logs and backups. Free space "
                         "on this disk (docker image/builder prune, old logs); huta grows no "
                         "volume until then.")
        self.assertEqual(self.tick(int(7.5 * GIB), 22 * GIB), 0)
        self.assertEqual(self.tick(int(10.5 * GIB), 0), 0)          # cleared, without slack
        self.assertEqual(self.tick(int(9 * GIB), 0), 0)              # so not again
        self.assertEqual(self.tick(12 * GIB, 0), 0)                  # cleared with slack
        self.assertEqual(self.tick(9 * GIB, 0), 1)                   # re-armed
        self.assertEqual(len(self.sent), 3)
        ev = self.st.db.execute("SELECT msg FROM events WHERE kind='host-disk'").fetchall()
        self.assertEqual(len(ev), 3)

    def test_status_line(self):
        self.assertIsNone(D.disk_line(D.Room(Path("/x"), 50 * GIB, 10 * GIB, 5 * GIB)))
        self.assertEqual(D.disk_line(D.Room(Path("/x"), 28 * GIB, 10 * GIB, 22 * GIB)),
                         "disk /x: 28 GiB free; the data volumes may still grow into 22 GiB, "
                         "plus the 10 GiB reserve: overcommitted")
        self.assertIn("under the 10 GiB reserve",
                      D.disk_line(D.Room(Path("/x"), 3 * GIB, 10 * GIB, 0)))


# ------------------------------------------------------------------ R2

class Request(Base):
    def test_plan_and_card(self):
        f = self.f
        ans = f.grow("12g")
        pid = ans["plan"]
        self.assertIn("PLANNED: plan", ans["text"])
        row = f.row(pid)
        self.assertEqual((row["kind"], row["state"]), ("data-grow", S.PLANNED))
        plan = json.loads(row["plan"])
        self.assertEqual((plan["from"], plan["to"], plan["box"], plan["transport"]),
                         (2 * GIB, 12 * GIB, "dev", "pull"))
        card = N.render_plan(f.st, pid)
        self.assertIn("💾 DATA GROW <b>notes → prod</b>", card)
        self.assertIn("2 GiB → 12 GiB (cannot be shrunk later)", card)
        self.assertIn("used 1.0 of 1.9 GiB", card)
        self.assertIn("host disk: 300 GiB free, needs 22 GiB with the 10 GiB reserve", card)
        self.assertIn("asked by box dev (pull)", card)
        self.assertIn(f"sudo huta approve {pid}", card)
        self.assertEqual(f.img.stat().st_size, 2 * GIB)             # nothing changed yet
        self.assertIsNone(D.grown(f.h.platform, f.t))

    def test_refusals(self):
        f = self.f
        cases = [
            ("9999g", "bad size", None),
            ("2g", "not larger", None),
            ("1g", "not larger", None),
            ("65g", "above max", None),
        ]
        for size, outcome, _ in cases:
            with self.subTest(size=size), self.assertRaises(ConfigError) as cm:
                DG.request(f.h.platform, f.st, f.project, f.t, size, "host")
            self.assertEqual(cm.exception.outcome, outcome, size)
        f.set_data(grow_max=80 * GIB)
        f.free = 30 * GIB
        with self.assertRaisesRegex(ConfigError, r"can't hold a 70g volume: 30 GiB free, 80 GiB "
                                    r"needed \(every volume full, plus the 10 GiB reserve\)"):
            DG.request(f.h.platform, f.st, f.project, f.t, "70g", "host")
        f.free = 300 * GIB
        f.set_data(grow=False)
        with self.assertRaisesRegex(ConfigError, r"data\.grow"):
            DG.request(f.h.platform, f.st, f.project, f.t, "12g", "host")
        f.set_data(grow=True)
        with self.assertRaisesRegex(ConfigError, "no data volume"):
            DG.request(f.h.platform, f.st, f.project, dataclasses.replace(f.t, data=None),
                       "12g", "host")
        with mock.patch.object(D, "mounted", lambda where: False), \
                self.assertRaisesRegex(ConfigError, "not mounted"):
            DG.request(f.h.platform, f.st, f.project, f.t, "12g", "host")
        with self.assertRaisesRegex(ConfigError, "no project 'notes' for box other"):
            f.grow("12g", box="other")
        pid = f.grow("12g")["plan"]
        with self.assertRaisesRegex(ConfigError, f"a grow plan of notes/prod is open: {pid}"):
            f.grow("14g")

    def test_proto(self):
        ok = proto.parse(json.dumps(data_req("grow", size="12g")).encode())
        self.assertEqual(ok["size"], "12g")
        for bad in ({}, {"size": "12"}, {"size": "12t"}, {"size": "12g", "dir": "x/"},
                    {"size": 12}):
            with self.subTest(bad=bad), self.assertRaises(proto.RequestError):
                proto.parse(json.dumps(data_req("grow", **bad)).encode())

    def test_client(self):
        sent = []
        with mock.patch.object(client, "_send", lambda req, wait: sent.append(req) or
                               {"ok": True, "text": "x", "plan": "0123abcd"}), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
            self.assertEqual(client.main(["data", "grow", "notes", "prod", "12g"]), 0)
        self.assertEqual({k: v for k, v in sent[0].items() if k not in ("id", "v")},
                         {"op": "data", "project": "notes", "target": "prod", "action": "grow",
                          "size": "12g"})
        self.assertIn("the volume grows only when the owner approves it", err.getvalue())


class Approve(Base):
    def test_approve_grows_online(self):
        f = self.f
        pid = f.grow("12g")["plan"]
        self.assertEqual(f.approve(pid), 0)
        self.assertEqual(f.row(pid)["state"], "applied")
        self.assertEqual(f.img.stat().st_size, 12 * GIB)
        self.assertEqual(f.loop.state(), {"dev": 12 * GIB, "fs": 12 * GIB})
        g = D.grown(f.h.platform, f.t)
        self.assertEqual((g["bytes"], g["plan"]), (12 * GIB, pid))
        self.assertEqual(os.stat(D.grow_file(f.h.platform, f.t)).st_mode & 0o777, 0o600)
        self.assertEqual(D.size_bytes(f.h.platform, f.t), 12 * GIB)
        self.assertEqual(f.sent[-1], "💾 notes/prod data grown to 12 GiB")
        self.assertTrue(f.events("data-grow"))
        self.assertEqual(f.h.running(f.t), {"a": "1" * 40})           # the site kept running
        note = DG.size_note(f.h.platform, f.t)
        self.assertRegex(note, rf"^12g \(grown by plan {pid} on \d{{4}}-\d\d-\d\d; the registry "
                         r"says 2g\)$")
        self.assertIn(f"{pid}", DG.runs_lines(f.st, f.project, f.t)[1])
        # The operator raises the registry above it: the file no longer counts.
        f.set_data(size="16g", bytes=16 * GIB)
        self.assertEqual(D.size_bytes(f.h.platform, f.t), 16 * GIB)
        self.assertEqual(DG.size_note(f.h.platform, f.t), "16g")

    def test_room_checked_again(self):
        f = self.f
        pid = f.grow("12g")["plan"]
        f.free = 15 * GIB
        with self.assertRaisesRegex(ConfigError, "the growth failed: not enough disk"):
            f.approve(pid)
        self.assertEqual(f.row(pid)["state"], "failed")
        self.assertEqual(f.img.stat().st_size, 2 * GIB)
        self.assertIsNone(D.grown(f.h.platform, f.t))
        self.assertIn("data grow", f.sent[-1])

    def test_grow_turned_off_since_planning(self):
        f = self.f
        pid = f.grow("12g")["plan"]
        f.set_data(grow=False)
        with self.assertRaisesRegex(ConfigError, "turned off"):
            f.approve(pid)
        self.assertEqual(f.row(pid)["state"], "failed")
        self.assertEqual(f.img.stat().st_size, 2 * GIB)

    def test_reject_then_ask_again_and_the_rate(self):
        f = self.f
        for _ in range(DG.PER_DAY):
            pid = f.grow("12g")["plan"]
            f.st.plan_transition(pid, S.PLANNED, S.REJECTED, "rejected on the CLI")
        with self.assertRaisesRegex(ConfigError, "3 grow requests in the last 24 hours"):
            f.grow("12g")
        # A day later it may ask again.
        later = time.time() + 86400 + 60
        DG.request(f.h.platform, f.st, f.project, f.t, "12g", "host", now=later)

    def test_expiry(self):
        f = self.f
        pid = f.grow("12g")["plan"]
        row = f.row(pid)
        self.assertEqual(DG.sweep(f.h.platform, f.registry, f.st, now=row["created"] + 60), 0)
        self.assertEqual(f.row(pid)["state"], S.PLANNED)
        DG.sweep(f.h.platform, f.registry, f.st, now=row["created"] + DG.PLAN_TTL + 1)
        self.assertEqual(f.row(pid)["state"], S.SUPERSEDED)
        f.grow("12g")                                       # a new one may be asked for

    def test_sweep_finishes_an_interrupted_approval(self):
        f = self.f
        pid = f.grow("12g")["plan"]
        f.st.plan_transition(pid, S.PLANNED, S.APPROVED, "approved on the host")
        D.write_grow(f.h.platform, f.t, 12 * GIB, pid)
        f.free = 1 * GIB                     # committed: the room is not checked again
        self.assertEqual(DG.sweep(f.h.platform, f.registry, f.st), 1)
        # Never inline (resize2fs may take 30 minutes): a recovery unit was started.
        self.assertEqual(f.units, [pid])
        self.assertEqual(f.row(pid)["state"], S.APPROVED)
        self.assertEqual(f.loop.state(), {"dev": 2 * GIB, "fs": 2 * GIB})
        f.run_units()
        self.assertEqual(f.row(pid)["state"], "applied")
        self.assertEqual(f.loop.state(), {"dev": 12 * GIB, "fs": 12 * GIB})
        self.assertIn("(finished after an interruption)",
                      DG._why(f.st, pid, "applied"))

    def test_unit_command(self):
        f = self.f
        calls = []
        with mock.patch("subprocess.run", lambda argv, **k: calls.append(argv) or
                        subprocess.CompletedProcess(argv, 0, "", "")):
            self.assertIsNone(_real_start(f.h.platform, f.t, "0123abcd"))
        self.assertEqual(calls[0][:5], ["systemd-run", "--unit=huta-datagrow_notes_prod",
                                        "--collect", "--quiet", "--property=RuntimeMaxSec=3000"])
        self.assertEqual(calls[0][-3:], ["data", "run-op", "0123abcd"])
        self.assertGreaterEqual(DG.UNIT_SECONDS, DG.LOCK_WAIT + D.ADMISSION_WAIT + 30 * 60)

    def test_telegram_approval_unit_is_bounded(self):
        f = self.f
        pid = f.grow("12g")["plan"]
        self.assertEqual(cli.approve_unit_argv(pid, f.row(pid)),
                         ["systemd-run", f"--unit=huta-approve-{pid}", "--collect", "--quiet",
                          "--property=RuntimeMaxSec=45min", "/usr/local/sbin/huta", "approve",
                          pid, "--via", "telegram"])
        # A release's and a rollback's units are not killed on a timer (a data copy may take
        # hours, and a release killed while its old slot is stopped leaves the site down).
        argv = cli.rollback_unit_argv(f.r1, f.st.release(f.r1))
        self.assertNotIn("RuntimeMaxSec", " ".join(argv))
        self.assertNotIn("TimeoutStartSec", " ".join(argv))
        argv = cli.approve_unit_argv(f.r1, f.st.release(f.r1))
        self.assertNotIn("RuntimeMaxSec", " ".join(argv))

    def test_unit_lock_waits_share_one_deadline(self):
        f = self.f
        pid = f.grow("12g")["plan"]
        f.st.plan_transition(pid, S.PLANNED, S.APPROVED, "approved on the host")
        waits = []
        real = S.Store.acquire

        def acquire(st, project, target, wait=0):
            waits.append(wait)
            return real(st, project, target, wait=0)
        clock = iter([1000.0, 1000.0 + 7 * 60] + [2000.0] * 100)
        with mock.patch.object(S.Store, "acquire", acquire), \
                mock.patch.object(DG, "time", types.SimpleNamespace(
                    monotonic=lambda: next(clock), time=time.time)):
            DG.run_unit(f.h.platform, f.registry, f.st, pid, lambda _m: None)
        self.assertEqual(waits[:2], [DG.LOCK_WAIT, DG.LOCK_WAIT - 7 * 60])


# ------------------------------------------------------------------ review fixes

class Admission(Base):
    """Codex #1: one host-wide admission lock from the room check until the commitment is
    durable."""

    def test_approval_waits_for_the_admission_lock(self):
        f = self.f
        pid = f.grow("12g")["plan"]
        with mock.patch.object(D, "ADMISSION_WAIT", 0.3), D.admission(f.h.platform):
            with self.assertRaisesRegex(ConfigError, "admission lock"):
                f.approve(pid)
        self.assertEqual(f.row(pid)["state"], "failed")
        self.assertIsNone(D.grown(f.h.platform, f.t))
        self.assertEqual(f.img.stat().st_size, 2 * GIB)

    def test_ensure_truncates_under_it_and_resizes_outside(self):
        f = self.f
        order = []
        real_adm, real_grow, real_run = D.admission, D._grow_image, f.loop.run

        from contextlib import contextmanager

        @contextmanager
        def adm(platform, wait=None):
            with real_adm(platform, wait):
                order.append("lock")
                yield
                order.append("unlock")

        def run(cmd, **k):
            if cmd[0] in ("systemctl",):
                return subprocess.CompletedProcess(cmd, 0, "", "")
            if cmd[0] in ("losetup", "resize2fs"):
                order.append(cmd[0])
            return real_run(cmd, **k)
        unit_dir = f.h.root / "units"
        unit_dir.mkdir()
        f.set_data(size="6g", bytes=6 * GIB)
        with mock.patch.object(D, "admission", adm), \
                mock.patch.object(D, "_grow_image", lambda img, n: order.append("truncate")
                                  or real_grow(img, n)), \
                mock.patch.object(D, "_run", run), \
                mock.patch.object(D, "UNIT_DIR", unit_dir), \
                mock.patch.object(D, "unit_name", lambda where: "x.mount"), \
                mock.patch.object(D.os, "chown", lambda *a: None):
            _real_ensure(f.h.platform, f.project, f.t)
        self.assertEqual(order, ["lock", "truncate", "unlock", "losetup", "resize2fs"])


class Commitments(RoomRule):
    """Codex #2: a grow file counts as the volume's size before its image grows."""

    def test_room_counts_grow_files(self):
        with mock.patch.object(D, "_free", lambda p: 100 * GIB):
            before = D.room(self.h.platform, self.base).outstanding
            (self.base / "a" / "prod.grow.json").write_text(json.dumps({"bytes": 10 * GIB}))
            after = D.room(self.h.platform, self.base).outstanding
        self.assertLess(abs((after - before) - 6 * GIB), 1 << 20)


class GrowChecks(Base):
    """Codex #4 and #5."""

    def test_at_least_64_mib_more(self):
        f = self.f
        with self.assertRaisesRegex(ConfigError, "ask for at least 2112m"):
            DG.request(f.h.platform, f.st, f.project, f.t, "2049m", "host")
        DG.request(f.h.platform, f.st, f.project, f.t, "2112m", "host")

    def test_resize_at_block_granularity(self):
        f = self.f
        v = f.loop.state()
        v["fs"] = v["dev"] - (4 << 20)            # within the old 8 MiB slack
        f.loop._save(v)
        D.grow_steps(f.img, f.where, 2 * GIB)
        self.assertEqual(f.loop.state()["fs"], 2 * GIB)

    def test_filesystem_checked_before_applied(self):
        f = self.f
        pid = f.grow("12g")["plan"]
        real = f.loop.run

        def run(cmd, **k):
            if cmd[0] == "resize2fs":
                return subprocess.CompletedProcess(cmd, 0, "", "")     # did nothing
            return real(cmd, **k)
        with mock.patch.object(D, "_run", run), \
                self.assertRaisesRegex(ConfigError, "the filesystem is 2 GiB after resize2fs"):
            f.approve(pid)
        self.assertEqual(f.row(pid)["state"], "failed")
        self.assertIn("finishes the growth", DG._why(f.st, pid, "failed"))

    def test_grow_file_write_fails(self):
        f = self.f
        pid = f.grow("12g")["plan"]

        def boom(*a):
            raise OSError(28, "No space left on device")
        with mock.patch.object(D, "write_grow", boom), \
                self.assertRaisesRegex(ConfigError, "No space left"):
            f.approve(pid)
        self.assertEqual(f.row(pid)["state"], "failed")
        self.assertIn("nothing changed", DG._why(f.st, pid, "failed"))
        self.assertEqual(f.img.stat().st_size, 2 * GIB)

    def test_unexpected_dumpe2fs_output(self):
        f = self.f
        pid = f.grow("12g")["plan"]
        real = f.loop.run

        def run(cmd, **k):
            if cmd[0] == "dumpe2fs":
                return subprocess.CompletedProcess(cmd, 0, "garbage\n", "")
            return real(cmd, **k)
        with mock.patch.object(D, "_run", run), \
                self.assertRaisesRegex(ConfigError, "no block count"):
            f.approve(pid)
        self.assertEqual(f.row(pid)["state"], "failed")
        self.assertIn("the next huta data ensure notes prod (or release) finishes the growth",
                      DG._why(f.st, pid, "failed"))
        self.assertEqual(D.grown(f.h.platform, f.t)["bytes"], 12 * GIB)

    def test_unexpected_error_in_the_recovery_unit(self):
        f = self.f
        pid = f.grow("12g")["plan"]
        f.st.plan_transition(pid, S.PLANNED, S.APPROVED, "approved on the host")
        with mock.patch.object(D, "grow_steps", lambda *a: [][1]):
            DG.sweep(f.h.platform, f.registry, f.st)
            f.run_units()
        self.assertEqual(f.row(pid)["state"], "failed")
        self.assertIn("IndexError", DG._why(f.st, pid, "failed"))


class WarningHint(unittest.TestCase):
    """Codex #6: the warning's figure is what huta data grow may really ask for."""

    def text(self, max_size, fs=2 * GIB, **data):
        from tests.fakehost import FakeHost
        h = FakeHost()
        self.addCleanup(h.close)
        t = h.registry["notes"].targets["prod"]
        t = dataclasses.replace(t, data={**t.data, **data})
        s = {"size": fs, "used": int(1.8 * GIB), "avail": 0, "files": 1000, "ffree": 880}
        with mock.patch.object(D, "max_size", lambda platform, t: max_size):
            return DU.warn_text(h.platform, t, s)

    def test_limits(self):
        self.assertTrue(self.text(6 * GIB).endswith("the host disk can grow it to 6 GiB "
                                                    "(huta data grow)"))
        self.assertTrue(self.text(600 * GIB).endswith("can grow it to 64 GiB (huta data grow)"))
        self.assertIn("above data.grow_max (2 GiB): ask the operator",
                      self.text(6 * GIB, grow_max=2 * GIB))
        self.assertIn("huta data grow is off for it: ask the operator",
                      self.text(6 * GIB, grow=False))
        self.assertTrue(self.text(2 * GIB + (10 << 20)).endswith("no room to grow it"))

    def test_same_basis_as_the_request(self):
        # ext4 reports less than the image holds: a 2 GiB volume already at grow_max = 2g
        # must not be advertised as growable to 2 GiB (huta data grow would refuse it).
        text = self.text(6 * GIB, fs=int(1.9 * GIB), grow_max=2 * GIB)
        self.assertNotIn("(huta data grow)", text)
        self.assertIn("above data.grow_max (2 GiB): ask the operator", text)


# ------------------------------------------------------------------ R3

class ReleasePlan(Base):
    def test_line_and_refusal(self):
        f = self.f
        app = app_toml("notes")
        self.assertIsNone(cli.data_grow_line(f.h.platform, f.t, app))
        f.set_data(size="6g", bytes=6 * GIB)
        self.assertEqual(cli.data_grow_line(f.h.platform, f.t, app),
                         "💾 data volume grows 2 GiB → 6 GiB (cannot be shrunk later)")
        f.free = 10 * GIB
        with self.assertRaisesRegex(ConfigError, "not enough disk for a 6g volume: 10 GiB free"):
            cli.data_grow_line(f.h.platform, f.t, app)
        f.set_data(size="2g", bytes=2 * GIB)
        D.write_grow(f.h.platform, f.t, 4 * GIB, "0123abcd")    # an approved size, not grown
        f.free = 300 * GIB
        self.assertEqual(cli.data_grow_line(f.h.platform, f.t, app),
                         "💾 data volume grows 2 GiB → 4 GiB (cannot be shrunk later)")


if __name__ == "__main__":
    unittest.main()
