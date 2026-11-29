"""The box side of data snapshots (docs/PLAN-snapshot.md, milestone S3): the four request ops
in cli.handle_request (grants, other boxes, per_day, repeats, push, what an answer may carry),
the refusal path on both transports, and the client's `huta snapshot get` against a fake
outbox.

The host is tests/test_snapdeliver.Deliver (notes/prod with a live release declaring snapshot
"db", a pull transport with a temporary outbox, systemd-run faked).
"""

import argparse
import dataclasses
import hashlib
import io
import json
import os
import shutil
import socket
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from tests.test_snapdeliver import Deliver
from tests.test_snapprep import SECRET

from huta import cli, client, intake, snapdeliver as SD, snapprep as SP, store as S


def req(op, **fields):
    return {"v": 1, "id": os.urandom(8).hex(), "op": op, "project": "notes", "target": "prod",
            **fields}


class Base(unittest.TestCase):
    def setUp(self):
        self.h = Deliver()
        self.st = self.h.st

    def tearDown(self):
        self.h.close()

    def ask(self, op, transport="pull", box="dev", registry=None, st=None, **fields):
        return cli.handle_request(self.h.platform, registry or self.h.registry, st or self.st,
                                  req(op, **fields), transport, box)

    def refused(self, op, **kw):
        with self.assertRaises(Exception) as e:
            self.ask(op, **kw)
        return f"{type(e.exception).__name__}: {e.exception}"

    def delivered(self):
        sid = self.ask("snapshot", snapshot="db")["snapshot_id"]
        self.assertEqual(SP.prepare(self.h.platform, self.st, self.h.project, self.h.t, sid),
                         S.SNAP_READY)
        self.assertEqual(self.h.approve(sid), S.SNAP_DELIVERED)
        return sid


class Ops(Base):
    def test_request_answers_the_id_and_how_to_poll(self):
        a = self.ask("snapshot", snapshot="db", reason="search is slow")
        sid = a["snapshot_id"]
        self.assertEqual((a["ok"], a["state"], a["repeat"]), (True, S.SNAP_PREPARING, False))
        self.assertIn(f"huta snapshot status notes prod {sid}", a["next"])
        self.assertIn("owner", a["next"])
        self.assertEqual(self.h.row(sid)["reason"], "search is slow")
        self.assertEqual(len(self.h.units), 1)

    def test_a_repeat_returns_the_open_id(self):
        first = self.ask("snapshot", snapshot="db")
        again = self.ask("snapshot", snapshot="db")
        self.assertEqual((again["snapshot_id"], again["repeat"]), (first["snapshot_id"], True))
        self.assertEqual(len(self.h.units), 1)

    def test_wrong_box_answers_exactly_like_a_missing_project(self):
        for op, fields in (("snapshot", {"snapshot": "db"}), ("snapshot-list", {}),
                           ("snapshot-status", {"snapshot_id": "00000000"}),
                           ("snapshot-rm", {"snapshot_id": "00000000"})):
            with self.subTest(op=op):
                wrong = self.refused(op, box="laptop", **fields)
                missing = self.refused(op, box="laptop", registry={"other": self.h.project},
                                       **fields)
                self.assertEqual(wrong, missing)
                self.assertEqual(wrong, "ConfigError: no project 'notes' for box laptop")
        self.assertEqual(self.st.snapshots(), [])

    def test_another_box_id_answers_like_a_missing_one(self):
        other = self.st.new_snapshot(project="notes", target="prod", name="db", box="laptop",
                                     transport="pull", release_id=self.h.rid, definition={},
                                     reason="", per_day=9)
        staging = self.st.new_snapshot(project="notes", target="staging", name="db", box="dev",
                                       transport="pull", release_id=self.h.rid, definition={},
                                       reason="", per_day=9)
        for op in ("snapshot-status", "snapshot-rm"):
            for sid in (other, staging, "0badc0de"):
                with self.subTest(op=op, sid=sid):
                    self.assertEqual(self.refused(op, snapshot_id=sid),
                                     f"RuntimeError: no snapshot {sid} for box dev")
        self.assertEqual(self.h.row(other)["state"], S.SNAP_PREPARING, "not removed")
        self.assertEqual(self.ask("snapshot-list")["snapshots"], [])

    def test_per_day(self):
        reg = self.h.with_target(**{**self.h.t.snapshot, "per_day": 1})
        sid = self.ask("snapshot", snapshot="db", registry=reg)["snapshot_id"]
        self.st.snapshot_transition(sid, S.SNAP_PREPARING, S.SNAP_FAILED, "x")
        self.assertIn("at most 1", self.refused("snapshot", snapshot="db", registry=reg))

    def test_refusals_before_any_row(self):
        self.assertIn("declares no snapshot", self.refused("snapshot", snapshot="other"))
        self.assertIn("one line", self.refused("snapshot", snapshot="db", reason="rtl ‮ x"))
        reg = self.h.with_target()
        self.assertIn("allows no snapshots", self.refused("snapshot", snapshot="db",
                                                          registry=reg))
        self.assertEqual(self.st.snapshots(), [])

    def test_one_open_row_under_concurrent_requests(self):
        barrier = threading.Barrier(3)
        out, errors = [], []

        def go():
            with mock.patch.object(S, "assert_root_dir", lambda _p: None):
                st = S.Store(self.h.platform.state_dir)
            try:
                barrier.wait()
                out.append(self.ask("snapshot", st=st, snapshot="db"))
            except Exception as e:  # noqa: BLE001
                errors.append(e)
            finally:
                st.db.close()
        threads = [threading.Thread(target=go) for _ in range(3)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(30)
        self.assertEqual(errors, [])
        self.assertEqual(len({a["snapshot_id"] for a in out}), 1)
        self.assertEqual(sorted(a["repeat"] for a in out), [False, True, True])
        self.assertEqual(len(self.st.snapshots(states=S.SNAP_OPEN)), 1)

    def test_list_status_rm_after_delivery(self):
        sid = self.delivered()
        [v] = self.ask("snapshot-list")["snapshots"]
        self.assertEqual(v["id"], sid)
        s = self.ask("snapshot-status", snapshot_id=sid)
        self.assertEqual(s["snapshot"]["path"], f"snapshots/{sid}/notes-prod-db.tar.gz")
        self.assertEqual(s["snapshot"]["state"], S.SNAP_DELIVERED)
        self.assertIn(sid, s["text"])
        kinds = [e["kind"] for e in self.st.events(limit=200)]
        self.assertEqual(kinds.count("snapshot-read"), 2, "one event per read")
        r = self.ask("snapshot-rm", snapshot_id=sid)
        self.assertEqual(r["state"], S.SNAP_DELETED)
        self.assertIsNone(self.h.outbox_entries(sid))
        gone = self.ask("snapshot-status", snapshot_id=sid)["snapshot"]
        self.assertIsNone(gone["delete_after"], "not the time it was due")
        self.assertAlmostEqual(gone["deleted"], time.time(), delta=60)

    def test_every_op_sweeps_the_target_first(self):
        sid = self.ask("snapshot", snapshot="db")["snapshot_id"]
        self.st.db.execute("UPDATE snapshots SET created=? WHERE id=?",
                           (time.time() - 3600, sid))
        s = self.ask("snapshot-status", snapshot_id=sid)["snapshot"]
        self.assertIn(s["state"], (S.SNAP_FAILED, S.SNAP_DELETED))
        self.assertEqual(s["refusal"], "interrupted")

    def test_a_failing_sweep_never_fails_the_request(self):
        with mock.patch("huta.snapshot.sweep", side_effect=RuntimeError("boom")):
            self.assertEqual(self.ask("snapshot-list")["snapshots"], [])

    def test_a_busy_target_is_skipped(self):
        from huta import snapshot as SN
        fd = self.st.acquire("notes", SN.lock_name("prod"), wait=0)
        try:
            self.assertTrue(self.ask("snapshot-list")["ok"])
        finally:
            os.close(fd)

    def test_status_never_carries_output_or_refusal_detail(self):
        self.h.check_rc = 1
        sid = self.ask("snapshot", snapshot="db", reason="my private note")["snapshot_id"]
        self.assertEqual(SP.prepare(self.h.platform, self.st, self.h.project, self.h.t, sid),
                         S.SNAP_FAILED)
        self.assertEqual(self.h.row(sid)["refusal"], "check-failed")
        details = [e["msg"] for e in self.st.events(sid)]
        for op, fields in (("snapshot-status", {"snapshot_id": sid}), ("snapshot-list", {})):
            with self.subTest(op=op):
                blob = json.dumps(self.ask(op, **fields))
                self.assertIn("check-failed", blob)
                for bad in ("checked", "wrote 2 files", SECRET, "my private note", *details):
                    self.assertNotIn(bad, blob)
        v = self.ask("snapshot-status", snapshot_id=sid)["snapshot"]
        self.assertLessEqual(set(SD.BOX_FIELDS), set(v))
        self.assertLessEqual(set(v), set(SD.BOX_FIELDS) | set(SD.BOX_DERIVED))


class Push(Base):
    def test_push_request_is_refused_but_list_status_rm_work(self):
        self.assertIn("S4", self.refused("snapshot", transport="push", snapshot="db"))
        self.assertEqual(self.st.snapshots(), [])
        sid = self.st.new_snapshot(project="notes", target="prod", name="db", box="dev",
                                   transport="push", release_id=self.h.rid, definition={},
                                   reason="", per_day=9)
        pulled = self.st.new_snapshot(project="notes", target="staging", name="db", box="dev",
                                      transport="pull", release_id=self.h.rid, definition={},
                                      reason="", per_day=9)
        self.assertEqual([v["id"] for v in self.ask("snapshot-list", transport="push")
                          ["snapshots"]], [sid])
        self.assertEqual(self.ask("snapshot-status", transport="push", snapshot_id=sid)
                         ["snapshot"]["state"], S.SNAP_PREPARING)
        self.assertIn(f"no snapshot {pulled} for box dev",
                      self.refused("snapshot-status", transport="push", snapshot_id=pulled))
        self.assertEqual(self.ask("snapshot-rm", transport="push", snapshot_id=sid)["state"],
                         S.SNAP_DELETED)


class Transports(Base):
    """A RuntimeError from the snapshot ops reaches the box as an answered refusal."""

    def test_pull_intake_answers_a_refusal(self):
        r = req("snapshot", snapshot="nope")
        with mock.patch.object(intake, "assert_root_dir", lambda _p: None), \
                mock.patch.object(cli, "say", lambda _m: None):
            cli._intake_one(self.h.platform, self.h.registry, self.st, self.h.platform.pull,
                            r["id"], json.dumps(r).encode(), None)
        ans = json.loads((Path(self.h.platform.pull["outbox"]) / f"{r['id']}.json").read_text())
        self.assertFalse(ans["ok"])
        self.assertIn("RuntimeError: the live release declares no snapshot 'nope'", ans["error"])

    def test_push_answers_a_refusal_without_failing_the_unit(self):
        platform = dataclasses.replace(self.h.platform, push={"boxes": ["dev"],
                                                              "registry_local": "x"})
        here, there = socket.socketpair()
        r = req("snapshot", snapshot="db")
        there.sendall(json.dumps(r).encode())
        there.shutdown(socket.SHUT_WR)
        from huta import accounts
        with mock.patch.object(cli, "ctx", lambda: (platform, self.h.registry, self.st)), \
                mock.patch.object(cli, "_peer_box", lambda _s: "dev"), \
                mock.patch.object(accounts, "box_ok", lambda _b: True), \
                mock.patch.object(cli, "say", lambda _m: None), \
                mock.patch.object(cli.os, "dup", lambda _fd, real=os.dup: real(here.fileno())):
            rc = cli.cmd_push_request(argparse.Namespace())
        here.close()
        ans = json.loads(there.makefile().readline())
        there.close()
        self.assertEqual(rc, 0, "a refusal is an answer, not a failure")
        self.assertEqual((ans["ok"], ans["id"]), (False, r["id"]))
        self.assertIn("RuntimeError: snapshots over push come with push delivery", ans["error"])


# ------------------------------------------------------------------ the client's get

SID = "a1b2c3d4"
FILE = "notes-prod-db.tar.gz"


class Get(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="huta-snapget-"))
        self.outbox = self.root / "outbox"
        self.data = os.urandom(5000)
        d = self.outbox / "snapshots" / SID
        d.mkdir(parents=True)
        (d / FILE).write_bytes(self.data)
        self.dest = self.root / "here"
        self.dest.mkdir()
        self.view = {"id": SID, "name": "db", "state": "delivered", "created": time.time() - 60,
                     "refusal": None, "size": len(self.data),
                     "sha256": hashlib.sha256(self.data).hexdigest(),
                     "delete_after": time.time() + 86400, "file": FILE,
                     "path": f"snapshots/{SID}/{FILE}"}
        self.sent = []
        self.transport = "pull"

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def send(self, r, wait):
        self.sent.append(r)
        return {"v": 1, "id": r["id"], "ok": True, "snapshot": dict(self.view)}

    def get(self, out=None, **view):
        self.view.update(view)
        a = argparse.Namespace(action="get", project="notes", target="prod", arg=SID,
                               out=str(out) if out else None, reason=None, wait=False)
        cfg = {"transport": self.transport, "pull": {"outbox": str(self.outbox)}}
        cwd = os.getcwd()
        os.chdir(self.dest)
        try:
            with mock.patch.object(client, "_config", lambda: cfg), \
                    mock.patch.object(client, "_send", self.send), \
                    redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                return client.cmd_snapshot(a)
        finally:
            os.chdir(cwd)

    def entries(self):
        return sorted(os.listdir(self.dest))

    def test_success_writes_0600_with_its_own_name(self):
        self.assertEqual(self.get(), 0)
        f = self.dest / FILE
        self.assertEqual(f.read_bytes(), self.data)
        self.assertEqual(f.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.entries(), [FILE], "no temp file left")
        self.assertEqual(self.sent[0]["op"], "snapshot-status")
        self.assertEqual(self.sent[0]["snapshot_id"], SID)

    def test_out(self):
        self.assertEqual(self.get(out=self.dest / "copy.tgz"), 0)
        self.assertEqual((self.dest / "copy.tgz").read_bytes(), self.data)

    def test_wrong_hash(self):
        with self.assertRaisesRegex(client.ClientError, "sha256"):
            self.get(sha256="0" * 64)
        self.assertEqual(self.entries(), [])

    def test_wrong_size(self):
        for size in (len(self.data) - 1, len(self.data) + 1):
            with self.subTest(size=size), self.assertRaisesRegex(client.ClientError, "bytes"):
                self.get(size=size)
            self.assertEqual(self.entries(), [])

    def test_existing_destination(self):
        (self.dest / FILE).write_text("mine")
        with self.assertRaisesRegex(client.ClientError, "exists"):
            self.get()
        self.assertEqual((self.dest / FILE).read_text(), "mine")
        os.symlink("/nonexistent", self.dest / "dangling")
        with self.assertRaisesRegex(client.ClientError, "exists"):
            self.get(out=self.dest / "dangling")

    def test_created_meanwhile_is_not_overwritten(self):
        real = os.link

        def racing(*a, **k):
            (self.dest / FILE).write_text("theirs")
            return real(*a, **k)
        with mock.patch.object(client.os, "link", racing), \
                self.assertRaisesRegex(client.ClientError, "exists"):
            self.get()
        self.assertEqual((self.dest / FILE).read_text(), "theirs")
        self.assertEqual(self.entries(), [FILE])

    def test_symlinked_file(self):
        f = self.outbox / "snapshots" / SID / FILE
        elsewhere = self.root / "elsewhere"
        elsewhere.write_bytes(self.data)
        f.unlink()
        f.symlink_to(elsewhere)
        with self.assertRaisesRegex(client.ClientError, "in the outbox"):
            self.get()
        self.assertEqual(self.entries(), [])

    def test_symlinked_directory(self):
        d = self.outbox / "snapshots" / SID
        moved = self.root / "moved"
        d.rename(moved)
        d.symlink_to(moved)
        with self.assertRaisesRegex(client.ClientError, "no symlink"):
            self.get()
        self.assertEqual(self.entries(), [])

    def test_bad_path_from_the_answer(self):
        for view in ({"path": "../x"}, {"path": f"snapshots/{SID}/../{FILE}"},
                     {"file": "../x", "path": f"snapshots/{SID}/../x"},
                     {"file": ".hidden.tar.gz", "path": f"snapshots/{SID}/.hidden.tar.gz"},
                     {"path": f"snapshots/deadbeef/{FILE}"},
                     {"size": "5000"}, {"sha256": None}, {"size": True}):
            with self.subTest(view=view), \
                    self.assertRaisesRegex(client.ClientError, "doesn't name a file"):
                self.get(**{**self.view, **view})
            self.setUp_view()
        self.assertEqual(self.entries(), [])

    def setUp_view(self):
        self.view.update(file=FILE, path=f"snapshots/{SID}/{FILE}", size=len(self.data),
                         sha256=hashlib.sha256(self.data).hexdigest())

    def test_not_delivered_yet(self):
        with self.assertRaisesRegex(client.ClientError, "ready, not delivered"):
            self.get(state="ready", file=None, path=None)
        self.assertEqual(self.entries(), [])

    def test_push_says_s4(self):
        self.transport = "push"
        with self.assertRaisesRegex(client.ClientError, "S4"):
            self.get()
        self.assertEqual(self.sent, [])


class ClientWait(unittest.TestCase):
    def test_wait_polls_until_delivered_and_prints_get(self):
        states = iter(["preparing", "ready", "ready", "delivered"])

        def send(r, wait):
            if r["op"] == "snapshot":
                return {"v": 1, "id": r["id"], "ok": True, "snapshot_id": SID,
                        "state": "preparing", "repeat": False, "text": "t", "next": "n"}
            return {"v": 1, "id": r["id"], "ok": True,
                    "snapshot": {"id": SID, "name": "db", "state": next(states)}}
        a = argparse.Namespace(action="request", project="notes", target="prod", arg="db",
                               out=None, reason="why", wait=True)
        out = io.StringIO()
        with mock.patch.object(client, "_config", lambda: {"transport": "pull"}), \
                mock.patch.object(client, "_send", send), \
                mock.patch.object(client, "SNAP_POLL", 0), \
                redirect_stdout(out), redirect_stderr(io.StringIO()):
            self.assertEqual(client.cmd_snapshot(a), 0)
        self.assertIn(f"huta snapshot get notes prod {SID}", out.getvalue())
        self.assertEqual(out.getvalue().count("… a1b2c3d4: ready"), 1, "state changes only")

    def test_wait_ends_on_a_final_state(self):
        def send(r, wait):
            if r["op"] == "snapshot":
                return {"v": 1, "id": r["id"], "ok": True, "snapshot_id": SID,
                        "state": "preparing", "repeat": False}
            return {"v": 1, "id": r["id"], "ok": True,
                    "snapshot": {"id": SID, "name": "db", "state": "failed",
                                 "refusal": "check-failed"}}
        a = argparse.Namespace(action="request", project="notes", target="prod", arg="db",
                               out=None, reason=None, wait=True)
        with mock.patch.object(client, "_config", lambda: {"transport": "pull"}), \
                mock.patch.object(client, "_send", send), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(client.cmd_snapshot(a), 1)


if __name__ == "__main__":
    unittest.main()
