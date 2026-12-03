"""Crash tests: kill huta after every step of a release, recover, check what's left.

Each scenario sets a target up (usually one clean release r1, live), applies its faults, then
releases r2. A clean run of r2 gives the list of steps. For every step k, a fresh host runs r2
in a child that dies right after step k; then:

- test_crash_after_every_step: reconcile runs, the invariants must hold, a second reconcile
  changes nothing, and after a reboot plus reconcile they still hold;
- test_reconcile_crashes_too: reconcile itself dies after each of its own steps, and a final
  reconcile must still reach the invariants.

Invariants (check):
- no release is left running or approved; r2 ends in an outcome the scenario allows;
- no phase file and no pending edge journal is left;
- the vhost on disk and the config Caddy loaded agree;
- if something is live, the routed slot runs it, every other slot is stopped, and restart
  policies match (routed: unless-stopped, others: no); if nothing is live, nothing runs;
- one-writer data: no two writers ever ran at once; if r2 is live its writes are there; if
  not, its writes are gone and every write from before r2 is still there.
"""

import json
import os
import unittest
from pathlib import Path

from tests._util import app_toml
from tests.fakehost import CRASH_EXIT, FakeHost

from huta import edge, recipe
from huta import store as S

SHA1 = "1" * 40
SHA2 = "2" * 40
LIVE, NA, RB, NH = S.LIVE, S.NOTHING_ACTIVATED, S.ROLLED_BACK, S.NEEDS_HUMAN


def shard(steps):
    """(k, step) pairs this run covers. tests/run.py splits the step loops over several workers
    with HUTA_CRASH_SHARD="i/n" (steps with k % n == i); unset, every step runs."""
    i, _, n = os.environ.get("HUTA_CRASH_SHARD", "0/1").partition("/")
    return [(k, s) for k, s in enumerate(steps, 1) if k % int(n) == int(i)]


class Scenario:
    project_name = target_name = ""
    first_release = False          # no r1: r2 is the target's first release
    adopt_file = ""                # a hand-written vhost r2 replaces (first release only)
    one_writer = False
    faults: dict = {}
    schema_r1 = schema_r2 = None   # migration scenarios: the schema each release declares
    migrate_r2 = False
    online = False                 # r2 migrates online (r1 runs on both schemas; never restores)
    check_r2 = True                # with online: the repo's [migrate] check exists
    monitored = False              # the target reports errors, the repo asks for SENTRY_DSN
    hosts_r1 = hosts_r2 = None     # the registry's hosts for r1, then for r2 (hosts[0] changes)

    def app(self):
        """The manifest both releases use (scenarios with several components shape it)."""
        app = app_toml(self.project_name)
        if self.monitored:
            app["monitor"] = {"env": ["sentry"]}
        return app
    clean: str = LIVE              # r2's outcome without a crash
    allowed: set = {LIVE, NA}      # r2's outcomes after a crash and reconcile

    # -------------------------------------------------------- setup

    def setup_host(self):
        host = FakeHost()
        project = host.registry[self.project_name]
        t = project.targets[self.target_name]
        if self.monitored:
            import dataclasses
            from huta import runtime
            host.platform = dataclasses.replace(host.platform, monitoring={
                "prefix": "huta", "healthchecks": None, "matomo": None,
                "bugsink": {"dsn_host": "bugs.example.org", "team": "0" * 8 + "-0000-0000-0000-" + "0" * 12}})
            t = dataclasses.replace(t, monitor={"errors": True},
                                    monitor_egress=["bugs.example.org:443"])
            project.targets[t.name] = t
            d = runtime.secret_dir(host.platform, project.name)
            d.mkdir(parents=True, exist_ok=True)
            (d / "HUTA_SENTRY_DSN_PROD").write_text("https://k@bugs.example.org/1\n")
        import dataclasses as _dc
        if self.hosts_r1:
            t = _dc.replace(t, hosts=list(self.hosts_r1))
            project.targets[t.name] = t
        app = self.app()
        r1 = None
        if self.adopt_file:
            (host.platform.caddy_sites / self.adopt_file).write_text(
                f"{t.hosts[0]} {{\n\treverse_proxy 127.0.0.1:9999\n}}\n")
            host._reload_caddy()
        if not self.first_release:
            a1 = versioned(app, self.schema_r1)
            if self.online:
                a1["state"]["runs_on"] = [self.schema_r1, self.schema_r2]
            r1 = host.plan(project, t, a1, SHA1)
            self.assertEqual(host.release(project, t, r1), LIVE, "setup: r1 did not go live")
        if self.hosts_r2:
            t = _dc.replace(t, hosts=list(self.hosts_r2))
            project.targets[t.name] = t
        if self.faults:
            host.fault(**self.faults)
        a2 = versioned(app, self.schema_r2, self.migrate_r2)
        if self.online:
            a2["migrate"]["online"] = True
            if self.check_r2:
                a2["migrate"]["check"] = ["python", "/app/app.py", "schema"]
        r2 = host.plan(project, t, a2, SHA2)
        self.ops_before_r2 = len(host.ops())
        self.schema_before = host.schema(t)
        before = list(host.data_state(t)["writes"])
        return host, project, t, r1, r2, before

    def clean_steps(self):
        host, project, t, r1, r2, _ = self.setup_host()
        try:
            base = len(host.ops())
            return host.release(project, t, r2), host.ops()[base:]
        finally:
            host.close()

    # -------------------------------------------------------- invariants

    def check(self, host, project, t, r1, r2, before, where):
        st = host.store()
        try:
            rows = {r["id"]: r for r in st.db.execute("SELECT * FROM releases")}
            live = st.live(project.name, t.name)
        finally:
            st.db.close()
        stuck = [i for i, r in rows.items() if r["state"] in (S.RUNNING, S.APPROVED)]
        self.assertFalse(stuck, f"{where}: release(s) {stuck} left running/approved")
        self.assertIn(rows[r2]["state"], self.allowed, f"{where}: r2 ended {rows[r2]['state']}")
        self.assertIsNone(recipe._phase_get(host.platform, t), f"{where}: phase file left")
        pending = list((host.platform.state_dir / "edge").glob("*.pending"))
        self.assertFalse(pending, f"{where}: edge journal left pending: {pending}")
        self.assertEqual(host.disk_routes(), host.loaded_routes(),
                         f"{where}: vhost files on disk and the config Caddy loaded disagree")
        disk = edge.routed_port(host.platform, t)
        running = host.running(t)
        if live:
            routed = dict(zip(t.slots, recipe.SLOTS)).get(disk)
            self.assertEqual(routed, live["slot"], f"{where}: vhost and live pointer disagree")
            self.assertEqual(running, {routed: rows[live["release_id"]]["sha"]},
                             f"{where}: running {running}, routed {routed}")
            live_sha = rows[live["release_id"]]["sha"]
            for c in host.containers(t):
                slot, comp = c["labels"]["run.huta.slot"], c["labels"].get("run.huta.component", "")
                want = "unless-stopped" if slot == routed else "no"
                self.assertEqual(c["restart"], want, f"{where}: slot {slot} {comp} restart policy")
                if slot == routed:
                    self.assertTrue(c["running"], f"{where}: routed {comp} not running")
                    self.assertEqual(c["labels"]["run.huta.sha"], live_sha, f"{where}: {comp} sha")
                else:
                    self.assertFalse(c["running"], f"{where}: unrouted slot {slot} {comp} runs")
            if json.loads(rows[live["release_id"]]["app_toml"])["components"].keys() - {""}:
                app_live = json.loads(rows[live["release_id"]]["app_toml"])
                have = {c["labels"].get("run.huta.component") for c in host.containers(t)
                        if c["labels"]["run.huta.slot"] == routed}
                if len(app_live["components"]) > 1:
                    self.assertEqual(have, set(app_live["components"]),
                                     f"{where}: routed slot lacks components")
        else:
            self.assertEqual(running, {}, f"{where}: nothing is live but {running} runs")
            if self.adopt_file:
                self.assertTrue((host.platform.caddy_sites / self.adopt_file).exists(),
                                f"{where}: the adopted site's own file is gone")
        self.assertEqual(host._load("docker").get("worker_overlaps", []), [],
                         f"{where}: two copies of a worker ran at once")
        deploys = host._load("cf")["deploys"]
        keys = [(x["name"], x["sha"], x["content"]) for x in deploys]
        self.assertEqual(len(keys), len(set(keys)), f"{where}: the same files published twice")
        if live and live["release_id"] == r2 and rows[r2]["state"] == LIVE:
            app2 = json.loads(rows[r2]["app_toml"])
            for name in app2.get("external") or {}:
                st = host.store()
                try:
                    rec = st.db.execute("SELECT 1 FROM external_deploys WHERE release_id=? AND"
                                        " name=?", (r2, name)).fetchone()
                finally:
                    st.db.close()
                self.assertTrue(rec, f"{where}: r2 is live but {name} was never published")
        if self.one_writer:
            ds = host.data_state(t)
            self.assertEqual(ds["overlaps"], [], f"{where}: two writers ran at once")
            if live and live["release_id"] == r2:
                self.assertIn(SHA2, ds["writes"], f"{where}: r2 is live but its writes are gone")
            else:
                self.assertFalse([w for w in ds["writes"] if SHA2 in w],
                                 f"{where}: r2's writes (or its migration's) survived")
                self.assertEqual(ds["writes"][:len(before)], before,
                                 f"{where}: writes from before r2 were lost")
        if self.schema_r2 is not None:
            if live and live["release_id"] == r2:
                self.assertEqual(host.schema(t), self.schema_r2, f"{where}: recorded schema")
            elif self.online:
                # Online never restores: the schema is wherever the migration left it, and the
                # record agrees with what the data reports (unless a human must look).
                if rows[r2]["state"] != NH:
                    self.assertEqual(host.schema(t), host.data_state(t).get("schema", self.schema_before),
                                     f"{where}: recorded schema vs the data")
            else:
                self.assertEqual(host.schema(t), self.schema_before, f"{where}: recorded schema")
        if self.online:
            self.assertNotIn("data restore", host.ops()[self.ops_before_r2:],
                             f"{where}: an online migration was restored")
        return live

    def snapshot(self, host):
        st = host.store()
        try:
            db = ([tuple(r) for r in st.db.execute(
                "SELECT id, state, slot FROM releases ORDER BY id")],
                [tuple(r) for r in st.db.execute("SELECT * FROM live")])
        finally:
            st.db.close()
        files = {str(p.relative_to(host.root)): p.read_text()
                 for d in ("sites", "state/phases", "state/edge") if (host.root / d).exists()
                 for p in sorted((host.root / d).rglob("*")) if p.is_file()
                 and not p.name.endswith(".lock")}
        return (json.dumps(host._load("docker"), sort_keys=True),
                json.dumps(host._load("caddy"), sort_keys=True),
                json.dumps(host._load("data"), sort_keys=True), db, files)

    def recover_and_check(self, host, project, t, r1, r2, before, where):
        host.reconcile(project, t)
        self.check(host, project, t, r1, r2, before, where)
        snap = self.snapshot(host)
        host.reconcile(project, t)
        self.assertEqual(snap, self.snapshot(host), f"{where}: a second reconcile changed state")
        host.reboot()
        host.reconcile(project, t)
        self.check(host, project, t, r1, r2, before, f"{where}, after a reboot")

    # -------------------------------------------------------- tests

    def test_clean_release(self):
        out, steps = self.clean_steps()
        self.assertTrue(steps, "the release took no steps")
        self.assertEqual(out, self.clean, steps)

    def test_crash_after_every_step(self):
        _out, steps = self.clean_steps()
        for k, step in shard(steps):
            where = f"crash after step {k} ({step})"
            with self.subTest(step=where):
                host, project, t, r1, r2, before = self.setup_host()
                try:
                    base = len(host.ops())
                    code, err = host.in_child(lambda: host.release(project, t, r2), base + k)
                    self.assertEqual(code, CRASH_EXIT, f"{where}: child ended early\n{err}")
                    self.recover_and_check(host, project, t, r1, r2, before, where)
                finally:
                    host.close()

    def test_reconcile_crashes_too(self):
        _out, steps = self.clean_steps()
        for k, step in shard(steps):
            j = 1
            while True:
                where = f"crash after step {k} ({step}), then reconcile dies after its step {j}"
                host, project, t, r1, r2, before = self.setup_host()
                try:
                    base = len(host.ops())
                    code, err = host.in_child(lambda: host.release(project, t, r2), base + k)
                    self.assertEqual(code, CRASH_EXIT, f"{where}: child ended early\n{err}")
                    base = len(host.ops())
                    code, err = host.in_child(lambda: host.reconcile(project, t), base + j)
                    if code != CRASH_EXIT:
                        # Reconcile ended before step j, so all of its steps are covered. If it
                        # failed instead, test_crash_after_every_step reports why.
                        break
                    with self.subTest(step=where):
                        self.recover_and_check(host, project, t, r1, r2, before, where)
                finally:
                    host.close()
                j += 1


def versioned(app, schema, migrate=False):
    """The manifest with [state] schema (and a [migrate]) as a release declares them."""
    if schema is None:
        return app
    app = json.loads(json.dumps(app))
    app["state"] = {**app["state"], "schema": schema, "runs_on": [schema]}
    app.pop("migrate", None)
    if migrate:
        app["migrate"] = {"image": "web", "cmd": ["python", "/app/app.py", "migrate"],
                          "timeout": "5m", "timeout_s": 300}
    return app


# ------------------------------------------------------------ scenarios


class StatelessRelease(Scenario, unittest.TestCase):
    """Both slots run during the swap; the vhost switch is the only cut-over."""
    project_name, target_name = "hello", "prod"


class FirstHostChanges(Scenario, unittest.TestCase):
    """The registry drops the apex between r1 and r2: r2's switch writes the vhost under its new
    first host and removes the old file in the same transaction; a crash anywhere leaves one."""
    project_name, target_name = "hello", "prod"
    hosts_r1 = ("hello.example.org", "www.hello.example.org")
    hosts_r2 = ("www.hello.example.org",)


class MonitoredRelease(Scenario, unittest.TestCase):
    """A release that gets SENTRY_DSN and the Bugsink host in its egress
    (docs/PLAN-monitoring.md milestone 2): recovery is as for any release."""
    project_name, target_name = "notes", "prod"
    monitored = True


class StatelessFirstRelease(Scenario, unittest.TestCase):
    project_name, target_name = "hello", "prod"
    first_release = True


class StatelessPublicFail(Scenario, unittest.TestCase):
    """Public checks fail after the switch: the vhost goes back to the old slot."""
    project_name, target_name = "hello", "prod"
    faults = {"public_fail": True}
    clean, allowed = RB, {NA, RB}


class PublicFailNoCert(Scenario, unittest.TestCase):
    """As StatelessPublicFail, but when reconcile finishes the checks the newest certificate
    pair is unusable (the vhost still names a working one). The revert must not depend on it."""
    project_name, target_name = "hello", "prod"
    faults = {"public_fail": True, "no_cert": True}
    clean, allowed = RB, {NA, RB, NH}


class PublicFailNoCloudflare(Scenario, unittest.TestCase):
    """As StatelessPublicFail, but Cloudflare can't be reached while reconcile recovers."""
    project_name, target_name = "hello", "prod"
    faults = {"public_fail": True, "no_cf": True}
    clean, allowed = RB, {NA, RB, NH}


class PublicFailOldPhase(Scenario, unittest.TestCase):
    """A phase file from an older huta (no saved vhost) when reconcile must revert: it points
    the installed vhost back at the old slot, still without a certificate check or Cloudflare."""
    project_name, target_name = "hello", "prod"
    faults = {"public_fail": True, "old_phase": True, "no_cert": True, "no_cf": True}
    clean, allowed = RB, {NA, RB, NH}


class StatelessSwitchRefused(Scenario, unittest.TestCase):
    """Caddy refuses the new config: nothing changes."""
    project_name, target_name = "hello", "prod"
    faults = {"caddy_invalid": 19101}      # slot b, where r2 starts
    clean, allowed = NA, {NA}


class FirstReleasePublicFail(Scenario, unittest.TestCase):
    """A first release whose public checks fail: nothing to go back to, a human decides."""
    project_name, target_name = "hello", "prod"
    first_release = True
    faults = {"public_fail": True}
    clean, allowed = NH, {NA, NH}


class AdoptionRelease(Scenario, unittest.TestCase):
    """The first release replaces a hand-written vhost serving the same host."""
    project_name, target_name = "hello", "legacy"
    first_release, adopt_file = True, "legacy-site.caddy"


class AdoptionPublicFail(Scenario, unittest.TestCase):
    """The adopted site's own file comes back when the first release fails its checks."""
    project_name, target_name = "hello", "legacy"
    first_release, adopt_file = True, "legacy-site.caddy"
    faults = {"public_fail": True}
    clean, allowed = RB, {NA, RB}


class OneWriterRelease(Scenario, unittest.TestCase):
    """Data without concurrent: stop old → copy → start new → checks → switch."""
    project_name, target_name = "notes", "staging"
    one_writer = True


class OneWriterUnhealthy(Scenario, unittest.TestCase):
    """The new slot never gets healthy: the copy is restored and the old slot comes back."""
    project_name, target_name = "notes", "staging"
    one_writer = True
    faults = {"unhealthy": SHA2}
    clean, allowed = NA, {NA}


class OneWriterPublicFail(Scenario, unittest.TestCase):
    """Public checks fail after a one-writer switch: no automatic way back (the new release
    has written the data); a human decides."""
    project_name, target_name = "notes", "staging"
    one_writer = True
    faults = {"public_fail": True}
    clean, allowed = NH, {NA, NH}


class ConcurrentData(Scenario, unittest.TestCase):
    """Data that both the repo and the host allow two releases on (overlapping slots)."""
    project_name, target_name = "notes", "prod"


if __name__ == "__main__":
    unittest.main()


class MigrateRelease(Scenario, unittest.TestCase):
    """Exclusive migration on a one-writer target: stop → copy → pin → migrate → start → switch."""
    project_name, target_name = "notes", "staging"
    one_writer = True
    schema_r1, schema_r2, migrate_r2 = 1, 2, True


class MigrateOnConcurrentData(Scenario, unittest.TestCase):
    """A target whose releases may overlap still migrates exclusive: the old slot stops first."""
    project_name, target_name = "notes", "prod"
    one_writer = True
    schema_r1, schema_r2, migrate_r2 = 1, 2, True


class MigrateFails(Scenario, unittest.TestCase):
    """The migration exits non-zero: the copy goes back, the schema stays, the old slot runs."""
    project_name, target_name = "notes", "staging"
    one_writer = True
    schema_r1, schema_r2, migrate_r2 = 1, 2, True
    faults = {"migrate_fail": True}
    clean, allowed = NA, {NA}


class MigrateUnhealthy(Scenario, unittest.TestCase):
    """The migration works, the new code never gets healthy: undone, nothing lost."""
    project_name, target_name = "notes", "staging"
    one_writer = True
    schema_r1, schema_r2, migrate_r2 = 1, 2, True
    faults = {"unhealthy": SHA2}
    clean, allowed = NA, {NA}


class MigratePublicFail(Scenario, unittest.TestCase):
    """Migrated and switched, public checks fail: the new code keeps serving; a human decides."""
    project_name, target_name = "notes", "staging"
    one_writer = True
    schema_r1, schema_r2, migrate_r2 = 1, 2, True
    faults = {"public_fail": True}
    clean, allowed = NH, {NA, NH}


class MigrateFirstRelease(Scenario, unittest.TestCase):
    """A first release that migrates fresh data: copied first, undone the same way."""
    project_name, target_name = "notes", "staging"
    first_release = True
    one_writer = True
    schema_r2, migrate_r2 = 1, True


def stateless(app):
    """The shop manifest without data: its slots may overlap (workers still hand over)."""
    app = json.loads(json.dumps(app))
    app["state"] = {"kind": "none"}
    for c in app["components"].values():
        c.pop("data", None)
    return app


class SeveralOneWriter(Scenario, unittest.TestCase):
    """web + api + worker on data: the whole old slot stops, the new one starts (workers after
    the switch)."""
    project_name, target_name = "shop", "prod"
    one_writer = True


class SeveralConcurrent(Scenario, unittest.TestCase):
    """web + api + worker without data: slots overlap; the old worker stops before the new one
    starts, after the switch."""
    project_name, target_name = "shop", "live"

    def app(self):
        return stateless(app_toml("shop"))


class SeveralWorkerDies(Scenario, unittest.TestCase):
    """The new worker exits in its liveness window: back to the old slot and its worker."""
    project_name, target_name = "shop", "live"
    faults = {"worker_dies": True}
    # A dying worker must never leave the release recorded live (codex, v2 code review).
    clean, allowed = RB, {NA, RB, NH}

    def app(self):
        return stateless(app_toml("shop"))


class SeveralFromOne(Scenario, unittest.TestCase):
    """A target moving from one component to several: r1 is web only, r2 adds an api and a
    worker."""
    project_name, target_name = "shop", "live"

    def setup_host(self):
        self._r = 0
        return super().setup_host()

    def app(self):
        self._r = getattr(self, "_r", 0) + 1
        full = stateless(app_toml("shop"))
        if self._r == 1:
            web = dict(full["components"]["web"])
            web.pop("public", None)
            return {**full, "order": ["web"], "components": {"web": web},
                    "images": {"web": full["images"]["web"]}}
        return full


class PgMigrate(Scenario, unittest.TestCase):
    """A target on its own Postgres: the migration dumps and pins, runs on the database's own
    network, and any failure restores the dump."""
    project_name, target_name = "ledger", "prod"
    one_writer = True
    schema_r1, schema_r2, migrate_r2 = 1, 2, True


class PgMigrateFails(Scenario, unittest.TestCase):
    project_name, target_name = "ledger", "prod"
    one_writer = True
    schema_r1, schema_r2, migrate_r2 = 1, 2, True
    faults = {"migrate_fail": True}
    clean, allowed = NA, {NA}


class PgRelease(Scenario, unittest.TestCase):
    """No migration: both slots use the database at once (Postgres handles concurrent clients)."""
    project_name, target_name = "ledger", "prod"
    schema_r1, schema_r2 = 1, 1


class Publish(Scenario, unittest.TestCase):
    """A release that publishes a Pages site and a Worker after its switch."""
    project_name, target_name = "site", "prod"


class PublishFails(Scenario, unittest.TestCase):
    """Publishing fails: the host target stays live, the release is needs-human."""
    project_name, target_name = "site", "prod"
    faults = {"publish_fail": True}

    def setup_host(self):
        # r1 publishes fine; the fault applies to r2 only (the base class sets faults after r1).
        return super().setup_host()
    clean, allowed = NH, {NA, NH}


class OnlineMigrate(Scenario, unittest.TestCase):
    """Online: the old release keeps serving while the migration runs; nothing is restored."""
    project_name, target_name = "notes", "prod"
    schema_r1, schema_r2, migrate_r2, online = 1, 2, True, True
    allowed = {LIVE, NA, NH}


class OnlineMigrateFails(Scenario, unittest.TestCase):
    """The online migration fails: needs-human, the old release still serves, no restore."""
    project_name, target_name = "notes", "prod"
    schema_r1, schema_r2, migrate_r2, online = 1, 2, True, True
    faults = {"migrate_fail": True}
    clean, allowed = NH, {NA, NH}


class OnlineNoCheck(Scenario, unittest.TestCase):
    """Online without a check: a crash mid-migration can't be resolved, so a human decides."""
    project_name, target_name = "notes", "prod"
    schema_r1, schema_r2, migrate_r2, online, check_r2 = 1, 2, True, True, False
    allowed = {LIVE, NA, NH}


class PhaseRecords(unittest.TestCase):
    """A phase record reconcile can't resolve is kept and reported, never cleared."""

    def run_with_phase(self, text):
        host = FakeHost()
        try:
            project = host.registry["hello"]
            t = project.targets["prod"]
            r1 = host.plan(project, t, app_toml("hello"), SHA1)
            self.assertEqual(host.release(project, t, r1), LIVE)
            f = recipe._phase_file(host.platform, t)
            f.write_text(text)
            with self.assertRaisesRegex(recipe.RecipeError, "needs a human"):
                host.reconcile(project, t)
            self.assertEqual(f.read_text(), text, "the phase file was changed")
            st = host.store()
            try:
                ev = st.db.execute("SELECT msg FROM events WHERE kind='needs-human'").fetchall()
            finally:
                st.db.close()
            self.assertTrue(ev, "no needs-human event recorded")
        finally:
            host.close()

    def test_unreadable(self):
        self.run_with_phase("{not json")

    def test_unknown_stage(self):
        self.run_with_phase(json.dumps({"v": 2, "rid": "x", "stage": "teleporting", "idle": "b"}))

    def test_newer_version(self):
        self.run_with_phase(json.dumps({"v": 99, "rid": "x", "stage": "checks", "idle": "b"}))


class BoxEnvApply(unittest.TestCase):
    """Box env edits (docs/PLAN-box-env.md) go live with an approved release or not at all.
    The approval's apply is modelled step by step as cmd_approve runs it (claim, the approval,
    promote, the outcome, settle); the child dies after every file operation and every state
    change, then recovery (what reconcile records, then settle_due) must leave exactly the old
    store with the edits staged again, or, if the release went live, exactly the new store.
    test_settle_crashes_too kills the settling as well."""

    OLD = {"REPLACED": "old-replaced", "REMOVED": "old-removed", "KEPT": "old-kept"}
    EDITS = {"REPLACED": "new-replaced", "ADDED": "new-added", "REMOVED": None}
    NEW = {"REPLACED": "new-replaced", "ADDED": "new-added", "KEPT": "old-kept"}

    def setup(self):
        import dataclasses
        import shutil
        import tempfile
        from contextlib import ExitStack
        from pathlib import Path
        from unittest import mock
        from tests._util import IMAGE, SHA, etc_copy, load
        from huta import cli, runtime as R
        self.R, self.cli, self.mock = R, cli, mock
        tmp = Path(tempfile.mkdtemp(prefix="huta-test-boxcrash-"))
        etc = etc_copy()
        self.addCleanup(shutil.rmtree, tmp, True)
        self.addCleanup(shutil.rmtree, etc, True)
        platform, registry = load(etc)
        self.platform = dataclasses.replace(platform, secrets_dir=tmp / "secrets",
                                            state_dir=tmp / "state")
        self.project = registry["hello"]
        self.t = self.project.targets["prod"]
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(mock.patch.object(R, "_ROOT_UID", os.getuid()))
        stack.enter_context(mock.patch.object(
            R, "_root_dir", lambda d: d.mkdir(mode=0o700, exist_ok=True)))
        stack.enter_context(mock.patch.object(S, "assert_root_dir", lambda _p: None))
        stack.enter_context(mock.patch.object(cli, "say", lambda *_a, **_k: None))
        R.secret_dir(self.platform, "hello").mkdir(parents=True, mode=0o700)
        d = R._box_root_dirs(self.platform, "hello", "prod").parent
        for n, v in self.OLD.items():
            (d / n).write_text(v)
            (d / n).chmod(0o600)
        R.box_stage(self.platform, self.project, self.t, dict(self.EDITS))
        self.planned = R.box_staged(self.platform, "hello", "prod")
        st = S.Store(self.platform.state_dir)
        self.rid = st.new_release(project="hello", target="prod", sha=SHA, image_id=IMAGE,
                                  image_tag="huta/hello:test", app_toml="{}", plan={},
                                  plan_hash="h", built_by="test")
        st.db.close()

    def approve(self, outcome):
        R, st = self.R, S.Store(self.platform.state_dir)
        R.box_claim(self.platform, "hello", "prod", self.rid, self.planned)
        st.transition(self.rid, S.PLANNED, S.APPROVED)
        try:
            R.box_promote(self.platform, "hello", "prod", self.rid, [])
        except Exception:  # noqa: BLE001 — as cmd_approve: a failure is an outcome
            outcome = NA
        st.set_state(self.rid, outcome)
        self.cli._settle(self.platform, st, self.project, self.rid, outcome)

    def recover(self):
        st = S.Store(self.platform.state_dir)
        r = st.release(self.rid)
        if r["state"] in (S.APPROVED, S.RUNNING):      # reconcile: it never went live
            st.set_state(self.rid, NA)
        self.cli.settle_due(self.platform, st, self.project)

    def run_child(self, fn, crash_after):
        """fn() in a forked child that exits after its crash_after-th step; returns the steps
        it took (all of them when crash_after is None)."""
        count = self.platform.state_dir.parent / "steps"
        count.unlink(missing_ok=True)
        pid = os.fork()
        if pid == 0:
            n = [0]
            real = {k: getattr(os, k) for k in ("rename", "replace", "link", "unlink")}
            real_open, real_tr, real_set = os.open, S.Store.transition, S.Store.set_state

            def step():
                n[0] += 1
                if crash_after is not None and n[0] >= crash_after:
                    os._exit(CRASH_EXIT)

            def wrap(f):
                def g(*a, **k):
                    out = f(*a, **k)
                    step()
                    return out
                return g
            for k, f in real.items():
                setattr(os, k, wrap(f))
            os.open = lambda p, flags, *a, **k: (
                wrap(real_open) if flags & os.O_CREAT and "steps" not in str(p)
                and ".db" not in str(p) else real_open)(p, flags, *a, **k)
            S.Store.transition = wrap(real_tr)
            S.Store.set_state = wrap(real_set)
            code = 0
            try:
                fn()
            except BaseException:  # noqa: BLE001
                import traceback
                traceback.print_exc()
                code = 1
            real_open_ = real_open(str(count), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            os.write(real_open_, str(n[0]).encode())
            os.close(real_open_)
            os._exit(code)
        _, status = os.waitpid(pid, 0)
        code = os.waitstatus_to_exitcode(status)
        self.assertIn(code, (0, CRASH_EXIT))
        return int(count.read_text()) if code == 0 else None

    def check(self, outcome_live):
        R = self.R
        self.assertEqual(R.box_pending_journal(self.platform, "hello"), set(), "journal left")
        env = R.box_env(self.platform, self.project, self.t)
        st = S.Store(self.platform.state_dir)
        state = st.release(self.rid)["state"]
        st.db.close()
        if state == LIVE:
            self.assertTrue(outcome_live)
            self.assertEqual(env, self.NEW)
            self.assertEqual(R.box_staged(self.platform, "hello", "prod"), {})
        else:
            self.assertEqual(env, self.OLD)
            self.assertEqual(R.box_edits(self.platform, self.project, self.t), self.EDITS)

    def steps(self, outcome):
        self.setup()
        n = self.run_child(lambda: self.approve(outcome), None)
        self.check(outcome == LIVE)
        self.doCleanups()
        return n

    def test_crash_after_every_step(self):
        for outcome in (LIVE, NA):
            n = self.steps(outcome)
            self.assertGreater(n, 5)
            for k, _ in shard(range(n)):
                with self.subTest(outcome=outcome, k=k):
                    self.setup()
                    self.run_child(lambda: self.approve(outcome), k)
                    self.recover()
                    self.check(outcome == LIVE)
                    self.recover()                       # a second recovery changes nothing
                    self.check(outcome == LIVE)
                    self.doCleanups()

    def test_settle_crashes_too(self):
        for outcome in (LIVE, NA):
            n = self.steps(outcome)
            for k, _ in shard(range(n)):
                self.setup()
                self.run_child(lambda: self.approve(outcome), k)
                m = self.run_child(self.recover, None)
                self.doCleanups()
                for j in range(1, (m or 0) + 1):
                    with self.subTest(outcome=outcome, k=k, j=j):
                        self.setup()
                        self.run_child(lambda: self.approve(outcome), k)
                        self.run_child(self.recover, j)
                        self.recover()
                        self.check(outcome == LIVE)
                        self.doCleanups()


class DataDeleteCrash(unittest.TestCase):
    """An approved delete outside the cleanable directories (docs/PLAN-data-files.md, D3),
    killed after every durable step of its unit: the phase records, each container stopped,
    each copy aside, the copied list, each unlink, the slot started, the plan's outcome. Then
    reconcile (twice), and the invariants: the plan is never left approved, no phase is left,
    the routed slot runs, no file is gone from the volume without its undo copy, a failed plan
    has deleted nothing and kept no copy; and `huta data undo` then gives back every file.
    UndoCrash kills `huta data undo` the same way."""

    def fixture(self):
        from contextlib import ExitStack
        from unittest import mock
        from huta import datafs as F, dataop as DO
        from tests.test_data_rm import Fixture
        stack = ExitStack()
        f = Fixture(stack, inline_children=True)
        host = f.h

        def wrap(obj, name, label):
            real = getattr(obj, name)

            def g(*a, **k):
                out = real(*a, **k)
                host._op(label(a, out) if callable(label) else label)
                return out
            stack.enter_context(mock.patch.object(obj, name, g))
        wrap(F, "_copy_one", lambda a, out: f"copy {a[2]['p']}: {out}")
        wrap(F, "_unlink_one", lambda a, out: f"unlink {a[3]['p']}: {out}")
        wrap(F, "_put_one", lambda a, out: f"put back {a[2]['p']}: {out}")
        wrap(DO, "_write_new", lambda a, out: f"wrote {Path(a[0]).name}")
        wrap(DO, "_make_undo", "undo dir made")
        wrap(S.Store, "plan_transition", lambda a, out: f"plan {a[3]}")
        return stack, f

    def planned(self):
        stack, f = self.fixture()
        before = f.contents()
        pid = f.plan()
        f.approve(pid)
        return stack, f, pid, before

    def run_op(self, f, pid):
        from huta import dataop as DO
        st = f.h.store()
        try:
            DO.run_op(f.h.platform, f.registry, st, pid, lambda _m: None)
        finally:
            st.db.close()

    def undo(self, f, pid):
        from huta import dataop as DO
        st = f.h.store()
        try:
            DO.undo(f.h.platform, f.registry, st, pid, lambda _m: None)
        finally:
            st.db.close()

    def state(self, f, pid):
        st = f.h.store()
        try:
            return st.plan_row(pid)["state"]
        finally:
            st.db.close()

    def check(self, f, pid, before, where):
        from huta import dataop as DO
        state = self.state(f, pid)
        self.assertIn(state, ("applied", "failed", NH), f"{where}: plan left {state}")
        self.assertIsNone(recipe._phase_get(f.h.platform, f.t), f"{where}: phase file left")
        self.assertEqual(f.h.running(f.t), {"a": SHA1}, f"{where}: the routed slot")
        for c in f.h.containers(f.t):
            want = "unless-stopped" if c["labels"]["run.huta.slot"] == "a" else "no"
            self.assertEqual(c["restart"], want, f"{where}: restart policy")
        undo = DO.undo_dir(f.h.platform, "notes", "prod", pid) / "files"
        now = f.contents()
        for rel, content in before.items():
            if now.get(rel) == content:
                continue
            p = undo / rel
            got = ("-> " + os.readlink(p)) if p.is_symlink() else (
                p.read_bytes() if p.is_file() else None)
            self.assertEqual(got, content, f"{where}: {rel} deleted without its undo copy")
        if state == "failed":
            self.assertEqual(now, before, f"{where}: a failed delete removed something")
            self.assertFalse(undo.parent.exists(), f"{where}: a failed delete kept its copy")
        if state == "applied":
            self.assertEqual(now, {}, f"{where}: applied but files are left")

    def clean_steps(self, fn):
        stack, f, pid, before = self.planned()
        try:
            base = len(f.h.ops())
            fn(f, pid)
            return f.h.ops()[base:]
        finally:
            stack.close()

    def test_clean_run(self):
        steps = self.clean_steps(self.run_op)
        self.assertTrue(any(s.startswith("copy ") for s in steps), steps)
        self.assertTrue(any(s.startswith("unlink ") for s in steps), steps)
        self.assertEqual(steps[-2:], ["plan applied", "phase cleared"], steps)

    def test_crash_after_every_step(self):
        steps = self.clean_steps(self.run_op)
        for k, step in shard(steps):
            where = f"crash after step {k} ({step})"
            with self.subTest(step=where):
                stack, f, pid, before = self.planned()
                try:
                    base = len(f.h.ops())
                    code, err = f.h.in_child(lambda: self.run_op(f, pid), base + k)
                    self.assertEqual(code, CRASH_EXIT, f"{where}: child ended early\n{err}")
                    f.h.reconcile(f.project, f.t)
                    self.check(f, pid, before, where)
                    state = self.state(f, pid)
                    f.h.reconcile(f.project, f.t)
                    self.assertEqual(self.state(f, pid), state, f"{where}: second reconcile")
                    self.check(f, pid, before, f"{where}, reconciled twice")
                    if state in ("applied", NH):
                        self.undo(f, pid)
                        self.assertEqual(f.contents(), before, f"{where}: undo")
                        self.assertEqual(f.h.running(f.t), {"a": SHA1}, f"{where}: after undo")
                finally:
                    stack.close()

    def deleted_then(self, fn):
        def go(f, pid):
            self.run_op(f, pid)
            fn(f, pid)
        return go

    def test_undo_crash_after_every_step(self):
        steps = self.clean_steps(self.deleted_then(lambda f, pid: None))
        n_run = len(steps)
        steps = self.clean_steps(self.deleted_then(self.undo))[n_run:]
        self.assertTrue(any(s.startswith("put back ") for s in steps), steps)
        for k, step in shard(steps):
            where = f"undo: crash after step {k} ({step})"
            with self.subTest(step=where):
                stack, f, pid, before = self.planned()
                try:
                    self.run_op(f, pid)
                    base = len(f.h.ops())
                    code, err = f.h.in_child(lambda: self.undo(f, pid), base + k)
                    self.assertEqual(code, CRASH_EXIT, f"{where}: child ended early\n{err}")
                    f.h.reconcile(f.project, f.t)
                    self.assertIsNone(recipe._phase_get(f.h.platform, f.t), f"{where}: phase")
                    self.assertEqual(f.h.running(f.t), {"a": SHA1}, f"{where}: routed slot")
                    self.assertEqual(self.state(f, pid), "applied", where)
                    self.undo(f, pid)                       # run again: it skips what is back
                    self.assertEqual(f.contents(), before, f"{where}: undo again")
                finally:
                    stack.close()


class DataGrowCrash(unittest.TestCase):
    """An approved `huta data grow` (docs/PLAN-data-grow.md, R2), killed after every durable
    step: the plan approved, the grow file written, the image truncated, losetup -c, resize2fs,
    the plan applied. Then the monitor tick's sweep (or reconcile), and the invariants: the plan
    is never left approved, it is applied, the image, the loop device and the filesystem all
    have the approved size, the grow file records it, the site never stopped; a second sweep
    and reconcile change nothing. The sweep and reconcile never grow inline: they start the
    plan's recovery unit (huta data run-op), run here after them; the unit is crashed after each
    of its own steps too, and the next sweep's unit finishes it."""

    def fixture(self):
        from contextlib import ExitStack
        from unittest import mock
        from tests.test_data_grow import GrowFixture
        stack = ExitStack()
        f = GrowFixture(stack)
        host = f.h
        real = S.Store.plan_transition

        def g(st, pid, frm, to, msg=""):
            real(st, pid, frm, to, msg)
            host._op(f"plan {to}")
        stack.enter_context(mock.patch.object(S.Store, "plan_transition", g))
        return stack, f

    def planned(self):
        stack, f = self.fixture()
        pid = f.grow("12g")["plan"]
        return stack, f, pid

    def approve(self, f, pid):
        from huta import cli
        st = f.h.store()
        try:
            cli._approve_plan(f.h.platform, f.registry, st, pid, "on the host")
        finally:
            st.db.close()

    def sweep(self, f):
        from huta import datagrow as DG
        st = f.h.store()
        try:
            DG.sweep(f.h.platform, f.registry, st)
        finally:
            st.db.close()

    def state(self, f, pid):
        st = f.h.store()
        try:
            return st.plan_row(pid)["state"]
        finally:
            st.db.close()

    def check(self, f, pid, where):
        from huta import data as D
        self.assertEqual(self.state(f, pid), "applied", f"{where}: plan")
        self.assertEqual(f.img.stat().st_size, 12 << 30, f"{where}: image")
        self.assertEqual(f.loop.state(), {"dev": 12 << 30, "fs": 12 << 30}, f"{where}: loop")
        self.assertEqual(D.grown(f.h.platform, f.t)["bytes"], 12 << 30, f"{where}: grow file")
        self.assertEqual(f.h.running(f.t), {"a": SHA1}, f"{where}: the site")
        self.assertIsNone(recipe._phase_get(f.h.platform, f.t), f"{where}: phase file")

    def clean_steps(self):
        stack, f, pid = self.planned()
        try:
            base = len(f.h.ops())
            self.approve(f, pid)
            return f.h.ops()[base:]
        finally:
            stack.close()

    def test_recovery_unit_crashes_too(self):
        """Crashed after the grow file, the sweep's unit is itself killed after each of its
        steps; the next sweep's unit finishes the growth."""
        stack, f, pid = self.planned()
        try:
            base = len(f.h.ops())
            code, _err = f.h.in_child(lambda: self.approve(f, pid), base + 2)
            self.assertEqual(code, CRASH_EXIT)
            n = len(f.h.ops())
            self.sweep(f)
            f.run_units()
            unit_steps = f.h.ops()[n:]
        finally:
            stack.close()
        self.assertIn("resize2fs", unit_steps)
        for k, step in shard(unit_steps):
            where = f"unit crash after step {k} ({step})"
            with self.subTest(step=where):
                stack, f, pid = self.planned()
                try:
                    base = len(f.h.ops())
                    code, _err = f.h.in_child(lambda: self.approve(f, pid), base + 2)
                    self.assertEqual(code, CRASH_EXIT)
                    self.sweep(f)
                    units, f.units = list(f.units), []
                    base = len(f.h.ops())
                    code, err = f.h.in_child(lambda: (f.units.extend(units), f.run_units()),
                                             base + k)
                    self.assertEqual(code, CRASH_EXIT, f"{where}: child ended early\n{err}")
                    self.sweep(f)
                    f.run_units()
                    self.check(f, pid, where)
                finally:
                    stack.close()

    def test_clean_run(self):
        steps = self.clean_steps()
        self.assertEqual(steps, ["plan approved", "grow file written", "truncate 12g",
                                 "losetup -c", "resize2fs", "plan applied"])

    def test_crash_after_every_step(self):
        steps = self.clean_steps()
        for how in ("sweep", "reconcile"):
            for k, step in shard(steps):
                where = f"crash after step {k} ({step}), then {how}"
                with self.subTest(step=where):
                    stack, f, pid = self.planned()
                    try:
                        base = len(f.h.ops())
                        code, err = f.h.in_child(lambda: self.approve(f, pid), base + k)
                        self.assertEqual(code, CRASH_EXIT, f"{where}: child ended early\n{err}")
                        if how == "sweep":
                            self.sweep(f)
                        else:
                            f.h.reconcile(f.project, f.t)
                        f.run_units()
                        self.check(f, pid, where)
                        n = len(f.h.ops())
                        self.sweep(f)
                        f.h.reconcile(f.project, f.t)
                        f.run_units()
                        self.check(f, pid, f"{where}, settled twice")
                        self.assertEqual(len(f.h.ops()), n, f"{where}: the second pass acted")
                    finally:
                        stack.close()


class MaintCrash(unittest.TestCase):
    """A [[maint]] run (docs/PLAN-data-files.md, D4), killed after every durable step of its
    unit: the phase records, each container stopped, the quiet copy, the pin and its row, the
    container started, its write, its exit, the stored output, each container started, the
    stopped marker, the run's outcome. Then reconcile (twice), and the invariants: the run is
    never left approved, no phase is left, the maint container is gone, a recovery point
    existed before the container started, the target's containers are stopped only when the
    run is needs-human (with its stopped marker), a failed run changed nothing, and `huta data
    undo` then gives the data back as it was and starts the site. Timeout runs the same with a
    command that never ends; MaintUndoCrash kills the undo."""

    timeout = False

    def fixture(self):
        from contextlib import ExitStack
        from unittest import mock
        from huta import dataop as DO, maint as M
        from tests.test_maint import MaintFixture
        stack = ExitStack()
        f = MaintFixture(stack, inline_children=True)
        f.docker.timeout = self.timeout
        host = f.h

        def wrap(obj, name, label):
            real = getattr(obj, name)

            def g(*a, **k):
                out = real(*a, **k)
                host._op(label(a, out) if callable(label) else label)
                return out
            stack.enter_context(mock.patch.object(obj, name, g))
        wrap(DO, "_write_new", lambda a, out: f"wrote {Path(a[0]).name}")
        wrap(M, "_record_point", "recovery point recorded")
        wrap(M, "_mark_stopped", "stopped marker written")
        wrap(S.Store, "plan_transition", lambda a, out: f"plan {a[3]}")
        return stack, f

    def requested(self):
        stack, f = self.fixture()
        before = list(f.writes())
        pid = f.maint()
        return stack, f, pid, before

    def run_unit(self, f, pid):
        from huta import dataop as DO
        st = f.h.store()
        try:
            DO.run_op(f.h.platform, f.registry, st, pid, lambda _m: None)
        finally:
            st.db.close()

    def undo(self, f, pid):
        from huta import dataop as DO
        st = f.h.store()
        try:
            DO.undo(f.h.platform, f.registry, st, pid, lambda _m: None)
        finally:
            st.db.close()

    def state(self, f, pid):
        st = f.h.store()
        try:
            return st.plan_row(pid)["state"]
        finally:
            st.db.close()

    def check(self, f, pid, before, where):
        from huta import maint as M
        state = self.state(f, pid)
        self.assertIn(state, ("applied", "failed", NH), f"{where}: run left {state}")
        self.assertIsNone(recipe._phase_get(f.h.platform, f.t), f"{where}: phase file left")
        self.assertFalse(f.docker.present(), f"{where}: the maint container is left")
        self.assertEqual(f.docker._load()["no_point"], [], f"{where}: ran without a point")
        self.assertEqual(f.docker._load()["overlap"], [], f"{where}: the app ran beside maint")
        marker = recipe.stopped_marker(f.h.platform, f.t)
        if state == NH:
            self.assertEqual(f.h.running(f.t), {}, f"{where}: needs-human but running")
            self.assertEqual(marker.read_text(), M.marker_text(pid), f"{where}: marker")
        else:
            self.assertEqual(f.h.running(f.t), {"a": SHA1}, f"{where}: the routed slot")
            self.assertFalse(marker.exists(), f"{where}: stopped marker left")
            for c in f.h.containers(f.t):
                want = "unless-stopped" if c["labels"]["run.huta.slot"] == "a" else "no"
                self.assertEqual(c["restart"], want, f"{where}: restart policy")
        writes = f.writes()
        if state == "failed":
            self.assertNotIn("maint:compact", writes, f"{where}: a failed run ran")
            self.assertEqual(writes[:len(before)], before, f"{where}: a failed run lost data")
        if state == "applied":
            self.assertIn("maint:compact", writes, f"{where}: applied but it never ran")
        if self.timeout:
            self.assertNotEqual(state, "applied", f"{where}: a timed-out run applied")

    def clean_steps(self, fn):
        stack, f, pid, before = self.requested()
        try:
            base = len(f.h.ops())
            fn(f, pid)
            return f.h.ops()[base:]
        finally:
            stack.close()

    def test_clean_run(self):
        steps = self.clean_steps(self.run_unit)
        self.assertIn("maint container started", steps)
        self.assertLess(steps.index("recovery point recorded"),
                        steps.index("maint container started"))
        if self.timeout:
            self.assertEqual(steps[-2:], ["plan needs-human", "phase cleared"], steps)
        else:
            self.assertEqual(steps[-2:], ["plan applied", "phase cleared"], steps)

    def test_crash_after_every_step(self):
        steps = self.clean_steps(self.run_unit)
        for k, step in shard(steps):
            where = f"crash after step {k} ({step})"
            with self.subTest(step=where):
                stack, f, pid, before = self.requested()
                try:
                    base = len(f.h.ops())
                    code, err = f.h.in_child(lambda: self.run_unit(f, pid), base + k)
                    self.assertEqual(code, CRASH_EXIT, f"{where}: child ended early\n{err}")
                    f.h.reconcile(f.project, f.t)
                    self.check(f, pid, before, where)
                    state = self.state(f, pid)
                    f.h.reconcile(f.project, f.t)
                    self.assertEqual(self.state(f, pid), state, f"{where}: second reconcile")
                    self.check(f, pid, before, f"{where}, reconciled twice")
                    if state in ("applied", NH):
                        self.undo(f, pid)
                        self.assertNotIn("maint:compact", f.writes(), f"{where}: undo")
                        self.assertEqual(f.writes()[:len(before)], before, f"{where}: undo")
                        self.assertEqual(f.h.running(f.t), {"a": SHA1}, f"{where}: after undo")
                finally:
                    stack.close()


class MaintTimeoutCrash(MaintCrash):
    timeout = True


class MaintUndoCrash(MaintCrash):
    """`huta data undo` of an applied maint run, killed after each of its steps: reconcile
    never starts a half-restored volume (the target stays stopped), and the undo run again
    gives the data back and starts the site."""

    def test_clean_run(self):
        pass

    def test_crash_after_every_step(self):
        def ran_then(fn):
            def go(f, pid):
                self.run_unit(f, pid)
                fn(f, pid)
            return go
        n_run = len(self.clean_steps(ran_then(lambda f, pid: None)))
        steps = self.clean_steps(ran_then(self.undo))[n_run:]
        self.assertIn("data restored from pin", steps)
        stopping = next(i for i, x in enumerate(steps, 1) if x.startswith("docker stop"))
        self.assertLess(steps.index("stopped marker written") + 1, stopping)
        self.assertTrue(steps[steps.index("data restored from pin") - 1].startswith("phase"))
        restored = steps.index("data restored from pin") + 1
        # The phase step after the restore: from there on reconcile must start the site.
        complete = next(i for i, x in enumerate(steps, 1) if i > restored and x.startswith("phase"))
        for k, step in shard(steps):
            where = f"undo: crash after step {k} ({step})"
            with self.subTest(step=where):
                stack, f, pid, before = self.requested()
                try:
                    self.run_unit(f, pid)
                    base = len(f.h.ops())
                    code, err = f.h.in_child(lambda: self.undo(f, pid), base + k)
                    self.assertEqual(code, CRASH_EXIT, f"{where}: child ended early\n{err}")
                    f.h.reconcile(f.project, f.t)
                    self.assertIsNone(recipe._phase_get(f.h.platform, f.t), f"{where}: phase")
                    self.assertEqual(self.state(f, pid), "applied", where)
                    if f.h.running(f.t):
                        # The site serves only if the undo died before its restoring phase
                        # (nothing restored) or after the restore was complete.
                        self.assertTrue(k < restored - 1 or k >= restored, f"{where}: serves a "
                                        "volume the undo may have half restored")
                    if k >= complete:
                        self.assertEqual(f.h.running(f.t), {"a": SHA1}, f"{where}: the undo "
                                         "was complete but the site stays stopped")
                    self.undo(f, pid)                       # run again: always allowed
                    self.assertNotIn("maint:compact", f.writes(), f"{where}: undo again")
                    self.assertEqual(f.h.running(f.t), {"a": SHA1}, f"{where}: after undo")
                finally:
                    stack.close()
