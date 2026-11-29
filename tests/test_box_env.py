"""Box env, milestone B1 (docs/PLAN-box-env.md): the per-target store, its name rules, who gets
the values (the public component only) and where they are redacted (the target's own output,
never the global redactor)."""

from __future__ import annotations

import os
import shutil
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest import mock

from tests._util import IMAGE, SHA, app_toml, etc_copy, load

from huta import cfg, logs as L, recipe, runtime as R, snapprep
from huta.cfg import ConfigError

VALUE = "box-chosen-value-0123"


class Base(unittest.TestCase):
    def setUp(self):
        self.etc = etc_copy()
        self.stack = ExitStack()
        # Tests run as an ordinary user: the store's owner is this user instead of root.
        self.stack.enter_context(mock.patch.object(R, "_ROOT_UID", os.getuid()))
        self.load()

    def load(self):
        self.platform, self.reg = load(self.etc)

    def tearDown(self):
        self.stack.close()
        shutil.rmtree(self.etc, ignore_errors=True)

    def store(self, project: str, target: str) -> Path:
        d = R.box_dir(self.platform, project, target)
        for x in (d.parent.parent, d.parent, d):
            x.mkdir(exist_ok=True, mode=0o700)
        return d

    def put(self, project: str, target: str, name: str, value: str = VALUE) -> Path:
        p = self.store(project, target) / name
        p.write_text(value)
        p.chmod(0o600)
        return p

    def env(self, project="hello", target="prod", **kw):
        p = self.reg[project]
        return R.box_env(self.platform, p, p.targets[target], **kw)

    def registry(self, project: str, extra: str):
        f = self.etc / "projects.d" / f"{project}.toml"
        f.write_text(f.read_text() + extra)
        self.load()


class Config(Base):
    def test_on_by_default(self):
        self.assertTrue(self.reg["hello"].targets["prod"].box_env)

    def test_off(self):
        f = self.etc / "projects.d" / "hello.toml"
        f.write_text(f.read_text().replace('slots = [19100, 19101]\n',
                                           'slots = [19100, 19101]\nbox_env = false\n'))
        self.load()
        self.assertFalse(self.reg["hello"].targets["prod"].box_env)

    def test_not_a_bool(self):
        f = self.etc / "projects.d" / "hello.toml"
        f.write_text(f.read_text().replace('slots = [19100, 19101]\n',
                                           'slots = [19100, 19101]\nbox_env = "yes"\n'))
        with self.assertRaisesRegex(ConfigError, "box_env must be true or false"):
            self.load()


class Names(Base):
    def refusal(self, name, project="hello"):
        return R.box_refusal(self.platform, self.reg[project], name)

    def test_a_plain_name(self):
        self.assertIsNone(self.refusal("PAGE_PASSWORD"))

    def test_reserved_and_generated(self):
        for n in ("PATH", "LD_PRELOAD", "NODE_OPTIONS", "HTTPS_PROXY", "RELEASE_SHA",
                  "HUTA_SLOT", "HUTA_UPSTREAM_X", "HUTA_SENTRY_DSN_PROD", "DATABASE_URL",
                  "SENTRY_DSN", "MATOMO_SITE_ID"):
            self.assertIsNotNone(self.refusal(n), n)

    def test_bad_names(self):
        for n in ("lower", "1X", "A-B", "X" * 65, ".staged", "", "PAGE\n", "PATH\n"):
            self.assertIsNotNone(self.refusal(n), n)

    def test_registry_names_of_any_target(self):
        # shop: target secrets, component env and secrets.
        for n in ("SHOP_SESSION_KEY", "API_DB_KEY"):
            self.assertEqual(self.refusal(n, "shop"), "the host registry already uses it", n)

    def test_an_operator_secret_file(self):
        d = R.secret_dir(self.platform, "hello")
        d.mkdir(exist_ok=True)
        (d / "OLD_TOKEN").write_text("x")
        self.assertEqual(self.refusal("OLD_TOKEN"), "the host already has a secret of that name")


class Store(Base):
    def test_empty(self):
        self.assertEqual(self.env(), {})
        self.store("hello", "prod")
        self.assertEqual(self.env(), {})

    def test_values_and_placeholders(self):
        self.put("hello", "prod", "PAGE_PASSWORD")
        self.assertEqual(self.env(), {"PAGE_PASSWORD": VALUE})
        self.assertEqual(self.env(with_values=False), {"PAGE_PASSWORD": R.SECRET_PLACEHOLDER})
        self.assertEqual(self.env(target="legacy"), {})      # per target

    def test_dot_files_are_not_values(self):
        self.put("hello", "prod", ".staged")
        self.put("hello", "prod", ".PAGE.123.new")
        self.assertEqual(self.env(), {})

    def test_a_name_the_registry_took_since_fails_closed(self):
        self.put("hello", "prod", "API_TOKEN")
        self.registry("hello", "")   # unchanged: accepted
        self.assertIn("API_TOKEN", self.env())
        f = self.etc / "projects.d" / "hello.toml"
        f.write_text(f.read_text().replace('slots = [19100, 19101]\n',
                                           'slots = [19100, 19101]\nsecrets = ["API_TOKEN"]\n'))
        self.load()
        with self.assertRaisesRegex(ConfigError, "API_TOKEN: the host registry already uses it"):
            self.env()

    def test_turned_off_with_values_fails_closed(self):
        self.put("hello", "prod", "PAGE_PASSWORD")
        f = self.etc / "projects.d" / "hello.toml"
        f.write_text(f.read_text().replace('slots = [19100, 19101]\n',
                                           'slots = [19100, 19101]\nbox_env = false\n'))
        self.load()
        with self.assertRaisesRegex(ConfigError, "box_env is off"):
            self.env()

    def test_caps(self):
        for i in range(R.BOX_MAX_NAMES + 1):
            self.put("hello", "prod", f"V{i}", "x")
        with self.assertRaisesRegex(ConfigError, "at most"):
            self.env()

    def test_bytes_cap(self):
        for i in range(17):
            self.put("hello", "prod", f"V{i}", "x" * R.BOX_VALUE_MAX)
        with self.assertRaisesRegex(ConfigError, "bytes of values"):
            self.env()

    def test_bad_values(self):
        for v in ("", "x" * (R.BOX_VALUE_MAX + 1), "a\x1bb", "abc\n", "a\nb"):
            self.put("hello", "prod", "V", v)
            with self.assertRaises(ConfigError, msg=repr(v)):
                self.env()

    def test_a_value_is_kept_exactly(self):
        self.put("hello", "prod", "V", "  spaced pass  ")
        self.assertEqual(self.env(), {"V": "  spaced pass  "})

    def test_a_readable_file_is_refused(self):
        self.put("hello", "prod", "V").chmod(0o644)
        with self.assertRaisesRegex(ConfigError, "mode 0600"):
            self.env()

    def test_a_broken_store_is_never_empty(self):
        d = R.box_dir(self.platform, "hello", "prod")
        self.store("hello", "legacy")
        d.write_text("not a directory")            # the target's store is a file
        with self.assertRaisesRegex(ConfigError, "root-owned directory"):
            self.env()
        d.unlink()
        d.symlink_to(R.box_dir(self.platform, "hello", "legacy"))
        with self.assertRaisesRegex(ConfigError, "root-owned directory"):
            self.env()

    def test_a_linked_project_dir_is_refused(self):
        self.put("shop", "prod", "PAGE_PASSWORD")
        hello = R.secret_dir(self.platform, "hello")
        shutil.rmtree(hello, ignore_errors=True)
        hello.symlink_to(R.secret_dir(self.platform, "shop"))
        with self.assertRaisesRegex(ConfigError, "root-owned directory"):
            self.env()

    def test_an_open_directory_is_refused(self):
        self.put("hello", "prod", "V")
        R.box_dir(self.platform, "hello", "prod").chmod(0o755)
        with self.assertRaisesRegex(ConfigError, "mode 0700"):
            self.env()

    def test_a_symlink_is_refused(self):
        d = self.store("hello", "prod")
        (self.etc / "elsewhere").write_text("x")
        (d / "LINK").symlink_to(self.etc / "elsewhere")
        with self.assertRaisesRegex(ConfigError, "not a regular file"):
            self.env()

    def test_operator_secret_set_refuses_a_box_name(self):
        self.put("hello", "prod", "PAGE_PASSWORD")
        with mock.patch.object(R, "_root_dir", lambda d: d.mkdir(mode=0o700, exist_ok=True)):
            with self.assertRaisesRegex(ConfigError, "box env of prod"):
                R.secret_set(self.platform, "hello", "PAGE_PASSWORD", "operator")
        self.assertFalse((R.secret_dir(self.platform, "hello") / "PAGE_PASSWORD").exists())


class Recipients(Base):
    def test_single_component(self):
        self.put("hello", "prod", "PAGE_PASSWORD")
        p = self.reg["hello"]
        doc = recipe.compose_doc(self.platform, p, p.targets["prod"], app_toml("hello"),
                                 {"a": (IMAGE, SHA), "b": (IMAGE, SHA)})
        for s in ("slot-a", "slot-b"):
            self.assertEqual(doc["services"][s]["environment"]["PAGE_PASSWORD"], VALUE)

    def test_several_components_public_only(self):
        self.put("shop", "prod", "PAGE_PASSWORD")
        p = self.reg["shop"]
        imgs = {"web": IMAGE, "api": IMAGE}
        doc = recipe.compose_doc(self.platform, p, p.targets["prod"], app_toml("shop"),
                                 {"a": (imgs, SHA), "b": (imgs, SHA)}, with_secrets=False)
        a = doc["services"]
        self.assertEqual(a["slot-a-web"]["environment"]["PAGE_PASSWORD"], R.SECRET_PLACEHOLDER)
        for c in ("slot-a-api", "slot-a-worker"):
            self.assertNotIn("PAGE_PASSWORD", a[c]["environment"])

    def test_the_plan_sees_names_never_values(self):
        self.put("hello", "prod", "PAGE_PASSWORD")
        p = self.reg["hello"]
        eff = recipe.effective(self.platform, p, p.targets["prod"], app_toml("hello"))
        text = repr(eff)
        self.assertIn("PAGE_PASSWORD", text)
        self.assertNotIn(VALUE, text)

    def test_jobs_get_none(self):
        # Jobs build their env from runtime.environment / component_environment, which never
        # read the box store.
        self.put("hello", "prod", "PAGE_PASSWORD")
        p = self.reg["hello"]
        env = R.environment(self.platform, p, p.targets["prod"], SHA, "job", True,
                            app_toml("hello"))
        self.assertNotIn("PAGE_PASSWORD", env)


class Redaction(Base):
    def test_never_in_the_global_redactor(self):
        self.put("hello", "prod", "PAGE_PASSWORD")
        with mock.patch.object(cfg, "_SECRETS", None):
            self.assertEqual(cfg.redact(f"x {VALUE} y", self.platform.secrets_dir),
                             f"x {VALUE} y")

    def test_the_targets_own_output(self):
        self.put("hello", "prod", "PAGE_PASSWORD")
        own = R.box_needles(self.platform, "hello", "prod")
        with mock.patch.object(cfg, "_SECRETS", []):
            self.assertEqual(L.gate(f"x {VALUE} y", (), own), f"x {cfg.REDACTED} y")
        self.assertEqual(R.box_needles(self.platform, "hello", "legacy"), [])

    def test_retired_values_redact_for_a_while(self):
        r = self.store("hello", "prod").parent / cfg.RETIRED
        r.mkdir(mode=0o700)
        for f, v in ((f"prod.OLD.{int(time.time())}.abcd", "retired-box-value-1"),
                     (f"prod.OLDER.{int(time.time()) - 40 * 86400}.abcd", "ancient-box-value"),
                     (f"legacy.OTHER.{int(time.time())}.abcd", "other-target-value")):
            (r / f).write_text(v)
            (r / f).chmod(0o600)
        own = R.box_needles(self.platform, "hello", "prod")
        self.assertIn("retired-box-value-1", own)
        self.assertNotIn("ancient-box-value", own)
        self.assertNotIn("other-target-value", own)

    def test_snapshot_needles_include_the_target(self):
        self.put("hello", "prod", "PAGE_PASSWORD")
        out, _canary, _fp = snapprep.needle_set(self.platform, "hello", [], "prod")
        self.assertIn(VALUE.encode(), out)
        out, _canary, _fp = snapprep.needle_set(self.platform, "hello", [], "legacy")
        self.assertNotIn(VALUE.encode(), out)


if __name__ == "__main__":
    unittest.main()
