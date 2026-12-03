"""Approval and pull delivery of data snapshots (docs/PLAN-snapshot.md, milestone S3): the
request, the plan a ready snapshot gets, approve / reject / expiry and their re-checks, the
outbox, retention, what a box sees, the cli branches that never take the target lock, and
crashing after every delivery and deletion step.

The host is tests/test_snapprep.Prep (notes/prod with a live release declaring snapshot "db",
a backup copy, a secret and a canary) plus a pull transport with a temporary outbox and a
faked systemd-run.
"""

import argparse
import dataclasses
import hashlib
import json
import os
import socket
import subprocess
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.test_snapprep import SECRET, Prep

from huta import cfg, cli, notify as N, recipe, snapdeliver as SD, snapprep as SP
from huta import snapshot as SN, store as S

GID = 4242
OWNER, CHAT = 1001, -100500


class Deliver(Prep):
    def __init__(self, sanitizer=None):
        super().__init__(sanitizer)
        outbox = self.root / "outbox"
        outbox.mkdir()
        self.platform = dataclasses.replace(self.platform, pull={
            **self.platform.pull, "outbox": str(outbox), "container": "dev", "owner_gid": GID,
            "owner_uid": GID + 1, "inbox": self.root / "inbox", "work": self.root / "work"})
        self.registry = {"notes": self.project}
        self.start_rc = 0
        self.units: list[list[str]] = []
        self.chowns: list[tuple] = []
        self.patches3 = [mock.patch.object(os, "fchown",
                                           lambda fd, uid, gid: self.chowns.append((uid, gid)))]
        for p in self.patches3:
            p.start()

    def close(self):
        for p in self.patches3:
            p.stop()
        super().close()

    def sh(self, cmd, timeout=600):
        if cmd[0] == "systemd-run":
            self.calls.append(list(cmd))
            self.units.append(list(cmd))
            return subprocess.CompletedProcess(cmd, self.start_rc, "",
                                               "Failed to start" if self.start_rc else "")
        return super().sh(cmd, timeout)

    # helpers ---------------------------------------------------------------

    def ready(self, reason=""):
        sid = SP.create(self.platform, self.st, self.project, self.t, "db", "dev", "pull",
                        reason)
        self.assertion(SP.prepare(self.platform, self.st, self.project, self.t, sid), S.SNAP_READY)
        return sid

    @staticmethod
    def assertion(a, b):
        assert a == b, (a, b)

    def request(self, name="db", reason="", transport="pull", box="dev", t=None, st=None):
        return SD.request(self.platform, st or self.st, self.project, t or self.t, name, box,
                          transport, reason)

    def approve(self, sid, registry=None, platform=None, st=None):
        return SD.approve(platform or self.platform, self.registry if registry is None
                          else registry, st or self.st, sid, "on the host")

    def published(self, sid):
        return Path(self.platform.pull["outbox"]) / "snapshots" / sid / "notes-prod-db.tar.gz"

    def outbox_entries(self, sid):
        d = Path(self.platform.pull["outbox"]) / "snapshots" / sid
        return sorted(os.listdir(d)) if d.exists() else None

    def work(self, sid):
        return SN.work_dir(self.platform, "notes", "prod", sid)

    def sweep(self, now=None, st=None):
        SN.sweep(self.platform, st or self.st, now=now, registry=self.registry)

    def row(self, sid):
        return self.st.snapshot(sid)

    def plan_state(self, sid):
        p = self.st.plan_row(sid)
        return p["state"] if p else None

    def with_target(self, **snapshot):
        """A registry whose notes/prod snapshot settings differ."""
        t = dataclasses.replace(self.t, snapshot=snapshot)
        return {"notes": dataclasses.replace(self.project,
                                             targets={**self.project.targets, "prod": t})}


class Base(unittest.TestCase):
    def setUp(self):
        self.h = Deliver()
        self.st = self.h.st

    def tearDown(self):
        self.h.close()


class ReadyPlan(Base):
    def test_ready_makes_the_plan_bound_to_hash_and_sources(self):
        sid = self.h.ready(reason="debugging <b>slow</b> search")
        row, p = self.h.row(sid), self.st.plan_row(sid)
        self.assertEqual((p["kind"], p["state"], p["project"], p["target"]),
                         ("snapshot", S.PLANNED, "notes", "prod"))
        plan = json.loads(p["plan"])
        b = plan["bind"]
        self.assertEqual((b["sha256"], b["size"], b["files"], b["needles"]),
                         (row["sha256"], row["size"], row["files"], row["needles"]))
        self.assertEqual((b["box"], b["transport"], b["target"], b["release"], b["def_hash"],
                          b["keep"]), ("dev", "pull", "prod", self.h.rid, row["def_hash"], 86400))
        self.assertEqual(b["copy_time"], json.loads(row["source"])["copy_time"])
        self.assertEqual(plan["lines"][-1], "box says: debugging <b>slow</b> search")
        self.assertIn("sanitized by the repo's command; huta did not inspect the content",
                      plan["lines"])
        self.assertIn(f"sha256 {row['sha256']}", plan["lines"])
        text = N.render(self.st, sid)
        self.assertIn("📦 DATA SNAPSHOT", text)
        self.assertIn("for box dev (pull)", text)
        self.assertIn("box says: debugging &lt;b&gt;slow&lt;/b&gt; search", text)
        self.assertIn(f"sudo huta approve {sid}", text)

    def test_host_made_rows_get_no_plan(self):
        sid = SP.create(self.h.platform, self.st, self.h.project, self.h.t, "db", "host", "host")
        self.assertEqual(SP.prepare(self.h.platform, self.st, self.h.project, self.h.t, sid),
                         S.SNAP_READY)
        self.assertIsNone(self.st.plan_row(sid))

    def test_an_old_copy_is_a_warning(self):
        cur = self.h.platform.backup["dir"] / "notes" / "prod" / "current"
        os.utime(cur, (time.time() - 3 * 86400, time.time() - 3 * 86400))
        sid = self.h.ready()
        lines = json.loads(self.st.plan_row(sid)["plan"])["lines"]
        self.assertTrue(any(x.startswith("⚠️ the backup copy is 3.0 d old") for x in lines))
        self.assertTrue(N.render(self.st, sid).split("\n")[1].startswith("⚠️"), "warnings first")


class Approve(Base):
    def test_approve_delivers_into_the_outbox(self):
        sid = self.h.ready()
        row = self.h.row(sid)
        art = SP.artifact(self.h.platform, row).read_bytes()
        self.h.chowns.clear()
        self.assertEqual(self.h.approve(sid), S.SNAP_DELIVERED)
        row = self.h.row(sid)
        f = self.h.published(sid)
        self.assertEqual(hashlib.sha256(f.read_bytes()).hexdigest(), row["sha256"])
        self.assertEqual(f.read_bytes(), art)
        self.assertEqual(f.stat().st_mode & 0o777, 0o640)
        self.assertEqual(f.parent.stat().st_mode & 0o777, 0o750)
        self.assertEqual(f.parent.parent.stat().st_mode & 0o777, 0o750)
        self.assertEqual(self.h.chowns, [(0, GID)] * 3, "snapshots/, <id>/, the file")
        self.assertEqual(self.h.outbox_entries(sid), ["notes-prod-db.tar.gz"], "no temp file")
        self.assertFalse(self.h.work(sid).exists(), "one copy while it is kept: the box's")
        self.assertEqual(self.h.plan_state(sid), "applied")
        self.assertAlmostEqual(row["delete_after"], row["delivered"] + 86400, delta=1)
        text = N.render(self.st, sid)
        self.assertIn("✅ delivered to dev, deleted after", text)
        self.assertIn("👤 approved on the host", text)
        view = SD.box_view(self.h.platform, row)
        self.assertEqual(view["path"], f"snapshots/{sid}/notes-prod-db.tar.gz")
        self.assertEqual(view["file"], "notes-prod-db.tar.gz")

    def test_sweep_after_keep_removes_the_outbox_copy(self):
        sid = self.h.ready()
        self.h.approve(sid)
        self.h.sweep()
        self.assertEqual(self.h.row(sid)["state"], S.SNAP_DELIVERED)
        self.assertTrue(self.h.published(sid).exists())
        self.h.sweep(now=self.h.row(sid)["delete_after"] + 1)
        self.assertEqual(self.h.row(sid)["state"], S.SNAP_DELETED)
        self.assertIsNone(self.h.outbox_entries(sid))
        self.assertIn("🗑 deleted from the host", N.render(self.st, sid))

    def test_reject_deletes(self):
        sid = self.h.ready()
        SD.reject(self.h.platform, self.st, sid, "on the host")
        self.assertEqual(self.h.row(sid)["state"], S.SNAP_DELETED)
        self.assertEqual(self.h.plan_state(sid), S.REJECTED)
        self.assertFalse(self.h.work(sid).exists())
        self.assertIsNone(self.h.outbox_entries(sid))
        with self.assertRaisesRegex(RuntimeError, "not waiting for approval"):
            self.h.approve(sid)
        text = N.render(self.st, sid)
        self.assertIn("✖️ rejected", text)
        self.assertIn("🗑 deleted from the host", text)

    def test_expiry_by_sweep(self):
        sid = self.h.ready()
        self.h.sweep(now=time.time() + SN.PLAN_TTL + 1)
        self.assertEqual(self.h.row(sid)["state"], S.SNAP_DELETED)
        self.assertEqual(self.h.plan_state(sid), S.SUPERSEDED)
        self.assertIn("snapshot-expired", [e["kind"] for e in self.st.events(sid)])
        self.assertFalse(self.h.work(sid).exists())

    def test_approve_after_the_30_minutes_expires(self):
        sid = self.h.ready()
        self.st.db.execute("UPDATE plans SET created=created-? WHERE id=?",
                           (SN.PLAN_TTL + 1, sid))
        self.assertEqual(self.h.approve(sid), S.SNAP_DELETED)
        self.assertEqual(self.h.plan_state(sid), S.SUPERSEDED)
        self.assertIsNone(self.h.outbox_entries(sid))
        SD.expire(self.h.platform, self.st, sid)           # decided already: nothing

    def test_a_failed_recheck_supersedes(self):
        def keep_changed(h):
            return {"registry": h.with_target(**{**h.t.snapshot, "keep": 3600})}

        def snapshot_removed(h):
            return {"registry": h.with_target()}

        def target_gone(h):
            return {"registry": {}}

        def box_removed(h):
            return {"registry": {"notes": dataclasses.replace(h.project, boxes=())}}

        def no_owner_gid(h):
            pull = {k: v for k, v in h.platform.pull.items() if k != "owner_gid"}
            return {"platform": dataclasses.replace(h.platform, pull=pull)}

        def new_secret(h):
            (h.etc / "secrets" / "notes" / "NEW_TOKEN").write_text("another-value-1234567\n")
            return {}

        def tampered(h):
            art = SP.artifact(h.platform, h.row(sid))
            data = bytearray(art.read_bytes())
            data[20] ^= 0xFF
            art.write_bytes(bytes(data))
            return {}

        for case in (keep_changed, snapshot_removed, target_gone, box_removed, no_owner_gid,
                     new_secret, tampered):
            with self.subTest(case=case.__name__):
                h = Deliver()
                try:
                    sid = h.ready()
                    kw = case(h)
                    self.assertEqual(h.approve(sid, **kw), S.SNAP_DELETED)
                    row = h.row(sid)
                    self.assertEqual(row["refusal"], "superseded")
                    self.assertEqual(h.plan_state(sid), S.SUPERSEDED)
                    self.assertIn("snapshot-rejected", [e["kind"] for e in h.st.events(sid)])
                    self.assertIsNone(h.outbox_entries(sid))
                    self.assertFalse(h.work(sid).exists())
                    self.assertIn("⌛ expired or superseded — not sent: ", N.render(h.st, sid))
                finally:
                    h.close()

    def test_no_room_in_the_outbox_fails_and_removes(self):
        sid = self.h.ready()
        v = os.statvfs(self.h.platform.pull["outbox"])
        small = os.statvfs_result((v.f_bsize, v.f_frsize, v.f_blocks, 0, 0, v.f_files,
                                   v.f_ffree, v.f_favail, v.f_flag, v.f_namemax))
        with mock.patch.object(SD.os, "fstatvfs", lambda _fd: small):
            self.assertEqual(self.h.approve(sid), S.SNAP_DELETED)
        self.assertEqual(self.h.row(sid)["refusal"], "no-outbox-room")
        self.assertEqual(self.h.plan_state(sid), "failed")
        self.assertIsNone(self.h.outbox_entries(sid))

    def test_a_symlinked_outbox_directory_is_never_followed(self):
        sid = self.h.ready()
        elsewhere = self.h.root / "elsewhere"
        elsewhere.mkdir()
        (Path(self.h.platform.pull["outbox"]) / "snapshots").symlink_to(elsewhere)
        self.assertEqual(self.h.approve(sid), S.SNAP_NEEDS_HUMAN,
                         "not delivered; the cleanup refuses the link too")
        self.assertEqual(os.listdir(elsewhere), [])
        self.assertEqual(self.h.row(sid)["refusal"], "delivery-failed")

    def test_never_the_target_lock_nor_reconcile(self):
        sid = self.h.ready()
        other = Deliver()
        busy = [self.st.acquire("notes", "prod")]       # a release holds the target lock
        real = S.Store.acquire

        def acquire(st, project, target, wait=0):
            if not target.startswith("_"):
                raise AssertionError(f"took the lock {project}/{target}")
            return real(st, project, target, wait)
        try:
            sid2 = other.ready()
            busy.append(other.st.acquire("notes", "prod"))
            with mock.patch.object(S.Store, "acquire", acquire), \
                    mock.patch.object(recipe, "reconcile",
                                      side_effect=AssertionError("ran reconcile")), \
                    mock.patch.object(cli, "say", lambda _m: None):
                self.assertEqual(cli._approve_plan(self.h.platform, self.h.registry, self.st,
                                                   sid, "on the host"), 0)
                with mock.patch.object(cli, "ctx", lambda name=None: (
                        other.platform, other.registry, other.st)):
                    self.assertEqual(cli.cmd_reject(argparse.Namespace(release=sid2)), 0)
            self.assertEqual(self.h.row(sid)["state"], S.SNAP_DELIVERED)
            self.assertEqual(other.row(sid2)["state"], S.SNAP_DELETED)
            self.assertEqual(other.plan_state(sid2), S.REJECTED)
        finally:
            for fd in busy:
                os.close(fd)
            other.close()

    def test_approve_minutes(self):
        sid = self.h.ready()
        self.assertEqual(cli.approve_minutes(self.st.plan_row(sid)), 30)


class Reconcile(unittest.TestCase):
    def test_reconcile_leaves_snapshot_plans_alone(self):
        from tests._util import app_toml
        from tests.fakehost import FakeHost
        host = FakeHost()
        try:
            project = host.registry["hello"]
            t = project.targets["prod"]
            rid = host.plan(project, t, app_toml("hello"), "1" * 40)
            self.assertEqual(host.release(project, t, rid), S.LIVE)
            st = host.store()
            sid = st.new_snapshot(project="hello", target="prod", name="db", box="dev",
                                  transport="pull", release_id=rid, definition={}, reason="",
                                  per_day=4)
            st.snapshot_ready(sid, {"size": 1, "sha256": "ab" * 32, "files": 1}, {"lines": []})
            st.snapshot_transition(sid, S.SNAP_READY, S.SNAP_APPROVED,
                                   plan=(S.PLANNED, S.APPROVED))
            fd = st.acquire("hello", SN.lock_name("prod"))   # its delivery is running
            try:
                host.reconcile(project, t)
            finally:
                os.close(fd)
            self.assertEqual(st.plan_row(sid)["state"], S.APPROVED)
            self.assertEqual(st.snapshot(sid)["state"], S.SNAP_APPROVED)
            st.db.close()
        finally:
            host.close()


class Request(Base):
    def test_request_starts_the_prepare_unit(self):
        r = self.h.request(reason="search is slow")
        self.assertEqual((r["state"], r["repeat"]), (S.SNAP_PREPARING, False))
        sid = r["id"]
        self.assertEqual(self.h.row(sid)["reason"], "search is slow")
        [argv] = self.h.units
        self.assertEqual(argv[:4], ["systemd-run", f"--unit=huta-snapshot-{sid}", "--collect",
                                    "--quiet"])
        self.assertIn(f"--property=RuntimeMaxSec={60 + 300 + 20 * 60}", argv)
        self.assertIn(f"--property=ExecStopPost=-/usr/bin/docker rm -f huta-snap-{sid} "
                      f"huta-snap-{sid}-check huta-snap-{sid}-pg", argv)
        self.assertEqual(argv[-4:], ["snapshot", "prepare", "--id", sid])
        self.assertEqual(argv[-5], "/usr/local/sbin/huta")

    def test_refusals_before_any_row(self):
        h = self.h
        cur = h.platform.backup["dir"] / "notes" / "prod" / "current"
        cases = [
            (lambda: h.request(transport="push"), "S4"),
            (lambda: h.request(box="other"), "no project 'notes' for box other"),
            (lambda: SD.request(dataclasses.replace(h.platform, pull={
                k: v for k, v in h.platform.pull.items() if k != "owner_gid"}), h.st, h.project,
                h.t, "db", "dev", "pull", ""), "owner_gid"),
            (lambda: h.request(t=dataclasses.replace(h.t, snapshot={})), "allows no snapshots"),
            (lambda: h.request(name="other"), "declares no snapshot 'other'"),
            (lambda: h.request(reason="two\nlines"), "one line"),
            (lambda: h.request(reason="bell\x07"), "one line"),
            (lambda: h.request(reason="rtl ‮ override"), "one line"),
            (lambda: h.request(reason="zero​width"), "one line"),
            (lambda: h.request(reason="x" * 201), "at most 200"),
            (lambda: h.request(t=dataclasses.replace(h.t, snapshot={**h.t.snapshot,
                                                                    "max_age": 60})),
             "d old"),
        ]
        os.utime(cur, (time.time() - 3600, time.time() - 3600))
        for call, pattern in cases:
            with self.subTest(pattern=pattern), self.assertRaisesRegex(RuntimeError, pattern):
                call()
        import shutil
        shutil.rmtree(cur)
        with self.assertRaisesRegex(RuntimeError, "no backup copy"):
            h.request()
        self.assertEqual(self.st.snapshots(), [], "no row, nothing counted toward per_day")
        self.assertEqual(h.units, [])

    def test_the_reason_is_redacted(self):
        with mock.patch.object(cfg, "_SECRETS", [SECRET]):
            sid = self.h.request(reason=f"token {SECRET} leaks")["id"]
        self.assertNotIn(SECRET, self.h.row(sid)["reason"])

    def test_per_day(self):
        h = self.h
        t = dataclasses.replace(h.t, snapshot={**h.t.snapshot, "per_day": 1})
        sid = h.request(t=t)["id"]
        h.st.snapshot_transition(sid, S.SNAP_PREPARING, S.SNAP_FAILED, "x")
        with self.assertRaisesRegex(RuntimeError, "at most 1"):
            h.request(t=t)

    def test_a_repeat_answers_the_open_id(self):
        first = self.h.request()
        again = self.h.request()
        self.assertEqual(again, {"id": first["id"], "state": S.SNAP_PREPARING, "repeat": True})
        self.assertEqual(len(self.h.units), 1)

    def test_losing_the_insert_race_answers_the_winner(self):
        real = SP.create
        won = {}

        def create(*a, **k):
            won["id"] = real(*a, **k)            # the other request's insert
            raise RuntimeError("notes/prod already has an open snapshot")
        with mock.patch.object(SP, "create", create):
            r = self.h.request()
        self.assertEqual(r, {"id": won["id"], "state": S.SNAP_PREPARING, "repeat": True})
        self.assertEqual(len(self.st.snapshots(states=S.SNAP_OPEN)), 1)

    def test_two_concurrent_requests_leave_one_open_row(self):
        barrier = threading.Barrier(2)
        out, errors = [], []

        def go():
            with mock.patch.object(S, "assert_root_dir", lambda _p: None):
                st = S.Store(self.h.platform.state_dir)
            try:
                barrier.wait()
                out.append(self.h.request(st=st))
            except Exception as e:  # noqa: BLE001
                errors.append(e)
            finally:
                st.db.close()
        threads = [threading.Thread(target=go) for _ in range(2)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(30)
        self.assertEqual(errors, [])
        self.assertEqual(len({r["id"] for r in out}), 1)
        self.assertEqual(sorted(r["repeat"] for r in out), [False, True])
        self.assertEqual(len(self.st.snapshots(states=S.SNAP_OPEN)), 1)

    def test_a_failed_start_fails_the_row(self):
        self.h.start_rc = 1
        r = self.h.request()
        self.assertEqual(r["state"], S.SNAP_FAILED)
        self.assertEqual(self.h.row(r["id"])["refusal"], "start-failed")
        self.assertFalse(self.h.work(r["id"]).exists())
        self.assertEqual(SD.box_view(self.h.platform, self.h.row(r["id"]))["refusal"],
                         "start-failed")


class BoxSide(Base):
    def test_only_the_box_own_rows(self):
        sid = self.h.ready(reason="private note")
        other = self.st.new_snapshot(project="notes", target="staging", name="db", box="laptop",
                                     transport="pull", release_id="r", definition={},
                                     reason="", per_day=4)
        rows = SD.box_rows(self.st, "notes", "prod", "dev", "pull")
        self.assertEqual([r["id"] for r in rows], [sid])
        self.assertEqual(SD.box_rows(self.st, "notes", "prod", "dev", "push"), [])
        view = SD.box_view(self.h.platform, rows[0])
        self.assertEqual(set(view), set(SD.BOX_FIELDS), "no file before delivery")
        self.assertNotIn("private note", json.dumps(view))
        for sid_, box in ((other, "dev"), ("00000000", "dev"), (sid, "laptop")):
            with self.subTest(sid=sid_, box=box):
                with self.assertRaises(RuntimeError) as e:
                    SD.box_remove(self.h.platform, self.st, sid_, box, "pull")
                self.assertEqual(str(e.exception), f"no snapshot {sid_} for box {box}")
        self.assertEqual(self.h.row(sid)["state"], S.SNAP_READY)

    def test_box_remove(self):
        sid = self.h.ready()
        self.h.approve(sid)
        self.assertEqual(SD.box_remove(self.h.platform, self.st, sid, "dev", "pull"),
                         S.SNAP_DELETED)
        self.assertIsNone(self.h.outbox_entries(sid))
        self.assertIn("removed by box dev", [e["msg"] for e in self.st.events(sid)])

    def test_box_remove_of_a_ready_one_rejects_its_plan(self):
        sid = self.h.ready()
        SD.box_remove(self.h.platform, self.st, sid, "dev", "pull")
        self.assertEqual(self.h.plan_state(sid), S.REJECTED)
        self.assertEqual(self.h.row(sid)["state"], S.SNAP_DELETED)

    def test_outbox_leftover_without_a_row_goes(self):
        d = Path(self.h.platform.pull["outbox"]) / "snapshots" / "deadbeef"
        d.mkdir(parents=True)
        (d / "x.tar.gz").write_text("x")
        self.h.sweep()
        self.assertFalse(d.exists())


class Telegram(Base):
    """The history message and ✅ Send / ❌ Reject buttons, and the press paths in cmd_press."""

    def setUp(self):
        super().setUp()
        self.sent, self.next_id = [], 700
        me = __import__("pwd").getpwuid(os.getuid()).pw_name
        self.h.platform = dataclasses.replace(self.h.platform, telegram={
            "owner_id": OWNER, "buttons": True, "history_chat": CHAT, "relay_user": me})
        self.stack = [mock.patch.object(N, "_token", lambda _p: "tok"),
                      mock.patch.object(N, "_call", self.fake_call),
                      mock.patch.object(cli, "say", lambda _m: None),
                      mock.patch.object(cli, "ctx", lambda name=None: (
                          self.h.platform, self.h.registry, self.st))]
        for m in self.stack:
            m.start()

    def tearDown(self):
        for m in self.stack:
            m.stop()
        super().tearDown()

    def fake_call(self, _token, method, payload, timeout=15):
        self.sent.append((method, json.loads(json.dumps(payload))))
        if method == "sendMessage":
            self.next_id += 1
            return {"ok": True, "result": {"message_id": self.next_id}}
        return {"ok": True, "result": True}

    def keyboard(self):
        for method, p in reversed(self.sent):
            rows = (p.get("reply_markup") or {}).get("inline_keyboard") or []
            if method == "editMessageReplyMarkup" and rows:
                return rows[0]
        return None

    def press(self, data):
        a, b = socket.socketpair()
        mid = self.st.db.execute("SELECT message_id FROM tg_messages WHERE release_id=?",
                                 (self.sid,)).fetchone()[0]
        a.sendall(json.dumps({"v": 1, "data": data, "from_id": OWNER, "chat_id": CHAT,
                              "message_id": mid}).encode())
        a.shutdown(socket.SHUT_WR)
        runs = []
        real = subprocess.run

        def run(argv, **k):
            if argv[0] != "systemd-run":
                return real(argv, **k)          # the fake host's own rm
            runs.append(argv)
        saved = os.dup(0)
        os.dup2(b.fileno(), 0)
        try:
            with mock.patch.object(cli.subprocess, "run", run):
                self.assertEqual(cli.cmd_press(argparse.Namespace()), 0)
        finally:
            os.dup2(saved, 0)
            os.close(saved)
            b.close()
        answer = json.loads(a.recv(4096))
        a.close()
        return answer, runs

    def test_ready_posts_the_message_and_send_button(self):
        self.sid = self.h.ready()
        first = next(p for m, p in self.sent if m == "sendMessage")
        self.assertIn("📦 DATA SNAPSHOT", first["text"])
        self.assertEqual([b["text"] for b in self.keyboard()], ["✅ Send", "❌ Reject"])

    def test_send_press_starts_the_approve_unit(self):
        self.sid = self.h.ready()
        answer, runs = self.press(self.keyboard()[0]["callback_data"])
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(answer["toast"], "Sending notes → prod…")
        [argv] = runs
        self.assertEqual(argv[-4:], ["approve", self.sid, "--via", "telegram"])
        self.assertNotIn("RuntimeMaxSec", " ".join(argv))   # only a data grow is bounded
        self.assertIn("Send pressed in Telegram",
                      [e["msg"] for e in self.st.events(self.sid) if e["kind"] == "button"])

    def test_reject_press(self):
        self.sid = self.h.ready()
        busy = self.st.acquire("notes", "prod")       # never the target lock
        try:
            answer, runs = self.press(self.keyboard()[1]["callback_data"])
        finally:
            os.close(busy)
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(runs, [])
        self.assertEqual(self.h.plan_state(self.sid), S.REJECTED)
        self.assertEqual(self.h.row(self.sid)["state"], S.SNAP_DELETED)
        last = [p for m, p in self.sent if m == "editMessageText"][-1]
        self.assertIn("🗑 deleted from the host", last["text"])

    def test_a_late_press_expires_it(self):
        self.sid = self.h.ready()
        self.st.db.execute("UPDATE approvals SET expires=0 WHERE release_id=?", (self.sid,))
        answer, runs = self.press(self.keyboard()[0]["callback_data"])
        self.assertFalse(answer["ok"])
        self.assertEqual(runs, [])
        self.assertEqual(self.h.plan_state(self.sid), S.SUPERSEDED)
        self.assertEqual(self.h.row(self.sid)["state"], S.SNAP_DELETED)


class DeliverCrash(unittest.TestCase):
    """SnapshotDeliverPull: die after every delivery step; then sweep, sweep again. Delivered
    exactly once with a matching hash (or a recorded terminal state), nothing left approved,
    no temp file in the outbox."""

    STEPS = ["approved", "outbox tmp", "outbox renamed", "delivered", "host copy removed"]

    def test_steps(self):
        h = Deliver()
        try:
            sid = h.ready()
            seen = []
            with mock.patch.object(SP, "STEP_HOOK", seen.append):
                h.approve(sid)
            self.assertEqual(seen, self.STEPS)
        finally:
            h.close()

    def crash(self, h, sid, step, call):
        pid = os.fork()
        if pid == 0:
            def hook(name):
                if name == step:
                    os._exit(77)
            try:
                with mock.patch.object(SP, "STEP_HOOK", hook):
                    call(S.Store(h.platform.state_dir))
            finally:
                os._exit(1)
        _, status = os.waitpid(pid, 0)
        self.assertEqual(os.waitstatus_to_exitcode(status), 77)

    def test_crash_after_every_step(self):
        for step in self.STEPS:
            for refused in (False, True):
                with self.subTest(step=step, refused=refused):
                    h = Deliver()
                    try:
                        sid = h.ready()
                        self.crash(h, sid, step, lambda st: h.approve(sid, st=st))
                        if refused:              # the box lost its grant meanwhile
                            h.registry = {"notes": dataclasses.replace(h.project, boxes=())}
                        h.sweep()
                        h.sweep()
                        row = h.row(sid)
                        self.assertNotEqual(row["state"], S.SNAP_APPROVED)
                        self.assertNotEqual(h.plan_state(sid), S.APPROVED)
                        if refused and step in ("approved", "outbox tmp", "outbox renamed"):
                            self.assertEqual(row["state"], S.SNAP_DELETED)
                            self.assertEqual(h.plan_state(sid), S.REJECTED)
                            self.assertIsNone(h.outbox_entries(sid))
                        else:
                            self.assertEqual(row["state"], S.SNAP_DELIVERED)
                            self.assertEqual(h.plan_state(sid), "applied")
                            self.assertEqual(h.outbox_entries(sid), ["notes-prod-db.tar.gz"])
                            self.assertEqual(hashlib.sha256(h.published(sid).read_bytes())
                                             .hexdigest(), row["sha256"])
                            delivered = [e for e in h.st.events(sid)
                                         if e["kind"] == "snapshot-delivered"]
                            self.assertEqual(len(delivered), 1, "delivered once")
                        self.assertFalse(h.work(sid).exists())
                        self.assertEqual(h.st.release(h.rid)["state"], "live")
                    finally:
                        h.close()


class DeleteCrash(unittest.TestCase):
    """SnapshotDelete: die after the files went but before the row says so; sweep finishes."""

    def test_reject_then_die(self):
        h = Deliver()
        try:
            sid = h.ready()
            DeliverCrash.crash(self, h, sid, "files removed",
                               lambda st: SD.reject(h.platform, st, sid, "on the host"))
            self.assertEqual(h.row(sid)["state"], S.SNAP_REJECTED)
            self.assertFalse(h.work(sid).exists())
            h.sweep()
            h.sweep()
            self.assertEqual(h.row(sid)["state"], S.SNAP_DELETED)
            self.assertEqual(h.plan_state(sid), S.REJECTED)
        finally:
            h.close()

    def test_deadline_then_die(self):
        h = Deliver()
        try:
            sid = h.ready()
            h.approve(sid)
            due = h.row(sid)["delete_after"] + 1
            DeliverCrash.crash(self, h, sid, "files removed",
                               lambda st: SN.sweep(h.platform, st, now=due,
                                                   registry=h.registry))
            self.assertEqual(h.row(sid)["state"], S.SNAP_DELIVERED)
            self.assertIsNone(h.outbox_entries(sid))
            h.sweep(now=due)
            h.sweep(now=due)
            self.assertEqual(h.row(sid)["state"], S.SNAP_DELETED)
            self.assertIsNone(h.outbox_entries(sid))
            self.assertFalse(h.work(sid).exists())
        finally:
            h.close()


if __name__ == "__main__":
    unittest.main()
