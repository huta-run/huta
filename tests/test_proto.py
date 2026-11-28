"""The request a dev box sends (proto.parse). An old client's requests must stay valid."""

import json
import unittest

import tests._util  # noqa: F401  (puts src/ on the path)

from huta.proto import RequestError, parse

SUBMIT = {"v": 1, "id": "0123456789abcdef", "op": "submit", "project": "hello",
          "target": "prod", "sha": "0123456789abcdef0123456789abcdef01234567",
          "image": "huta-build/hello:0123456789ab"}


def raw(d: dict) -> bytes:
    return json.dumps(d).encode()


class Requests(unittest.TestCase):
    def test_v1_submit(self):
        self.assertEqual(parse(raw(SUBMIT))["op"], "submit")
        self.assertEqual(parse(raw({**SUBMIT, "digest": "sha256:" + "0" * 64}))["op"], "submit")

    def test_status(self):
        parse(raw({"v": 1, "id": "0123456789abcdef", "op": "status", "project": "hello",
                   "target": "prod"}))

    def test_version_2_refused(self):
        with self.assertRaisesRegex(RequestError, "v = 1"):
            parse(raw({**SUBMIT, "v": 2}))

    def test_unexpected_field_refused(self):
        with self.assertRaisesRegex(RequestError, "unexpected"):
            parse(raw({**SUBMIT, "colour": "blue"}))

    def test_images_map(self):
        """Several images (DESIGN-v2 §3): optional, inside v = 1."""
        imgs = {"web": {"image": "huta-build/hello:0123456789ab"},
                "api": {"image": "huta-build/hello/api:0123456789ab",
                        "digest": "sha256:" + "1" * 64}}
        self.assertEqual(parse(raw({**SUBMIT, "images": imgs}))["images"], imgs)
        for bad in ({"api": {"image": "huta-build/other/api:0123456789ab"}},
                    {"api": {"image": "huta-build/hello/web:0123456789ab"}},   # name mismatch
                    {"API": {"image": "huta-build/hello/API:0123456789ab"}},
                    {"api": "huta-build/hello/api:0123456789ab"},
                    {"api": {"image": "huta-build/hello/api:0123456789ab", "x": 1}},
                    {}):
            with self.subTest(images=bad), self.assertRaises(RequestError):
                parse(raw({**SUBMIT, "images": bad}))

    def test_image_must_belong_to_project(self):
        with self.assertRaisesRegex(RequestError, "bad image"):
            parse(raw({**SUBMIT, "image": "huta-build/other:0123456789ab"}))

    def test_v1_requests_unchanged(self):
        """What an old client sends still parses, and the new fields don't leak into old ops."""
        base = {"v": 1, "id": "0123456789abcdef", "project": "hello", "target": "prod"}
        for d in ({**base, "op": "status"}, {**base, "op": "jobs"},
                  {**base, "op": "logs", "since": "1h", "grep": "x", "tail": 5},
                  {"v": 1, "id": "0123456789abcdef", "op": "log", "release": "0123abcd"},
                  {"v": 1, "id": "0123456789abcdef", "op": "secret", "project": "hello",
                   "name": "API_TOKEN", "value": "v"}):
            with self.subTest(op=d["op"]):
                self.assertEqual(parse(raw(d)), d)
        for op in ("status", "logs", "jobs"):
            for extra in ({"snapshot": "db"}, {"snapshot_id": "0123abcd"}, {"reason": "x"}):
                with self.subTest(op=op, extra=extra), self.assertRaisesRegex(RequestError,
                                                                               "unexpected"):
                    parse(raw({**base, "op": op, **extra}))

    def test_snapshot_ops(self):
        base = {"v": 1, "id": "0123456789abcdef", "project": "hello", "target": "prod"}
        good = [{**base, "op": "snapshot", "snapshot": "db"},
                {**base, "op": "snapshot", "snapshot": "db-anon2", "reason": "slow search ✓"},
                {**base, "op": "snapshot", "snapshot": "d" * 31, "reason": "x" * 200},
                {**base, "op": "snapshot-list"},
                {**base, "op": "snapshot-status", "snapshot_id": "0123abcd"},
                {**base, "op": "snapshot-rm", "snapshot_id": "deadbeef"}]
        for d in good:
            with self.subTest(d=d):
                self.assertEqual(parse(raw(d)), d)
        bad = [{**base, "op": "snapshot"},
               {**base, "op": "snapshot", "snapshot": "DB"},
               {**base, "op": "snapshot", "snapshot": "1db"},
               {**base, "op": "snapshot", "snapshot": "d" * 32},
               {**base, "op": "snapshot", "snapshot": "../db"},
               {**base, "op": "snapshot", "snapshot": 7},
               {**base, "op": "snapshot", "snapshot": "db", "reason": ""},
               {**base, "op": "snapshot", "snapshot": "db", "reason": "x" * 201},
               {**base, "op": "snapshot", "snapshot": "db", "reason": "two\nlines"},
               {**base, "op": "snapshot", "snapshot": "db", "reason": "bell\x07"},
               {**base, "op": "snapshot", "snapshot": "db", "reason": "del\x7f"},
               {**base, "op": "snapshot", "snapshot": "db", "reason": ["x"]},
               {**base, "op": "snapshot", "snapshot": "db", "snapshot_id": "0123abcd"},
               {**base, "op": "snapshot-list", "snapshot_id": "0123abcd"},
               {**base, "op": "snapshot-status"},
               {**base, "op": "snapshot-status", "snapshot_id": "0123ABCD"},
               {**base, "op": "snapshot-status", "snapshot_id": "0123abc"},
               {**base, "op": "snapshot-status", "snapshot_id": "0123abcde"},
               {**base, "op": "snapshot-rm", "snapshot_id": "../../x"},
               {**base, "op": "snapshot-rm", "snapshot_id": "0123abcd", "reason": "x"},
               {**base, "op": "snapshot-get", "snapshot_id": "0123abcd"}]
        for d in bad:
            with self.subTest(d=d), self.assertRaises(RequestError):
                parse(raw(d))

    def test_duplicate_keys_refused(self):
        with self.assertRaisesRegex(RequestError, "duplicate"):
            parse(b'{"v": 1, "v": 1}')


if __name__ == "__main__":
    unittest.main()
