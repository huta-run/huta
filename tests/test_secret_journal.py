"""The staged-secret journal (runtime.claim_staged / promote_claimed / settle_secrets) and who
settles it. A release that died after its values went live leaves the journal behind; every
path that runs reconcile and then starts containers or a job must settle it first, so nothing
starts with the values of a release that never went live."""

from __future__ import annotations

import dataclasses
import re
import shutil
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest import mock

from tests._util import IMAGE, SHA, etc_copy, load

from huta import cli, runtime as R, store as S

ROOT = Path(__file__).resolve().parents[1]


class Journal(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="huta-test-journal-"))
        self.etc = etc_copy()
        platform, registry = load(self.etc)
        self.project = registry["hello"]
        self.platform = dataclasses.replace(platform, secrets_dir=self.tmp / "secrets",
                                            state_dir=self.tmp / "state")
        self.stack = ExitStack()
        # Tests run as an ordinary user: the root-ownership checks are skipped.
        self.stack.enter_context(mock.patch.object(
            R, "_root_dir", lambda d: d.mkdir(mode=0o700, parents=True, exist_ok=True)))
        self.stack.enter_context(mock.patch.object(
            R, "read_secret", lambda p, remember=True: Path(p).read_text().strip()))
        self.stack.enter_context(mock.patch.object(S, "assert_root_dir", lambda _p: None))
        self.stack.enter_context(mock.patch.object(cli, "say", lambda *_a, **_k: None))
        self.st = S.Store(self.platform.state_dir)
        self.live = R.secret_dir(self.platform, "hello")
        self.live.mkdir(parents=True, mode=0o700)

    def tearDown(self):
        self.stack.close()
        shutil.rmtree(self.tmp, ignore_errors=True)
        shutil.rmtree(self.etc, ignore_errors=True)

    def release(self) -> str:
        return self.st.new_release(project="hello", target="prod", sha=SHA, image_id=IMAGE,
                                   image_tag="huta/hello:test", app_toml="{}", plan={},
                                   plan_hash="h", built_by="test")

    def applied(self, old: str | None = "old", new: str = "new") -> str:
        """A release whose staged value went live, then the process died (no settle)."""
        if old is not None:
            (self.live / "API_TOKEN").write_text(old)
        R.secret_stage(self.platform, "hello", "API_TOKEN", new)
        staged = R.staged_dir(self.platform, "hello")
        rid = self.release()
        R.claim_staged(self.platform, "hello", rid,
                       {"API_TOKEN": R._fingerprint(staged / "API_TOKEN")})
        R.promote_claimed(self.platform, "hello", rid, [])
        self.assertEqual((self.live / "API_TOKEN").read_text(), new)
        return rid

    def journal(self) -> set[str]:
        return R.pending_journal(self.platform, "hello")

    def test_nothing_activated_puts_the_old_value_back(self):
        rid = self.applied()
        self.st.set_state(rid, S.NOTHING_ACTIVATED)   # what reconcile records after the crash
        cli.settle_due(self.platform, self.st, self.project)
        self.assertEqual((self.live / "API_TOKEN").read_text(), "old")
        self.assertEqual((R.staged_dir(self.platform, "hello") / "API_TOKEN").read_text(), "new")
        self.assertEqual(self.journal(), set())

    def test_no_old_value_removes_the_new_one(self):
        rid = self.applied(old=None)
        self.st.set_state(rid, S.ROLLED_BACK)
        cli.settle_due(self.platform, self.st, self.project)
        self.assertFalse((self.live / "API_TOKEN").exists())
        self.assertEqual((R.staged_dir(self.platform, "hello") / "API_TOKEN").read_text(), "new")
        self.assertEqual(self.journal(), set())

    def test_live_keeps_the_new_value(self):
        rid = self.applied()
        self.st.set_state(rid, S.LIVE)
        cli.settle_due(self.platform, self.st, self.project)
        self.assertEqual((self.live / "API_TOKEN").read_text(), "new")
        self.assertFalse((R.staged_dir(self.platform, "hello") / "API_TOKEN").exists())
        self.assertEqual(self.journal(), set())

    def test_a_running_release_is_left_alone_without_waiting(self):
        # Another target's release is still applying: it holds the secrets lock. settle_due
        # must neither wait for it (wait=0 would raise) nor touch its journal.
        rid = self.applied()
        self.st.set_state(rid, S.RUNNING)
        with self.st.lock("hello", R.SECRETS_LOCK):
            cli.settle_due(self.platform, self.st, self.project, wait=0)
        self.assertEqual(self.journal(), {rid})
        self.assertEqual((self.live / "API_TOKEN").read_text(), "new")

    def test_nothing_due_takes_no_lock(self):
        with self.st.lock("hello", R.SECRETS_LOCK):
            cli.settle_due(self.platform, self.st, self.project, wait=0)


class EveryReconcileSettles(unittest.TestCase):
    """A source check: every reconcile in the code that later starts containers or jobs is
    followed by settle_due or settle_journal. A new caller that forgets it fails here."""

    def test_callers(self):
        for f in ("src/huta/cli.py", "src/huta/jobs.py"):
            lines = (ROOT / f).read_text().splitlines()
            for i, line in enumerate(lines):
                if not re.search(r"\breconcile\(platform, st, project, t, \w+\)", line):
                    continue
                after = "\n".join(lines[i + 1:i + 6])
                self.assertRegex(after, r"settle_(due|journal)\(",
                                 f"{f}:{i + 1} runs reconcile without settling the journal")


if __name__ == "__main__":
    unittest.main()
