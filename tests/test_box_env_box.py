"""Box env, milestone B3 (docs/PLAN-box-env.md): op env in the protocol, the host's answers to
a box, and the client's `huta env`. Values never come back: not in answers, events or plans."""

from __future__ import annotations

import argparse
import dataclasses
import io
import json
import os
import tempfile
import unittest
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from unittest import mock

from tests._util import SHA
from tests.fakehost import FakeHost

from huta import cli, client, proto, recipe, runtime as R
from huta import store as S
from huta.cfg import ConfigError

ROOT = Path(__file__).resolve().parents[1]
SECRET = "pw-value-0123456789"


def env_req(action, **fields):
    return {"v": 1, "id": os.urandom(8).hex(), "op": "env", "project": "hello",
            "target": "prod", "action": action, **fields}


class Proto(unittest.TestCase):
    def parse(self, action, **fields):
        return proto.parse(json.dumps(env_req(action, **fields)).encode())

    def test_valid(self):
        self.parse("set", values={"A": "one two", "B_2": "x"})
        self.parse("rm", names=["A"])
        self.parse("discard")
        self.parse("discard", names=["A"])
        self.parse("list")
        self.parse("apply")
        self.parse("check", batch={"A": 3, "B": None})

    def test_refused(self):
        for action, fields in (("set", {}), ("set", {"values": {}}),
                               ("set", {"values": {"a": "x"}}),
                               ("set", {"values": {"A": ""}}),
                               ("set", {"values": {"A": "x\ny"}}),
                               ("set", {"values": {"A": "x" * (proto.MAX_SECRET + 1)}}),
                               ("set", {"values": {"A": "x"}, "names": ["A"]}),
                               ("rm", {"names": []}), ("rm", {"names": ["A", "A"]}),
                               ("list", {"names": ["A"]}), ("apply", {"values": {"A": "x"}}),
                               ("check", {"batch": {"A": 0}}), ("check", {"batch": {"A": "3"}}),
                               ("teleport", {})):
            with self.subTest(action=action, fields=fields), self.assertRaises(proto.RequestError):
                self.parse(action, **fields)

    def test_errors_never_quote_a_value(self):
        with self.assertRaises(proto.RequestError) as e:
            self.parse("set", values={"A": SECRET + "\n"})
        self.assertNotIn(SECRET, str(e.exception))


class FakeGitHub:
    def __init__(self, platform):
        pass

    def on_main(self, repo, sha):
        return True

    def ci_green(self, repo, sha):
        return True

    def read_file(self, repo, path, sha):
        return (ROOT / "examples/hello/deploy/app.toml").read_text()

    def compare(self, repo, a, b):
        return {"status": "identical", "ahead": 0, "behind": 0}


class Host(unittest.TestCase):
    def setUp(self):
        self.h = FakeHost()
        p = self.h.registry["hello"]
        self.registry = {**self.h.registry, "hello": dataclasses.replace(p, boxes=("dev",))}
        self.project = self.registry["hello"]
        self.t = self.project.targets["prod"]
        self.stack = ExitStack()
        self.stack.enter_context(mock.patch.object(R, "_ROOT_UID", os.getuid()))
        self.stack.enter_context(mock.patch.object(
            R, "_root_dir", lambda d: d.mkdir(mode=0o700, parents=True, exist_ok=True)))
        self.stack.enter_context(mock.patch.object(cli, "say", lambda *_a, **_k: None))
        for name in ("tell", "ask"):
            self.stack.enter_context(mock.patch.object(cli, name, lambda *a, **k: True))
        self.stack.enter_context(mock.patch.object(cli, "notify", lambda *a, **k: None))
        self.stack.enter_context(mock.patch.object(cli, "GitHub", FakeGitHub))
        self.stack.enter_context(mock.patch.object(recipe, "check_image", lambda *a, **k: None))
        self.stack.enter_context(mock.patch.object(recipe, "check_image_map", lambda *a, **k: None))
        self.stack.enter_context(self.h.patched())
        self.st = self.h.store()
        R.secret_dir(self.h.platform, "hello").mkdir(parents=True, exist_ok=True, mode=0o700)

    def tearDown(self):
        self.st.db.close()
        self.stack.close()
        self.h.close()

    def ask(self, action, box="dev", **fields):
        return cli.handle_request(self.h.platform, self.registry, self.st,
                                  env_req(action, **fields), "pull", box)

    def everything_said(self) -> str:
        ev = self.st.db.execute("SELECT msg FROM events").fetchall()
        plans = self.st.db.execute("SELECT plan FROM releases").fetchall()
        return json.dumps([tuple(r) for r in ev] + [tuple(r) for r in plans])

    def test_set_list_discard(self):
        a = self.ask("set", values={"PAGE_PASSWORD": SECRET, "OTHER": "x"})
        self.assertIn("staged for prod: OTHER, PAGE_PASSWORD", a["text"])
        self.assertIn("huta env apply hello prod", a["text"])
        again = self.ask("set", values={"PAGE_PASSWORD": SECRET})
        self.assertIn("nothing new to stage", again["text"])
        listed = self.ask("list")["text"]
        self.assertIn("PAGE_PASSWORD", listed)
        self.assertIn("new, staged", listed)
        self.assertIn("discarded: OTHER", self.ask("discard", names=["OTHER"])["text"])
        for text in (a["text"], again["text"], listed, self.everything_said()):
            self.assertNotIn(SECRET, text)

    def test_a_box_without_the_grant(self):
        with self.assertRaisesRegex(ConfigError, "no project 'hello' for box other"):
            self.ask("set", box="other", values={"A": "x"})

    def test_a_refused_name(self):
        with self.assertRaisesRegex(ConfigError, "PATH: reserved"):
            self.ask("set", values={"OK": "x", "PATH": "/tmp"})
        self.assertEqual(R.box_staged(self.h.platform, "hello", "prod"), {})

    def test_rm_needs_a_live_name(self):
        with self.assertRaisesRegex(ConfigError, "not set"):
            self.ask("rm", names=["NOPE"])

    def test_check(self):
        self.assertIn("fits", self.ask("check", batch={"A": 10, "B": 20})["text"])
        with self.assertRaisesRegex(ConfigError, "bytes of values"):
            self.ask("check", batch={f"V{i}": 8192 for i in range(17)})
        with self.assertRaisesRegex(ConfigError, "names, at most"):
            self.ask("check", batch={f"V{i}": 1 for i in range(65)})
        self.assertEqual(R.box_staged(self.h.platform, "hello", "prod"), {})

    def test_a_full_store_says_how_to_free_room(self):
        d = R._box_root_dirs(self.h.platform, "hello", "prod").parent
        for i in range(16):                                  # 16 × 8192: all 131072 bytes
            (d / f"V{i:02d}").write_text("x" * 8192)
            (d / f"V{i:02d}").chmod(0o600)
        text = self.ask("list")["text"]
        self.assertIn("V00", text)
        self.assertIn("8192 B", text)
        self.assertIn("uses 16 of 64 names, 131072 of 131072 bytes", text)
        with self.assertRaisesRegex(ConfigError, "huta env rm"):
            self.ask("set", values={"NEW": "v"})
        self.ask("rm", names=["V00", "V01"])                 # a staged removal frees room now
        self.ask("set", values={"NEW": "v"})
        text = self.ask("list")["text"]
        self.assertIn("uses 15 of 64 names, 114689 of 131072 bytes", text)
        self.assertRegex(text, r"V00 +live, removal staged")
        self.assertRegex(text, r"NEW +new, staged.*, 1 B")

    def test_a_part_may_pass_the_caps_for_a_moment(self):
        d = R._box_root_dirs(self.h.platform, "hello", "prod").parent
        for i in range(15):                                  # 15 × 8192 of 131072 bytes
            (d / f"V{i:02d}").write_text("x" * 8192)
            (d / f"V{i:02d}").chmod(0o600)
        grow = {"A_NEW": "y" * 8192, "A_TWO": "y" * 8192}  # 17 × 8192: over, without parts
        with self.assertRaisesRegex(ConfigError, "bytes of values"):
            self.ask("set", values=grow)
        self.ask("set", values=grow, part=True)              # a part of a checked batch
        self.ask("rm", names=["V00", "V01"])                  # the rest of the batch
        self.assertEqual(len(R.box_edits(self.h.platform, self.project, self.t)), 4)

    def test_apply_needs_edits_and_a_live_release(self):
        with self.assertRaisesRegex(ConfigError, "no box env edits are staged"):
            self.ask("apply")
        self.ask("set", values={"PAGE_PASSWORD": SECRET})
        with self.assertRaisesRegex(ConfigError, "nothing is live"):
            self.ask("apply")

    def live_release(self) -> str:
        image = self.h.add_image("hello", SHA)
        rid = cli.plan_release(self.h.platform, self.project, self.st, self.t, SHA, image,
                               f"huta-build/hello:{SHA[:12]}", FakeGitHub(None))
        self.st.transition(rid, S.PLANNED, S.APPROVED)
        self.assertEqual(recipe.run(self.h.platform, self.st, self.project, self.t, rid,
                                    self.h.cert, ["173.245.48.0/20"], lambda _m: None), S.LIVE)
        return rid

    def test_apply_plans_the_live_release(self):
        live = self.live_release()
        self.ask("set", values={"PAGE_PASSWORD": SECRET})
        a = self.ask("apply")
        rid = a["release"]
        r = self.st.release(rid)
        plan = json.loads(r["plan"])
        self.assertEqual(r["sha"], SHA)
        self.assertEqual(r["image_id"], self.st.release(live)["image_id"])   # nothing imported
        self.assertEqual(set(plan["box_staged"]), {"PAGE_PASSWORD"})
        self.assertTrue(any(c.startswith("🔑 box env of prod: +PAGE_PASSWORD")
                            for c in plan["changes"]), plan["changes"])
        self.assertEqual(plan["class"], "infra")
        self.assertNotIn(SECRET, a["text"] + self.everything_said())


class Client(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="huta-test-envclient-"))
        self.sent: list[dict] = []
        self.stack = ExitStack()
        self.stack.enter_context(mock.patch.object(client, "_send", self.send))

    def tearDown(self):
        self.stack.close()
        import shutil
        shutil.rmtree(self.dir, ignore_errors=True)

    def send(self, req, wait):
        self.sent.append(req)
        return {"ok": True, "text": "fine"}

    def run_env(self, *argv, stdin=""):
        ns = argparse.Namespace(action=argv[0], project="hello", target="prod",
                                names=list(argv[1:]), file=None, apply=False, no_apply=False)
        return ns

    def call(self, ns, stdin=""):
        with mock.patch("sys.stdin", io.StringIO(stdin)), redirect_stdout(io.StringIO()):
            return client.cmd_env(ns)

    def actions(self):
        return [(r["action"], sorted(r.get("values", r.get("names", r.get("batch", []))) or []))
                for r in self.sent]

    def test_set_reads_stdin_in_order(self):
        ns = self.run_env("set", "A", "B")
        self.call(ns, "one\ntwo words\n")
        self.assertEqual(self.sent[0]["values"], {"A": "one", "B": "two words"})
        self.assertEqual(len(self.sent), 1)
        for r in self.sent:
            proto.parse(json.dumps(r).encode())

    def test_set_with_apply(self):
        ns = self.run_env("set", "A")
        ns.apply = True
        self.call(ns, "one\n")
        self.assertEqual([r["action"] for r in self.sent], ["set", "apply"])

    def test_set_needs_one_line_per_name(self):
        with self.assertRaisesRegex(client.ClientError, "2 names but 1 lines"):
            self.call(self.run_env("set", "A", "B"), "one\n")
        self.assertEqual(self.sent, [])

    def write(self, text) -> str:
        f = self.dir / ".env"
        f.write_text(text)
        return str(f)

    def test_import_everything_then_apply(self):
        ns = self.run_env("import")
        ns.file = self.write("# comment\nA=1\nexport B='two'\n\nC=\"3 3\"\n")
        self.call(ns)
        self.assertEqual([r["action"] for r in self.sent], ["set", "apply"])
        self.assertEqual(self.sent[0]["values"], {"A": "1", "B": "two", "C": "3 3"})

    def test_import_stage_only_and_named(self):
        ns = self.run_env("import", "A")
        ns.file, ns.no_apply = self.write("A=1\nB=2\n"), True
        self.call(ns)
        self.assertEqual([(r["action"], r["values"]) for r in self.sent], [("set", {"A": "1"})])

    def test_import_is_strict(self):
        for text, why in (("A=1\nA=2\n", "appears twice"), ("A=1\njunk\n", "KEY=VALUE"),
                          ("lower=1\n", "KEY=VALUE"), ('A="abc\n', "quotes"),
                          ('A="abc" # note\n', "quotes"), ("A='a'b'\n", "quotes"),
                          ("A=abc # note\n", "' #'")):
            ns = self.run_env("import")
            ns.file = self.write(text)
            with self.subTest(text=text), self.assertRaisesRegex(client.ClientError, why):
                self.call(ns)
        self.assertEqual(self.sent, [])

    def test_a_large_import_is_checked_then_sent_in_parts(self):
        values = {f"V{i:02d}": "x" * 8000 for i in range(10)}
        ns = self.run_env("import")
        ns.file = self.write("".join(f"{k}={v}\n" for k, v in values.items()))
        self.call(ns)
        acts = [r["action"] for r in self.sent]
        self.assertEqual(acts[0], "check")
        self.assertEqual(self.sent[0]["batch"], {k: 8000 for k in values})
        self.assertEqual(acts[-1], "apply")
        sets = [r for r in self.sent if r["action"] == "set"]
        self.assertGreater(len(sets), 1)
        merged = {}
        for r in sets:
            raw = json.dumps(r).encode()
            self.assertLessEqual(len(raw), proto.MAX_REQUEST)
            proto.parse(raw)
            merged.update(r["values"])
        self.assertEqual(merged, values)

    def test_a_name_twice_on_set(self):
        with self.assertRaisesRegex(client.ClientError, "twice"):
            self.call(self.run_env("set", "A", "A"), "one\ntwo\n")
        self.assertEqual(self.sent, [])

    def test_a_value_too_large_for_one_request(self):
        ns = self.run_env("import")
        ns.file = self.write("A=" + "é" * 8192 + "\n")
        with self.assertRaisesRegex(client.ClientError, "too large to send"):
            self.call(ns)
        self.assertEqual(self.sent, [])

    def test_parts_are_marked(self):
        values = {f"V{i:02d}": "x" * 8000 for i in range(4)}
        ns = self.run_env("import")
        ns.file = self.write("".join(f"{k}={v}\n" for k, v in values.items()))
        self.call(ns)
        self.assertTrue(all(r.get("part") is True for r in self.sent if r["action"] == "set"))
        ns = self.run_env("import")
        ns.file = self.write("A=1\n")
        self.sent.clear()
        self.call(ns)
        self.assertNotIn("part", self.sent[0])

    def test_a_bad_value_is_refused_before_sending(self):
        ns = self.run_env("import")
        ns.file = self.write("A=\n")
        with self.assertRaisesRegex(client.ClientError, "A: one line"):
            self.call(ns)
        self.assertEqual(self.sent, [])


if __name__ == "__main__":
    unittest.main()
