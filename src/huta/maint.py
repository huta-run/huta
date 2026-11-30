"""[[maint]]: the repo's own maintenance code on the live data volume (docs/PLAN-data-files.md,
D4).

The live release's app.toml lists commands (name, argv, timeout, room, component). The owner's
tap on that release is what allows them: the plan lists each one with its full argv (🛠), and
such a plan is infra (never one-tap-clean). A box of the project then runs one by name, with no
tap, while the registry's data.maint (default true) allows it:

  huta maint <p> <t>              the live release's entries and recent runs
  huta maint <p> <t> <name>       run one: answered at once with a run id
  huta maint <p> <t> --result ID  a run's outcome (its output only with data.output = true)

The request (box or operator) checks the grant, the box's transport (dataop.authorized), the
per-day cap (data.maint_per_day, default 12, failures included: durable run rows, counted and
inserted in one transaction), refuses above 98 % use unless `room` fits the free space, and
refuses while a release or data operation is interrupted (phase), an import is unfinished, a
backup generation rotates (publish lock), or another data operation runs. A run is a row in
`plans` with kind `maint`, born approved; it ends applied, failed or needs-human, never left
approved. Its transient unit is the one D3 uses (`huta-dataop_<p>_<t>` running the hidden
`huta data run-op <id>`, ExecStopPost `--finish`), with the same run lock
(<state>/maint/<id>/run.lock), taken first, then the target lock, then `_data-<t>`. The unit:

  a. records the phase stage `data-op` (op maint, the run id, the step) before any change;
  b. stops every running container of the target (dataop._stop_all; the stopped marker is
     respected);                                                            step "stopped"
  c. takes a quiet local copy (data.copy_consistent(quiet=True): the writers are stopped, so
     one rsync pass and no fsfreeze) and pins it (data.pin_copy: hard links) as a recovery
     point, a restore_points row of kind `maint` kept 7 days;  steps "copying", "pinned"
     A failed copy ends the run failed: nothing ran, the containers start again.
  d. runs one container, huta-maint_<p>_<t>: the live release's image (check_image), its
     ENTRYPOINT replaced by cmd[0], the project's uid, read-only root, /tmp tmpfs, the target's
     limits, --network none, --log-driver none, no capabilities, no new privileges, the LIVE
     volume read-write at the component's data path, and no secrets: the registry's non-secret
     env plus RELEASE_SHA, HUTA_PROJECT, HUTA_TARGET, HUTA_MAINT, by --env NAME with the values
     in docker's own environment;                                           step "running"
  e. the exit (code, seconds, free-space change) is recorded;               step "exited"
     the output (at most 256 KiB, through the log gate) is stored root-only for 24 h;
  f. a command that exited by itself (0 or not): the containers start, the run is applied.
     A timeout: the container is killed and removed (its absence confirmed), the run is
     needs-human, the target stays STOPPED (its stopped marker), and the owner is told the two
     ways on: `huta start <p> <t>` (keep what maint did) or `huta data undo <id>` (the pinned
     copy back, then start).

The owner gets a plain notice for every run. reconcile (and the unit's own error path) settle a
`data-op` phase of op maint by its step: before "running", failed (the pin is dropped) and the
routed slot starts; "running" without a recorded exit, the container is killed and removed,
needs-human, the target left stopped; "exited" or later, applied. A maint is never run again.

`huta data undo <id>` (the operator) restores the run's recovery point over the whole volume
(data.restore_pin), under the same locks, the target stopped (marker written first, so an
interrupted undo leaves it stopped: run it again), then starts it. The monitor tick's sweep
removes outputs after 24 h and recovery points after 7 days.
"""

from __future__ import annotations

import fcntl
import html
import json
import os
import shlex
import shutil
import subprocess
import threading
import time
from pathlib import Path

from . import data as D
from . import datafs as F
from . import recipe as RC
from . import store as S
from .cfg import ConfigError, Platform, Project, Target
from .runtime import data_paths

KIND = "maint"
FULL = 98.0                        # percent of blocks above which `room` must fit
ROOM_PCT = 5                       # the default room: this percent of the volume
OUT_MAX = 256 * 1024               # bytes of output kept
OUTPUT_KEEP = 86400                # the output is kept this long
PIN_KEEP = 7 * 86400               # the recovery point is kept this long
DAY = 86400
START_WAIT = 30                    # the request waits this long for the unit's run lock
JOB_WAIT = 30 * 60                 # the unit waits this long for the target lock
COPY_BUDGET = 2 * 3600             # the unit's allowance for the quiet copy and pin
RECENT = 10                        # runs listed by huta maint
RUNNING_STEPS = ("running",)
BEFORE_RUN = (None, "stopping", "stopped", "copying", "pinned")
HUTA = "/usr/local/sbin/huta"


def _refused(outcome: str, msg: str) -> ConfigError:
    e = ConfigError(msg)
    e.outcome = outcome
    return e


def _human(n) -> str:
    from .datause import human
    return human(n)


def _secs(n: float) -> str:
    n = int(n)
    return f"{n // 60} min" if n >= 60 and n % 60 == 0 else f"{n} s"


def _delta(n: int | None) -> str:
    if n is None:
        return "unknown"
    return f"{'+' if n >= 0 else '−'}{_human(abs(n))}"


def container_name(t: Target) -> str:
    return f"huta-maint_{t.project}_{t.name}"


def run_dir(platform: Platform, pid: str) -> Path:
    from .dataop import ID_RE
    if not ID_RE.fullmatch(pid or ""):
        raise ConfigError(f"bad run id {pid!r}")
    return platform.state_dir / "maint" / pid


def argv_text(cmd: list[str]) -> str:
    """The argv as one shell-quoted line with control, format and bidi characters escaped:
    what the owner sees in the plan is exactly what runs."""
    from .datause import escape
    return escape(" ".join(shlex.quote(x) for x in cmd))


def room_text(m: dict) -> str:
    if "room" not in m:
        return f"{ROOM_PCT} % of the volume (default)"
    return "none" if m["room"] == 0 else _human(m["room"])


def room_bytes(m: dict, size: int) -> int:
    return int(m["room"]) if "room" in m else size * ROOM_PCT // 100


def entries(app: dict) -> list[dict]:
    return list(app.get("maint") or [])


def plan_lines(old: list, new: list) -> list[str]:
    """The release plan's 🛠 lines for [[maint]] added, changed or removed: each with its full
    argv, since a box may run it on the live data at any time without a tap. Any such line
    makes the release infra (never one-tap-clean)."""
    import hashlib
    before = {x["name"]: x for x in old}
    after = {x["name"]: x for x in new}
    out = []
    for name in sorted(set(before) | set(after)):
        a, b = before.get(name), after.get(name)
        if a == b:
            continue
        if b is None:
            out.append(f"🛠 maint {name} removed")
            continue
        what = "new" if a is None else "changed"
        digest = hashlib.sha256(json.dumps([b["cmd"], b["timeout"], b.get("room"),
                                            b.get("component")]).encode()).hexdigest()[:12]
        out.append(f"🛠 maint {name} ({what}, {digest}): a box may run it on the live data at "
                   "any time, without a tap; the site stops while it runs. Runs "
                   f"{argv_text(b['cmd'])}; at most {_secs(b['timeout'])}, needs "
                   f"{room_text(b)} free"
                   + (f", component {b['component']}" if b.get("component") else "")
                   + "; no network, no secrets; a copy is pinned first (undo for 7 days)")
    return out


def _live(st, t: Target):
    """(the live release row, its parsed app.toml), or (None, None)."""
    live = st.live(t.project, t.name)
    if not live:
        return None, None
    rel = st.release(live["release_id"])
    return rel, json.loads(rel["app_toml"])


def _entry(app: dict, name: str) -> dict | None:
    return next((m for m in entries(app) if m["name"] == name), None)


# ------------------------------------------------------------------ the request

def request(platform: Platform, st, project: Project, t: Target, name: str, who: str,
            box: str | None = None, transport: str | None = None) -> dict:
    """`huta maint <p> <t> <name>`: check, record the run, start its unit, answer at once with
    {"text", "run"}. box None: the operator (no grant, no transport, no cap). A refusal is an
    event (maint-refused) and a ConfigError with .outcome."""
    t0 = time.monotonic()
    try:
        return _request(platform, st, project, t, name, who, box, transport)
    except ConfigError as e:
        if not getattr(e, "recorded", False):
            st.event("maint-refused", f"{who}: {name}: refused ({getattr(e, 'outcome', 'refused')})"
                     f" after {time.monotonic() - t0:.1f} s", None, project.name, t.name)
        raise


def _request(platform, st, project, t, name, who, box, transport) -> dict:
    from . import dataop as DO
    from . import datause as DU
    key = f"{project.name}/{t.name}"
    if not t.data:
        raise _refused("no data", f"{key} has no data volume (no data in the host registry)")
    if box is not None:
        if not D.maint(t):
            raise _refused("maint off", f"maint is off for {key} (the registry's data.maint); "
                           "ask the operator")
        why = DO.authorized(platform, project, box, transport)
        if why:
            raise _refused("not authorized", f"{why}; ask the operator")
    if not platform.backup:
        raise _refused("no backup", "nowhere to pin a recovery point before the maint (no "
                       "[backup] on the host); ask the operator")
    rel, app = _live(st, t)
    if rel is None:
        raise _refused("nothing live", f"nothing is live for {key}: [[maint]] comes from the "
                       "live release")
    m = _entry(app, name)
    if m is None:
        names = ", ".join(x["name"] for x in entries(app)) or "none"
        raise _refused("no such maint", f"the live release of {key} has no maint {name!r} "
                       f"(it has: {names})")
    _img, where = data_paths(platform, t)
    if not D.mounted(where):
        raise _refused("not mounted", f"the data volume of {key} is not mounted; ask the "
                       f"operator (huta data ensure {t.project} {t.name})")
    try:
        D.volume_dev(where)
    except (D.DataError, OSError):
        raise _refused("not the volume", f"the data volume of {key} is not its loop mount; "
                       "ask the operator") from None
    try:
        tfd = st.acquire(project.name, t.name, wait=0)
    except RuntimeError:
        raise _refused("busy", f"busy: a release, backup or job of {key} is running; try "
                       "again") from None
    try:
        try:
            dfd = st.acquire(project.name, DU.LOCK.format(t=t.name), wait=0)
        except RuntimeError:
            raise _refused("busy", f"a data operation of {key} is running; try again") from None
        try:
            _idle(platform, st, t)
            s = F.statvfs(where)
            if s is None:
                raise _refused("timeout", f"the data volume of {key} did not answer in "
                               f"{F.STATVFS_SECONDS} s (a backup may have it frozen); try again "
                               "in a minute")
            used, inodes = F.use(s)
            room = room_bytes(m, s["size"])
            if inodes > FULL and room:
                # Writing anything needs an inode; room = "0" says the maint only deletes.
                raise _refused("full", f"the data volume of {key} has {inodes:.0f} % of its "
                               f"inodes used ({s['ffree']} free) and maint {name} needs room "
                               "to write; remove files first (huta data rm|prune in cleanable "
                               "directories) or ask the operator to grow data.size (a maint "
                               'that only deletes can say room = "0")')
            if used > FULL and s["avail"] < room:
                raise _refused("full", f"the data volume of {key} is {used:.0f} % full "
                               f"({_human(s['avail'])} free) and maint {name} needs "
                               f"{_human(room)} free (its room); free room first (huta data "
                               "rm|prune in cleanable directories) or ask the operator to grow "
                               "data.size")
            plan = {"name": name, "entry": m, "live": rel["id"], "sha": rel["sha"],
                    "box": box, "transport": transport, "who": who,
                    "before": {"used": s["used"], "avail": s["avail"], "size": s["size"]}}
            pid, n = _insert(st, project, t, plan, None if box is None else D.maint_per_day(t))
            if pid is None:
                raise _refused("cap", f"{key} had {n} maint runs in the last 24 hours, the most "
                               f"the registry allows (data.maint_per_day = "
                               f"{D.maint_per_day(t)}, failures included); try later or ask "
                               "the operator")
        finally:
            os.close(dfd)
    finally:
        os.close(tfd)
    d = run_dir(platform, pid)
    d.parent.mkdir(mode=0o700, exist_ok=True)
    d.mkdir(mode=0o700, exist_ok=True)
    os.close(os.open(_lock_path(platform, pid), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW
                     | os.O_CLOEXEC, 0o600))
    why = _start_unit(platform, t, pid, m["timeout"])
    end = time.monotonic() + START_WAIT
    while why is None and not _started(platform, st, pid):
        if time.monotonic() > end:
            why = f"it held no run lock after {START_WAIT} s"
            break
        time.sleep(0.2)
    if why is not None:
        if not _started(platform, st, pid):
            _end(platform, st, project, t, pid, "failed",
                 f"the maint did not start ({why}); nothing ran")
        e = _refused("did not start", f"maint {name} of {key} did not start: {why}; nothing "
                     f"ran (run {pid})")
        e.recorded = True
        raise e
    flag = "" if box is None or D.output(t) else (" (its output stays on the host: the "
                                                    "registry's data.output is off)")
    return {"run": pid, "text": "\n".join([
        f"{key} maint {name}: run {pid} started in its own unit",
        f"it stops the site, pins a copy of the volume (undo for 7 days), runs "
        f"{argv_text(m['cmd'])} with no network and no secrets (at most "
        f"{_secs(m['timeout'])}), then starts the site again",
        f"outcome: huta maint {t.project} {t.name} --result {pid}{flag}"])}


def _idle(platform: Platform, st, t: Target) -> None:
    """Refuse while anything else has the data: an interrupted release or data operation (its
    phase), an unfinished import, a backup generation rotating or pinned, an approved delete
    or another maint run being applied. Under the target and data locks."""
    key = f"{t.project}/{t.name}"
    if RC._phase_file(platform, t).exists():
        raise _refused("phase", f"a release or data operation of {key} was interrupted; the "
                       f"operator runs huta reconcile {t.project} {t.name} first")
    if RC.import_marker(platform, t).exists():
        raise _refused("import", f"a data import of {key} was interrupted; the operator runs "
                       "huta data import again first")
    base = D.backup_dir(platform, t)
    if base.is_dir():
        try:
            with D.publish_lock(base, wait=0):
                pass
        except D.DataError:
            raise _refused("publish", f"a backup copy of {key} is being rotated or pinned; try "
                           "again in a minute") from None
    busy = st.db.execute("SELECT id, kind FROM plans WHERE project=? AND target=? AND state=? AND"
                         " kind IN ('data-rm', 'maint') LIMIT 1",
                         (t.project, t.name, S.APPROVED)).fetchone()
    if busy:
        what = "an approved delete" if busy["kind"] == "data-rm" else "a maint run"
        raise _refused("busy", f"{what} of {key} is being applied ({busy['id']}); one data "
                       f"operation at a time (huta data runs {t.project} {t.name})")


def _insert(st, project: Project, t: Target, plan: dict, cap: int | None):
    """The run's row (kind maint, born approved), counted against the cap in one transaction:
    two requests at once can't both take the last run. (id, None) or (None, runs today)."""
    import hashlib
    blob = json.dumps(plan, sort_keys=True)
    now = time.time()
    st.db.execute("BEGIN IMMEDIATE")
    try:
        n = st.db.execute("SELECT COUNT(*) FROM plans WHERE project=? AND target=? AND kind=?"
                          " AND created > ?", (project.name, t.name, KIND, now - DAY)).fetchone()[0]
        if cap is not None and n >= cap:
            st.db.execute("ROLLBACK")
            return None, n
        pid = st.new_id()
        st.db.execute("INSERT INTO plans (id, project, target, kind, plan, plan_hash, state,"
                      " created, updated) VALUES (?,?,?,?,?,?,?,?,?)",
                      (pid, project.name, t.name, KIND, blob,
                       hashlib.sha256(blob.encode()).hexdigest(), S.APPROVED, now, now))
        st.db.execute("COMMIT")
    except BaseException:
        st.db.execute("ROLLBACK")
        raise
    st.event("maint-run", f"{plan['who']}: {plan['name']} accepted as run {pid}", pid,
             project.name, t.name)
    return pid, None


# ------------------------------------------------------------------ the unit's start

def _lock_path(platform: Platform, pid: str) -> Path:
    return run_dir(platform, pid) / "run.lock"


def run_lock_held(platform: Platform, pid: str) -> bool:
    p = _lock_path(platform, pid)
    try:
        fd = os.open(p, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)
    return False


def _ack_path(platform: Platform, pid: str) -> Path:
    return run_dir(platform, pid) / "started"


def _started(platform: Platform, st, pid: str) -> bool:
    """The unit took the run: it holds the run lock now, it left its durable ack (written
    right after it took the lock, so a fast run that already let go still counts), or the run
    already has an outcome."""
    return run_lock_held(platform, pid) or _ack_path(platform, pid).exists() \
        or st.plan_row(pid)["state"] != S.APPROVED


def runtime_max(timeout: int) -> int:
    """The unit's RuntimeMaxSec: the wait for the target and data locks, the quiet copy, the
    command's own timeout, and slack."""
    return JOB_WAIT + 300 + COPY_BUDGET + int(timeout) + 900


def _start_unit(platform: Platform, t: Target, pid: str, timeout: int) -> str | None:
    """systemd-run the run's unit (D3's unit name, so one data operation per target at a
    time). None when it started; else why not."""
    from .dataop import unit_name
    argv = ["systemd-run", f"--unit={unit_name(t)}", "--collect", "--quiet",
            f"--property=RuntimeMaxSec={runtime_max(timeout)}",
            f"--property=ExecStopPost=-{HUTA} data run-op {pid} --finish",
            HUTA, "data", "run-op", pid]
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=30, cwd="/")
    except (OSError, subprocess.TimeoutExpired) as e:
        return type(e).__name__
    return None if r.returncode == 0 else ((r.stderr or r.stdout or "").strip()[-300:]
                                           or f"exit {r.returncode}")


# ------------------------------------------------------------------ docker (tests replace these)

def _docker(args: list[str], timeout: float = 60) -> tuple[int, str]:
    try:
        r = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout,
                           cwd="/")
    except (OSError, subprocess.TimeoutExpired) as e:
        return 125, type(e).__name__
    return r.returncode, r.stdout


def container_gone(t: Target) -> bool:
    """Docker answers, and lists no maint container of the target (by name, or by its
    project, target and maint labels). An error is not "gone"."""
    rc, out = _docker(["ps", "-aq", "--no-trunc", "--filter", f"name=^{container_name(t)}$"])
    if rc != 0 or out.strip():
        return False
    rc, out = _docker(["ps", "-aq", "--no-trunc", "--filter", f"label=run.huta.project={t.project}",
                       "--filter", f"label=run.huta.target={t.name}",
                       "--filter", "label=run.huta.maint"])
    return rc == 0 and not out.strip()


CONFIRM_SECONDS = 30               # how long --rm may take after the client ended


def confirm_end(t: Target) -> bool:
    """After the docker client ended: the container must be gone (--rm) within
    CONFIRM_SECONDS, or be listed as not running (then it is removed). Anything else (still
    running, docker not answering) is not confirmed."""
    name = container_name(t)
    end = time.monotonic() + CONFIRM_SECONDS
    while True:
        if container_gone(t):
            return True
        rc, out = _docker(["inspect", "--format", "{{.State.Running}}", name])
        if rc == 0 and out.strip() == "false":
            _docker(["rm", "-f", name])
            return container_gone(t)
        if time.monotonic() > end:
            return False
        time.sleep(1)


def remove_container(t: Target) -> bool:
    """Kill and remove the maint container, then confirm it is gone (three tries)."""
    name = container_name(t)
    for _ in range(3):
        _docker(["kill", name])
        _docker(["rm", "-f", name])
        if container_gone(t):
            return True
        time.sleep(1)
    return False


def _container(args: list[str], env: dict, timeout: int, name: str) -> dict:
    """Run the container (docker run, attached) and collect its output (at most OUT_MAX bytes;
    the rest is drained, never stored). {"exit", "seconds", "output", "cut", "timed_out"}."""
    t0 = time.monotonic()
    proc = subprocess.Popen(args, env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", **env}, cwd="/",
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    buf = bytearray()
    cut = [False]

    def _read():
        for chunk in iter(lambda: proc.stdout.read(65536), b""):
            if len(buf) < OUT_MAX:
                buf.extend(chunk[:OUT_MAX - len(buf)])
            if chunk and len(buf) >= OUT_MAX:
                cut[0] = True

    reader = threading.Thread(target=_read, daemon=True)
    reader.start()
    timed_out = False
    try:
        rc = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        _docker(["kill", name])
        try:
            proc.wait(timeout=60)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=60)
        rc = 124
    reader.join(10)
    return {"exit": rc, "seconds": time.monotonic() - t0, "output": bytes(buf), "cut": cut[0],
            "timed_out": timed_out}


def container_args(platform: Platform, project: Project, t: Target, app: dict, m: dict,
                   image: str, env: dict) -> list[str]:
    """`docker run` for one maint (module docstring, d). Values reach docker through its
    environment (--env NAME), never the command line."""
    from . import runtime as R
    from . import spec as SP
    comp_name = m.get("component") or SP.public_name(app)
    comp = app["components"][comp_name]
    h = R.hardening(project, t, (t.components.get(comp_name, {}).get("limits") or None)
                    if SP.several(app) else None)
    _img, where = data_paths(platform, t)
    args = ["docker", "run", "--rm", "--name", container_name(t), "--network", "none",
            "--user", h["user"], "--read-only", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges:true", "--memory", h["mem_limit"],
            "--cpus", str(h["cpus"]), "--pids-limit", str(h["pids_limit"]),
            "--tmpfs", h["tmpfs"][0], "--pull", "never", "--log-driver", "none",
            # The image's HEALTHCHECK is code too: only the argv runs.
            "--no-healthcheck",
            "--label", f"run.huta.project={project.name}", "--label", f"run.huta.target={t.name}",
            "--label", f"run.huta.maint={m['name']}",
            "--mount", f"type=bind,source={where},target={comp['data']}"]
    for k in env:
        args += ["--env", k]
    return args + ["--entrypoint", m["cmd"][0], image, *m["cmd"][1:]]


def environment(project: Project, t: Target, sha: str, name: str) -> dict:
    """No secrets: the registry's non-secret env and huta's four variables."""
    return {**t.env, "RELEASE_SHA": sha, "HUTA_PROJECT": project.name, "HUTA_TARGET": t.name,
            "HUTA_MAINT": name}


# ------------------------------------------------------------------ the unit

class _Fail(Exception):
    """A refusal inside the unit before anything changed: the run fails with this text."""


def run_unit(platform: Platform, registry: dict, st, pid: str, log, finish: bool = False) -> int:
    """`huta data run-op <id>` for a maint run (module docstring). --finish (ExecStopPost):
    when the unit ended with the run still approved or its phase still recorded, reconcile the
    target now (that settles the run)."""
    row = st.plan_row(pid)
    project = registry[row["project"]]
    t = project.targets[row["target"]]
    if finish:
        return _finish(platform, st, project, t, pid, log)
    lfd = os.open(_lock_path(platform, pid), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW
                  | os.O_CLOEXEC, 0o600)
    try:
        try:
            fcntl.flock(lfd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ConfigError(f"run {pid} runs already") from None
        _ack(platform, pid)
        try:
            tfd = st.acquire(project.name, t.name, wait=JOB_WAIT)
        except RuntimeError:
            _fail_unstarted(platform, st, project, t, pid, "the target stayed busy (a release, "
                            f"backup or job) for {JOB_WAIT // 60} minutes")
            return 1
        try:
            from . import datause as DU
            try:
                dfd = st.acquire(project.name, DU.LOCK.format(t=t.name), wait=300)
            except RuntimeError:
                _fail_unstarted(platform, st, project, t, pid, "another data operation held "
                                "the data lock for 5 minutes")
                return 1
            try:
                return _run_locked(platform, st, project, t, pid, log)
            finally:
                os.close(dfd)
        finally:
            os.close(tfd)
    finally:
        os.close(lfd)


def _ack(platform: Platform, pid: str) -> None:
    """The durable "the unit took this run" (the request's handshake, _started)."""
    try:
        os.close(os.open(_ack_path(platform, pid), os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW
                         | os.O_CLOEXEC, 0o600))
    except OSError:
        pass


def _finish(platform, st, project, t, pid, log) -> int:
    try:
        ph = RC._phase_get(platform, t)
    except RC.RecipeError:
        ph = None
    mine = bool(ph and ph.get("stage") == "data-op" and ph.get("rid") == pid)
    if not mine and st.plan_row(pid)["state"] != S.APPROVED:
        return 0
    with st.lock(project.name, t.name, wait=600):
        RC.reconcile(platform, st, project, t, log)
    return 0


def _phase(platform, t, pid: str, step: str, op: str = "maint", **more) -> None:
    RC._phase_set(platform, t, v=RC.PHASE_VERSION, stage="data-op", op=op, rid=pid, step=step,
                  **more)


def _fail_unstarted(platform, st, project, t, pid, why: str) -> None:
    if st.plan_row(pid)["state"] != S.APPROVED:
        return
    _end(platform, st, project, t, pid, "failed", f"{why}; nothing ran")


def _recheck(platform, st, project, t, plan: dict):
    """Why the run no longer holds, or None; and the live release and its app."""
    from . import dataop as DO
    key = f"{project.name}/{t.name}"
    if RC._phase_file(platform, t).exists():
        return f"a release or data operation of {key} was interrupted (huta reconcile first)"
    if RC.import_marker(platform, t).exists():
        return f"a data import of {key} was interrupted"
    rel, app = _live(st, t)
    if rel is None or rel["id"] != plan["live"]:
        return "a release went live since the maint was asked for"
    if _entry(app, plan["name"]) != plan["entry"]:
        return f"the live release's maint {plan['name']} changed"
    if plan.get("box") is not None:
        if not D.maint(t):
            return "maint was turned off (the registry's data.maint) since it was asked for"
        why = DO.authorized(platform, project, plan["box"], plan.get("transport"))
        if why:
            return why
    if not platform.backup:
        return "nowhere to pin a recovery point (no [backup] on the host)"
    return None


def _run_locked(platform, st, project, t, pid, log) -> int:
    from . import dataop as DO
    from . import spec as SP
    key = f"{project.name}/{t.name}"
    row = st.plan_row(pid)
    if row["state"] != S.APPROVED:
        log(f"run {pid} is {row['state']}: nothing to do")
        return 0
    plan = json.loads(row["plan"])
    m = plan["entry"]
    try:
        stale = _recheck(platform, st, project, t, plan)
        if stale:
            raise _Fail(stale)
        rel, app = _live(st, t)
        _img, where = data_paths(platform, t)
        if not D.mounted(where):
            raise _Fail(f"the data volume of {key} is not mounted")
        try:
            D.volume_dev(where)
        except (D.DataError, OSError):
            raise _Fail(f"the data volume of {key} is not its loop mount") from None
        base = D.backup_dir(platform, t)
        if base.is_dir():
            try:
                with D.publish_lock(base, wait=600):
                    pass
            except D.DataError:
                raise _Fail("a backup copy stayed busy (rotated or pinned) for 10 minutes") \
                    from None
        comp = app["components"][m.get("component") or SP.public_name(app)]
        image = st.images(rel).get(comp["image"], rel["image_id"])
        try:
            RC.check_image(image, rel["sha"], project.name)
        except RC.RecipeError as e:
            raise _Fail(f"the live image: {e}") from None
    except _Fail as e:
        _fail_unstarted(platform, st, project, t, pid, str(e))
        return 1
    st.event("maint-start", f"{pid}: {m['name']} ({plan['who']}): stopping the site, pinning a "
             f"copy, then {argv_text(m['cmd'])[:300]}", pid, project.name, t.name)
    _phase(platform, t, pid, "stopping")
    try:
        stopped = DO._stop_all(t)
        _phase(platform, t, pid, "stopped", stopped=stopped)
        _phase(platform, t, pid, "copying", stopped=stopped)
        try:
            # By content (--checksum): a file changed with the same size and mtime since the
            # last backup must not be hard-linked from that backup into the recovery point.
            D.copy_consistent(platform, t, log, quiet=True, checksum=True)
            path, fp = D.pin_copy(platform, t, pid)
        except Exception as e:  # noqa: BLE001 — nothing ran; settled below
            raise _Fail(f"the copy before the maint failed: {type(e).__name__}: {e}"[:400]) \
                from None
        _record_point(st, project, t, pid, rel, path, fp, m["name"])
        _phase(platform, t, pid, "pinned", stopped=stopped)
        before = F.statvfs(where)
        env = environment(project, t, rel["sha"], m["name"])
        args = container_args(platform, project, t, app, m, image, env)
        # From here a crash means the command may be running: reconcile kills it and leaves
        # the target stopped (needs-human). A container left by an older crash goes first.
        if not remove_container(t):
            raise _Fail("an old maint container would not go away")
        _phase(platform, t, pid, "running", stopped=stopped)
        res = _container(args, env, m["timeout"], container_name(t))
        if res["timed_out"]:
            gone = remove_container(t)
            _store_output(platform, project, t, pid, res["output"], res["cut"])
            _needs_human(platform, st, project, t, pid,
                         f"killed after its {_secs(m['timeout'])} timeout", gone)
            log(f"outcome: needs-human (timeout); the site stays stopped")
            return 1
        # The client's end is not the container's: a killed client or a lost daemon ends `docker
        # run` while the command may still write. Only a container confirmed gone, and an exit
        # code that is the container's (not a signal, not docker's own 125), count as "exited".
        if res["exit"] < 0 or res["exit"] == 125 or not confirm_end(t):
            gone = remove_container(t)
            _store_output(platform, project, t, pid, res["output"], res["cut"])
            _needs_human(platform, st, project, t, pid,
                         f"the docker client ended (exit {res['exit']}) but the end of the "
                         "maint container could not be confirmed; it was killed", gone)
            log("outcome: needs-human (the container's end was not confirmed)")
            return 1
        after = F.statvfs(where)
        counts = {"exit": res["exit"], "seconds": round(res["seconds"], 1),
                  "free": (after["avail"] - before["avail"]) if before and after else None}
        _phase(platform, t, pid, "exited", stopped=stopped, counts=counts)
        counts["output"] = _store_output(platform, project, t, pid, res["output"], res["cut"])
        note = DO._start(platform, st, project, t, stopped)
        _phase(platform, t, pid, "started", stopped=stopped, counts=counts, note=note)
        _applied(platform, st, project, t, pid, counts, note)
        log(f"outcome: applied (exit {res['exit']})")
        return 0
    except Exception as e:  # noqa: BLE001 — every failure ends in a recorded outcome
        why = str(e) if isinstance(e, (_Fail, DO._Fail)) else f"{type(e).__name__}: {e}"
        try:
            ph = RC._phase_get(platform, t)
        except RC.RecipeError:
            ph = None
        if ph and ph.get("stage") == "data-op" and ph.get("rid") == pid:
            try:
                settle(platform, st, project, t, ph, log, why=why)
            except Exception as e2:  # noqa: BLE001 — the phase stays; reconcile goes on
                log(f"settling the maint: {type(e2).__name__}: {e2}")
        try:
            RC.reconcile(platform, st, project, t, log)    # the routed slot, unless stopped
        except Exception as e2:  # noqa: BLE001
            log(f"reconcile after the maint: {type(e2).__name__}: {e2}")
        log(f"outcome: {st.plan_row(pid)['state']} ({why})")
        return 1


def _record_point(st, project, t, pid, rel, path, fp, name: str) -> None:
    """The recovery point's row: kind maint, so a release's points are never pushed out by it
    (recipe.prune_restore_points) and `huta restore` never offers it."""
    st.db.execute("INSERT INTO restore_points (id, project, target, kind, release_id, path,"
                  " fingerprint, schema, created, state) VALUES (?,?,?,?,?,?,?,?,?,?)",
                  (pid, project.name, t.name, KIND, rel["id"], str(path), fp,
                   RC.schema_now(st, t), time.time(), "kept"))
    st.event("restore-point", f"pinned before maint {name}: {pid} (kept 7 days)", pid,
             project.name, t.name)


def _store_output(platform, project, t, pid, raw: bytes, cut: bool) -> dict:
    """The output through the log gate (log_drop, redaction, the target's box needles), into a
    root-only file for OUTPUT_KEEP. Never fails the run: a write error is said in the counts."""
    from . import logs as L
    from . import runtime as R
    from .dataop import _write_new
    own = R.box_needles(platform, project.name, t.name)
    lines, dropped = [], 0
    for line in raw.decode(errors="replace").splitlines():
        g = L.gate(line, project.log_drop, own)
        if g is None:
            dropped += 1
        else:
            lines.append(g)
    meta = {"lines": len(lines), "dropped": dropped, "cut": bool(cut)}
    try:
        _write_new(run_dir(platform, pid) / "output.txt", "\n".join(lines).encode())
    except OSError as e:
        meta["error"] = type(e).__name__
    return meta


# ------------------------------------------------------------------ outcomes

def _notice(platform, st, text: str) -> None:
    from . import notify as N
    N.send(platform, st, html.escape(text, quote=False))


def _end(platform, st, project, t, pid, state: str, msg: str) -> None:
    st.plan_transition(pid, S.APPROVED, state, msg)
    st.event("maint-end", f"{pid}: {state}: {msg}"[:1000], pid, project.name, t.name)
    plan = json.loads(st.plan_row(pid)["plan"])
    _notice(platform, st, f"🛠 maint {plan['name']} on {project.name}/{t.name} ({_whom(plan)}, "
            f"run {pid}): {state}: {msg}"[:3500])


def _whom(plan: dict) -> str:
    return f"box {plan['box']}" if plan.get("box") else "the operator"


def _outcome(pid: str, c: dict, note: str = "") -> str:
    until = time.strftime("%m-%d %H:%M", time.localtime(time.time() + PIN_KEEP))
    out = c.get("output") or {}
    return (f"exit {c['exit']} after {c['seconds']:.0f} s, free space {_delta(c.get('free'))}"
            + (f"; output {out['lines']} line{'' if out['lines'] == 1 else 's'} kept 24 h "
               f"(huta data result {pid})" if "lines" in out else "")
            + f"; undo: huta data undo {pid} (until {until})" + note)


def _applied(platform, st, project, t, pid, counts: dict, note: str, by: str = "") -> None:
    _end(platform, st, project, t, pid, "applied", _outcome(pid, counts, note) + by)
    RC._phase_clear(platform, t)


def _mark_stopped(platform, t, text: str) -> None:
    """The stopped marker (as `huta stop` writes it): reconcile won't start the target."""
    RC.stopped_marker(platform, t).write_text(text)


OUR_MARKERS = ("stopped after maint ", "stopped for maint undo ")


def operator_stopped(platform, t) -> bool:
    """The stopped marker is there and it isn't one a maint wrote (`huta stop`, a restore):
    then nothing a maint does may start the target, and its marker is never overwritten."""
    p = RC.stopped_marker(platform, t)
    try:
        text = p.read_text()
    except FileNotFoundError:
        return False
    return not text.startswith(OUR_MARKERS)


def marker_text(pid: str) -> str:
    return f"stopped after maint {pid} (needs-human)\n"


def _needs_human(platform, st, project, t, pid, why: str, gone: bool) -> None:
    """The command may have been cut off mid-way: the target stays stopped (the stopped
    marker first, so nothing starts it), the run is needs-human, the owner hears the two ways
    on. The phase goes only once the container is confirmed gone."""
    key = f"{project.name}/{t.name}"
    if not operator_stopped(platform, t):
        _mark_stopped(platform, t, marker_text(pid))
    msg = (f"{why}; the site stays STOPPED. Keep what the maint did: huta start {t.project} "
           f"{t.name}. Or put the data back as it was before it: huta data undo {pid} (then it "
           "starts)" + ("" if gone else f"; the container {container_name(t)} would not go "
                                         "away: remove it by hand, then huta reconcile"))
    st.plan_transition(pid, S.APPROVED, S.NEEDS_HUMAN, msg)
    st.event("maint-end", f"{pid}: needs-human: {msg}"[:1000], pid, project.name, t.name)
    if gone:
        RC._phase_clear(platform, t)
    plan = json.loads(st.plan_row(pid)["plan"])
    _notice(platform, st, f"⚠️ 🛠 maint {plan['name']} on {key} ({_whom(plan)}, run {pid}) "
            f"needs a human: {msg}"[:3500])


def settle(platform: Platform, st, project: Project, t: Target, phase: dict, log,
           why: str | None = None) -> None:
    """A recorded `data-op` phase of op maint or maint-undo whose process is gone (reconcile) or
    failed (the unit's own error path). Never runs a maint again (module docstring)."""
    pid = phase.get("rid", "")
    step = phase.get("step")
    if phase.get("op") == "maint-undo":
        marker = RC.stopped_marker(platform, t)
        if step == "restored":
            # The restore was complete; only the restart was left.
            if marker.exists() and marker.read_text() == f"stopped for maint undo {pid}\n":
                marker.unlink()
            RC._phase_clear(platform, t)
            log(f"reconcile: the undo of maint run {pid} was complete; the site starts again "
                "unless stopped")
            return
        if step != "restoring" and marker.exists() \
                and marker.read_text() == f"stopped for maint undo {pid}\n":
            # Nothing was restored yet: the volume is as it was, so the site may start again.
            marker.unlink()
            what = "nothing was restored; the site starts again"
        else:
            what = "the volume may be half restored, so the target stays stopped"
        st.event("maint-undo", f"{pid}: undo interrupted ({why or 'huta stopped'}); {what}: "
                 f"run huta data undo {pid} again", pid, project.name, t.name)
        RC._phase_clear(platform, t)
        log(f"reconcile: an interrupted undo of maint run {pid} ({what}); run it again")
        return
    from .dataop import ID_RE
    row = st.plan_row(pid) if ID_RE.fullmatch(pid or "") else None
    if row is None or row["state"] != S.APPROVED:
        # Its outcome is recorded. A container that was not confirmed gone is tried again.
        if step in RUNNING_STEPS + ("exited", "started") and not remove_container(t):
            raise RC.RecipeError(f"the maint container {container_name(t)} would not go away: "
                                 "needs a human")
        RC._phase_clear(platform, t)
        return
    by = "" if why else " (finished by reconcile)"
    counts = phase.get("counts")
    if step in ("exited", "started") and isinstance(counts, dict) and container_gone(t):
        # The exit was recorded only after the container was confirmed gone; it is checked
        # again here (a container of the target that is back means something else ran).
        _applied(platform, st, project, t, pid, counts, phase.get("note", ""), by=by)
        log(f"reconcile: maint run {pid} had exited: applied")
        return
    if step in RUNNING_STEPS + ("exited", "started"):
        gone = remove_container(t)
        _needs_human(platform, st, project, t, pid,
                     (f"{why}, while the maint command ran" if why else
                      "huta stopped while the maint command ran; it was killed"
                      if step in RUNNING_STEPS else
                      "a maint container of the target was still there after its exit was "
                      "recorded; it was killed"), gone)
        log(f"reconcile: maint run {pid} was interrupted while it ran: needs-human")
        if not gone:
            raise RC.RecipeError(f"the maint container {container_name(t)} would not go away: "
                                 "needs a human")
        return
    _drop_point(platform, st, t, pid)
    _end(platform, st, project, t, pid, "failed",
         (f"{why}; nothing ran" if why else "interrupted before the maint command ran; nothing "
          "ran"))
    RC._phase_clear(platform, t)
    log(f"reconcile: maint run {pid} failed before it ran")


def _drop_point(platform, st, t, pid) -> None:
    """The run's recovery point, if it got one: no longer needed (nothing ran)."""
    try:
        D.drop_pin(platform, t, pid)
    except Exception:  # noqa: BLE001 — the sweep tries again
        return
    st.db.execute("UPDATE restore_points SET state='dropped' WHERE id=? AND kind=?", (pid, KIND))


def settle_approved(platform: Platform, st, project: Project, t: Target, pid: str, log) -> None:
    """reconcile's loop: an approved run with no phase. Left alone while its unit holds the
    run lock; else it never got as far as its phase, so nothing ran."""
    if run_lock_held(platform, pid):
        log(f"reconcile: maint run {pid} is running (its unit holds the run lock)")
        return
    _drop_point(platform, st, t, pid)
    _end(platform, st, project, t, pid, "failed", "interrupted before it started (reconcile); "
         "nothing ran")


# ------------------------------------------------------------------ undo (the operator)

def undo(platform: Platform, registry: dict, st, pid: str, log) -> int:
    """`huta data undo <id>` for a maint run: its recovery point back over the whole volume,
    the target stopped meanwhile, then started."""
    from . import datause as DU
    row = st.plan_row(pid)
    project = registry[row["project"]]
    t = project.targets[row["target"]]
    key = f"{project.name}/{t.name}"
    if row["state"] not in ("applied", S.NEEDS_HUMAN):
        raise ConfigError(f"maint run {pid} is {row['state']}: the command never ran, nothing "
                          "to undo")
    pt = st.db.execute("SELECT * FROM restore_points WHERE id=? AND kind=? AND state='kept'",
                       (pid, KIND)).fetchone()
    if pt is None:
        raise ConfigError(f"the recovery point of maint run {pid} is gone (kept "
                          f"{PIN_KEEP // 86400} days)")
    _img, where = data_paths(platform, t)
    if not D.mounted(where):
        raise ConfigError(f"the data volume of {key} is not mounted (huta data ensure)")
    try:
        tfd = st.acquire(project.name, t.name, wait=300)
    except RuntimeError:
        raise ConfigError(f"{key} is busy (a release, backup or job); try again") from None
    try:
        try:
            dfd = st.acquire(project.name, DU.LOCK.format(t=t.name), wait=0)
        except RuntimeError:
            raise ConfigError(f"a data operation of {key} is running; try again") from None
        try:
            if RC._phase_file(platform, t).exists():
                raise ConfigError(f"a release or data operation of {key} was interrupted: "
                                  f"huta reconcile {t.project} {t.name} first")
            if RC.import_marker(platform, t).exists():
                raise ConfigError("a data import was interrupted: run huta data import again")
            if not remove_container(t):
                raise ConfigError(f"the maint container {container_name(t)} would not go away")
            return _undo_locked(platform, st, project, t, pid, pt, log)
        finally:
            os.close(dfd)
    finally:
        os.close(tfd)


def _undo_locked(platform, st, project, t, pid, pt, log) -> int:
    from . import dataop as DO
    marker = RC.stopped_marker(platform, t)
    by_operator = operator_stopped(platform, t)
    st.event("maint-undo", f"{pid}: start: the volume goes back to the copy pinned before the "
             "maint", pid, project.name, t.name)
    _phase(platform, t, pid, "stopping", op="maint-undo")
    # Stopped first, and marked so: an interrupted restore leaves a mixed volume that must not
    # serve (reconcile then keeps it stopped; the undo runs again).
    if not by_operator:
        _mark_stopped(platform, t, f"stopped for maint undo {pid}\n")
    try:
        DO._stop_all(t)
        _phase(platform, t, pid, "restoring", op="maint-undo")
        # By content: a file the maint rewrote with the same size and mtime is put back too.
        D.restore_pin(platform, project, t, Path(pt["path"]), pt["fingerprint"], log,
                      checksum=True)
    except Exception as e:  # noqa: BLE001 — recorded; the target stays stopped
        why = str(e) if isinstance(e, DO._Fail) else f"{type(e).__name__}: {e}"
        settle(platform, st, project, t, RC._phase_get(platform, t) or {}, log, why=why)
        raise ConfigError(f"the undo of maint run {pid} failed: {why}; run huta data undo "
                          f"{pid} again (until then the target stays stopped if the restore "
                          "had begun)") from None
    # Recorded before the marker goes: a crash from here on leaves a complete volume, and
    # settle starts the site rather than keeping it stopped with no phase to say why.
    _phase(platform, t, pid, "restored", op="maint-undo")
    st.event("maint-undo", f"{pid}: end: the volume is back to the copy pinned before the maint",
             pid, project.name, t.name)
    if not by_operator and not operator_stopped(platform, t):
        marker.unlink(missing_ok=True)
    RC._phase_clear(platform, t)
    RC.reconcile(platform, st, project, t, log)         # the routed slot starts, unless stopped
    log(f"{project.name}/{t.name}: the data is back as it was before maint run {pid}"
        + ("; the target stays stopped (huta stop; huta start starts it)" if by_operator
           else "; the site started"))
    return 0


# ------------------------------------------------------------------ views

def _row_line(r) -> str:
    plan = json.loads(r["plan"])
    return (f"{r['id']}  {time.strftime('%m-%d %H:%M', time.localtime(r['created']))}  "
            f"{r['state']:<11}  {plan.get('who', '?')}  {plan.get('name', '?')}")


def _why(st, r) -> str:
    return next((ev["msg"] for ev in st.events(r["id"], limit=20) if ev["kind"] == r["state"]),
                "")


def runs_lines(platform: Platform, st, project: Project, t: Target, limit: int = 20) -> list[str]:
    """The target's maint runs, newest first, with their outcome (huta data runs, huta maint)."""
    rows = st.db.execute("SELECT * FROM plans WHERE project=? AND target=? AND kind=? ORDER BY"
                         " created DESC LIMIT ?", (project.name, t.name, KIND, limit)).fetchall()
    lines = [f"{project.name}/{t.name} maint runs (newest first):"]
    for r in rows:
        lines.append(_row_line(r))
        if r["state"] == S.APPROVED:
            lines.append("    running (the site is stopped meanwhile)")
            continue
        why = _why(st, r)
        if why:
            lines.append(f"    {why[:400]}")
    if not rows:
        lines.append("(none)")
    return lines


def list_text(platform: Platform, st, project: Project, t: Target, box: bool) -> str:
    """`huta maint <p> <t>`: the live release's [[maint]], the grant and today's count, the
    recent runs."""
    from .datause import _fit
    key = f"{project.name}/{t.name}"
    rel, app = _live(st, t)
    lines = []
    if rel is None:
        lines.append(f"{key}: nothing is live (no [[maint]])")
    else:
        ms = entries(app)
        lines.append(f"{key} maint of the live release {rel['id']} ({rel['sha'][:12]}):")
        for m in ms:
            lines.append(f"  {m['name']}: {argv_text(m['cmd'])}")
            lines.append(f"      at most {_secs(m['timeout'])}, needs {room_text(m)} free"
                         + (f", component {m['component']}" if m.get("component") else ""))
        if not ms:
            lines.append("  (none: the live release's app.toml has no [[maint]])")
    n = st.db.execute("SELECT COUNT(*) FROM plans WHERE project=? AND target=? AND kind=? AND"
                      " created > ?", (project.name, t.name, KIND, time.time() - DAY)).fetchone()[0]
    if box:
        lines.append(("boxes may run them (data.maint)" if D.maint(t) else
                      "boxes may NOT run them (the registry's data.maint is off)")
                     + f"; {n} of {D.maint_per_day(t)} runs used in the last 24 hours; output "
                     + ("reaches the box (data.output)" if D.output(t) else
                        "stays on the host (data.output is off)"))
    else:
        lines.append(f"{n} runs in the last 24 hours (boxes: at most {D.maint_per_day(t)}, "
                     f"data.maint {'on' if D.maint(t) else 'off'}, data.output "
                     f"{'on' if D.output(t) else 'off'})")
    lines += [""] + runs_lines(platform, st, project, t, RECENT)
    return _fit("\n".join(lines))


def result_text(platform: Platform, st, project: Project, t: Target, pid: str,
                box: bool) -> str:
    """One run's outcome. The output (already through the log gate) for the operator, and for a
    box only with data.output = true; else exit, duration, free-space change and outcome."""
    from .datause import _fit, escape
    from .dataop import ID_RE
    row = st.plan_row(pid) if ID_RE.fullmatch(pid or "") else None
    if row is None or row["kind"] != KIND or (row["project"], row["target"]) != \
            (project.name, t.name):
        raise ConfigError(f"no maint run {pid} of {project.name}/{t.name}")
    plan = json.loads(row["plan"])
    lines = [f"{project.name}/{t.name} maint {plan['name']} run {pid} ({plan.get('who', '?')}, "
             f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(row['created']))}): {row['state']}"]
    if row["state"] == S.APPROVED:
        lines.append("still running: the site is stopped until it ends; ask again in a minute")
        return "\n".join(lines)
    why = _why(st, row)
    if why:
        lines.append(why[:1000])
    out = run_dir(platform, pid) / "output.txt"
    if box and not D.output(t):
        lines.append("output: kept on the host only (the registry's data.output is off); the "
                     f"operator reads it with huta data result {pid}")
        return "\n".join(lines)
    try:
        fd = os.open(out, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        lines.append("output: none kept" + (" (removed after 24 hours)"
                                             if time.time() - row["updated"] > OUTPUT_KEEP
                                             else ""))
        return "\n".join(lines)
    try:
        raw = b""
        while chunk := os.read(fd, 1 << 16):
            raw += chunk
            if len(raw) > OUT_MAX * 2:
                break
    finally:
        os.close(fd)
    text = raw.decode(errors="replace")
    lines.append("output (through the log gate):")
    lines += [escape(x) for x in text.splitlines()] or ["(empty)"]
    return _fit("\n".join(lines))


# ------------------------------------------------------------------ the sweep

def sweep(platform: Platform, registry: dict, st, now: float | None = None,
          log=lambda _m: None) -> int:
    """The monitor tick: an approved run whose unit is gone and that never recorded a phase is
    failed; outputs go after 24 hours; recovery points (and the run's directory) after 7 days.
    A busy target waits for the next tick. Returns the number of runs swept. Never raises for
    one run."""
    now = time.time() if now is None else now
    done = 0
    rows = st.db.execute("SELECT id, project, target, state, created, updated FROM plans"
                         " WHERE kind=?", (KIND,)).fetchall()
    for r in rows:
        pid, state = r["id"], r["state"]
        try:
            project = registry.get(r["project"])
            t = project.targets.get(r["target"]) if project else None
            d = run_dir(platform, pid)
            out = d / "output.txt"
            if state != S.APPROVED and out.exists() and now - r["updated"] > OUTPUT_KEEP:
                out.unlink(missing_ok=True)
            pinned = st.db.execute("SELECT 1 FROM restore_points WHERE id=? AND kind=? AND"
                                   " state='kept'", (pid, KIND)).fetchone()
            stale = state == S.APPROVED and now - r["created"] > 600
            old = state != S.APPROVED and now - r["updated"] > PIN_KEEP and (pinned or d.exists())
            if t is None or not (stale or old):
                continue
            if stale and run_lock_held(platform, pid):
                continue
            try:
                fd = st.acquire(r["project"], r["target"], wait=0)
            except RuntimeError:
                continue
            try:
                from . import datause as DU
                try:
                    dfd = st.acquire(r["project"], DU.LOCK.format(t=r["target"]), wait=0)
                except RuntimeError:
                    continue
                try:
                    if stale:
                        try:
                            ph = RC._phase_get(platform, t)
                        except RC.RecipeError:
                            ph = {"rid": pid}
                        if not (ph and ph.get("rid") == pid) \
                                and st.plan_row(pid)["state"] == S.APPROVED \
                                and not run_lock_held(platform, pid):
                            settle_approved(platform, st, project, t, pid, log)
                            done += 1
                    elif old:
                        D.drop_pin(platform, t, pid)
                        st.db.execute("UPDATE restore_points SET state='dropped' WHERE id=? AND"
                                      " kind=?", (pid, KIND))
                        if d.exists() and not d.is_symlink():
                            shutil.rmtree(d)
                        st.event("maint-undo", f"{pid}: the recovery point was removed after "
                                 f"{PIN_KEEP // 86400} days", pid, r["project"], r["target"])
                        log(f"maint run {pid}: recovery point removed after 7 days")
                        done += 1
                finally:
                    os.close(dfd)
            finally:
                os.close(fd)
        except Exception as e:  # noqa: BLE001 — the next tick tries again
            log(f"maint run {pid}: sweep failed: {type(e).__name__}")
    return done
