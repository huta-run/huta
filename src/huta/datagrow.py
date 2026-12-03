"""Growing a data volume with the owner's tap (docs/PLAN-data-grow.md, R2).

A box (`huta data grow <p> <t> <size>` over its transport) or the operator (the same command on
the host) asks; nothing changes until the owner approves. The request is checked (the target has
a volume and it is mounted, the registry's data.grow, the size is larger than the volume and at
most data.grow_max, the disk can hold it with the reserve, no other grow plan of the target is
open, at most PER_DAY requests per target in 24 h) and becomes a plan of kind `data-grow`: from,
to, who asked, the disk's figures. Telegram card `💾 DATA GROW`, button ✅ Grow, the usual 30
minutes, Reject and expiry.

Approving (cli._approve_plan → approve(), under the target lock, then the data lock
`_data-<t>` without waiting): the plan goes approved, then apply():

  1. the plan is checked again (the volume, data.grow, grow_max, the box's grant) and the room
     (data._check_room, the rule ensure uses): a refusal fails the plan with the reason;
  2. the approved size is written to <state>/data/<p>/<t>.grow.json (data.write_grow: root
     0600, atomic) BEFORE the image changes. From here the growth is committed: the size that
     counts (data.size_bytes) is the larger of the registry's data.size and this file, so
     every later `ensure` (each release, `huta data ensure`) grows to it too;
  3. data.grow_steps, the code ensure runs: the image file (truncate), the loop device
     (losetup -c), the filesystem (resize2fs), online, each step checked against what is there;
  4. the plan goes applied, event `data-grow`, the owner gets `💾 <p>/<t> data grown to …`.

The room check and the grow file are written under the host-wide admission lock
(data.admission: after the target and data locks, released before the grow steps), and room()
counts every volume's grow file, so two admissions on one disk never spend the same room. After
the grow steps the filesystem's size is checked (within data.FS_SLACK of the approved size);
any failure, expected or not, ends the plan `failed` with its reason.

Crash: an approved data-grow row whose process is gone (its target lock is free) is found by
reconcile (the generic loop over approved plans) and by the monitor tick's sweep. Neither
finishes it inline (resize2fs may take 30 minutes): each starts its recovery unit
`huta-datagrow_<p>_<t>` (`huta data run-op <id>`; one per target, systemd refuses a second),
which waits for the target and data locks (10 minutes for both together) and runs apply()
again. Its RuntimeMaxSec (UNIT_SECONDS, 50 minutes) covers the lock waits, the admission lock
(2 minutes), resize2fs (30 minutes) and a margin.
It is idempotent: a recorded grow file skips the re-checks (the growth is committed), and each
grow step looks at what is really there. A unit that dies leaves the row approved and the next
tick starts another. No phase file is needed: no step leaves the site in a state the release
flow must know about (the site keeps running throughout). The registry is never rewritten; `ensure` removes the grow file once the
registry's data.size is at or above it.
"""

from __future__ import annotations

import json
import os
import time

from . import data as D
from . import store as S
from .cfg import ConfigError, Platform, Project, Target, size_bytes
from .runtime import data_paths

KIND = "data-grow"
PLAN_TTL = 30 * 60                 # = cli.PLAN_TTL: the owner's 30 minutes
PER_DAY = 3                        # grow requests per target per 24 h (failed, rejected count)
HARD_MAX = D.GROW_HARD_MAX         # = the registry's cap on data.size
MIN_STEP = D.GROW_MIN_STEP         # a request adds at least 64 MiB (ext4 grows by whole groups)
LOCK_WAIT = 10 * 60                # a recovery unit waits this long for both locks together
# A recovery unit's RuntimeMaxSec: the lock waits, the admission lock (data.ADMISSION_WAIT),
# resize2fs (at most 30 minutes) and a margin of 8 minutes.
UNIT_SECONDS = LOCK_WAIT + D.ADMISSION_WAIT + 30 * 60 + 8 * 60
HUTA = "/usr/local/sbin/huta"
OPEN = (S.PLANNED, S.APPROVED)


def _refused(outcome: str, msg: str) -> ConfigError:
    e = ConfigError(msg)
    e.outcome = outcome
    return e


def _tell(platform: Platform, st, pid: str) -> None:
    from . import notify as N
    N.history(platform, st, pid, True, timeout=25)
    N.refresh_ask(platform, st, pid)


def open_plan(st, t: Target):
    return st.db.execute("SELECT * FROM plans WHERE project=? AND target=? AND kind=? AND"
                         " state IN (?, ?) ORDER BY created DESC LIMIT 1",
                         (t.project, t.name, KIND, *OPEN)).fetchone()


def _expire(platform: Platform, st, pid: str) -> None:
    from . import notify as N
    try:
        st.plan_transition(pid, S.PLANNED, S.SUPERSEDED, "approval expired (30 min)")
    except RuntimeError:
        return
    N.close_ask(platform, st, pid)
    _tell(platform, st, pid)


def limit(t: Target) -> int:
    """The largest size a grow request may ask for: data.grow_max, never above 512 GiB."""
    return D.grow_limit(t)


def current(platform: Platform, t: Target) -> int:
    """The volume's size now: its image file (0 before it is made)."""
    img, _where = data_paths(platform, t)
    try:
        return img.stat().st_size
    except FileNotFoundError:
        return 0


# ------------------------------------------------------------------ the request

def request(platform: Platform, st, project: Project, t: Target, size: str, who: str,
            box: str | None = None, transport: str | None = None, now: float | None = None) -> dict:
    """`huta data grow <p> <t> <size>` (a box, or the host): the checks and the plan.
    {"text", "plan"}. Nothing on the volume changes."""
    from . import datause as DU
    from . import dataop as DO
    now = time.time() if now is None else now
    key = f"{project.name}/{t.name}"
    if not t.data:
        raise _refused("no data", f"{key} has no data volume")
    if not D.grow_on(t):
        raise _refused("grow off", f"growing the data volume of {key} with huta data grow is "
                       "off (the registry's data.grow); ask the operator")
    try:
        want = size_bytes(size, "size", 64 << 20, HARD_MAX)
    except ConfigError:
        raise _refused("bad size", f"size {size!r}: a size like 4g or 1536m, at most "
                       f"{D.size_text(HARD_MAX)}") from None
    if box is not None:
        why = DO.authorized(platform, project, box, transport)
        if why:
            raise _refused("not authorized", f"{why}; ask the operator")
    img, where = data_paths(platform, t)
    have = current(platform, t)
    if not have or not D.mounted(where):
        raise _refused("not mounted", f"the data volume of {key} is not mounted; ask the "
                       f"operator (huta data ensure {t.project} {t.name})")
    counts = D.committed_size(platform, t)
    if want <= counts:
        raise _refused("not larger", f"{key} data is {D.gib_text(counts)} already; ask for a "
                       f"larger size (volumes never shrink)")
    if want < counts + MIN_STEP:
        raise _refused("too small", f"{key} data is {D.gib_text(counts)}; ask for at least "
                       f"{D.size_text(counts + MIN_STEP)} (a growth adds at least 64 MiB)")
    top = limit(t)
    if want > top:
        raise _refused("above max", f"{D.size_text(want)} is above the {D.gib_text(top)} this "
                       f"target may grow to with huta data grow (the registry's "
                       "data.grow_max); ask the operator")
    try:
        dfd = st.acquire(project.name, DU.LOCK.format(t=t.name), wait=0)
    except RuntimeError:
        raise _refused("busy", f"a data operation of {key} is running; try again") from None
    try:
        have_plan = open_plan(st, t)
        if have_plan is not None and have_plan["state"] == S.PLANNED \
                and now - have_plan["created"] > PLAN_TTL:
            _expire(platform, st, have_plan["id"])
            have_plan = open_plan(st, t)
        if have_plan is not None:
            what = ("is being applied" if have_plan["state"] == S.APPROVED else
                    "waits for the owner (it expires 30 minutes after it was made)")
            raise _refused("open plan", f"a grow plan of {key} is open: {have_plan['id']} "
                           f"{what}; the owner rejects or approves it first")
        n = st.db.execute("SELECT COUNT(*) FROM plans WHERE project=? AND target=? AND kind=?"
                          " AND created > ?", (project.name, t.name, KIND, now - 86400)
                          ).fetchone()[0]
        if n >= PER_DAY:
            raise _refused("rate", f"{key} had {n} grow requests in the last 24 hours (at most "
                           f"{PER_DAY}, failed and rejected ones count); try again later or ask "
                           "the operator")
        g = D.growth_need(platform, want, img)
        r, more = g if g else (D.room(platform, img.parent, exclude=img), 0)
        if r.free < r.need(more):
            raise _refused("no room", f"the host disk can't hold a {D.size_text(want)} volume: "
                           f"{D.room_text(r, more)}; free space on the host or ask the operator")
        u = D.usage(platform, t)
        lines = [f"{D.gib_text(have)} → {D.gib_text(want)} (cannot be shrunk later)"]
        if u:
            lines.append(f"used {u[0] / 2**30:.1f} of {u[1] / 2**30:.1f} GiB")
        lines += [f"host disk: {D.gib_text(r.free)} free, needs {D.gib_text(r.need(more))} with "
                  f"the {D.gib_text(r.reserve)} reserve",
                  f"asked by {who}",
                  "the volume grows online: the site keeps running"]
        plan = {"lines": lines, "from": have, "to": want, "size": D.size_text(want),
                "who": who, "box": box, "transport": transport,
                "disk": {"free": r.free, "need": r.need(more), "reserve": r.reserve,
                         "outstanding": r.outstanding},
                "used": list(u) if u else None}
        pid = st.new_plan(project.name, t.name, KIND, plan)
        st.event("data-grow-plan", f"{who}: grow {have} → {want} bytes; disk free {r.free}, "
                 f"needs {r.need(more)}", pid, project.name, t.name)
    finally:
        os.close(dfd)
    from . import notify as N
    _tell(platform, st, pid)
    N.ask_owner(platform, st, pid, PLAN_TTL)
    return {"text": "\n".join([
        f"{key} data grow {D.size_text(want)}",
        f"PLANNED: plan {pid} asks the owner to grow the volume {D.gib_text(have)} → "
        f"{D.gib_text(want)} (it can't be shrunk later)",
        f"host disk: {D.gib_text(r.free)} free, needs {D.gib_text(r.need(more))} with the "
        f"{D.gib_text(r.reserve)} reserve",
        f"the owner approves it in Telegram within 30 minutes (or huta approve {pid} on the "
        f"host); see it with huta data runs {t.project} {t.name}",
        "on approval the volume grows online: the site keeps running"]), "plan": pid}


# ------------------------------------------------------------------ approval

def recheck(platform: Platform, project: Project, t: Target, plan: dict) -> str | None:
    """Why the plan no longer holds (None: it does)."""
    from . import dataop as DO
    if not t.data:
        return "the target has no data volume any more"
    if not D.grow_on(t):
        return "huta data grow was turned off (data.grow) since planning"
    if plan["to"] > limit(t):
        return f"the registry's data.grow_max is {D.gib_text(limit(t))} now"
    if plan.get("box") is not None:
        why = DO.authorized(platform, project, plan["box"], plan.get("transport"))
        if why:
            return why
    return None


def approve(platform: Platform, st, project: Project, t: Target, pid: str, plan: dict,
            via: str, log) -> int:
    """cli._approve_plan for a data-grow plan: the caller holds the target lock and has checked
    the plan is planned and not expired. The data lock, then approved, then apply()."""
    from . import datause as DU
    from . import notify as N
    try:
        dfd = st.acquire(project.name, DU.LOCK.format(t=t.name), wait=0)
    except RuntimeError:
        raise ConfigError(f"a data operation of {project.name}/{t.name} is running; approve "
                          "again in a minute") from None
    try:
        st.plan_transition(pid, S.PLANNED, S.APPROVED, f"approved {via}")
        N.close_ask(platform, st, pid)
        _tell(platform, st, pid)
        state = apply(platform, st, project, t, pid, plan, log)
    finally:
        os.close(dfd)
    log(f"outcome: {state}")
    if state != "applied":
        raise ConfigError(f"the growth failed: {_why(st, pid, state)}")
    return 0


def _why(st, pid: str, state: str) -> str:
    return next((ev["msg"] for ev in st.events(pid, limit=10) if ev["kind"] == state), state)


def apply(platform: Platform, st, project: Project, t: Target, pid: str, plan: dict, log,
          by: str = "") -> str:
    """The approved plan's work (module docstring, steps 1-4). The caller holds the target lock
    and the data lock and the plan is approved. Idempotent. Every failure ends the plan
    `failed` with the reason. Returns the plan's state."""
    img, where = data_paths(platform, t)
    to = int(plan["to"])
    g = D.grown(platform, t) if t.data else None
    committed = g is not None and g["bytes"] >= to
    if not committed:
        try:
            # The room check and the grow file under the host-wide admission lock: from the
            # check until the commitment is durable (room() counts grow files).
            with D.admission(platform):
                why = recheck(platform, project, t, plan)
                if why is None and not D.mounted(where):
                    why = "the data volume is not mounted (huta data ensure)"
                if why is None:
                    D._check_room(platform, to, img)
                    D.write_grow(platform, t, to, pid)
        except Exception as e:  # noqa: BLE001 — before the grow file: nothing changed
            why = _text(e)
            if (D.grown(platform, t) or {}).get("bytes", 0) >= to:
                why = None                   # it was written after all (fsync of its directory)
        if why is not None:
            return _fail(platform, st, project, t, pid, f"{why}; nothing changed", log)
    try:
        if not D.mounted(where):
            raise D.DataError("the data volume is not mounted")
        said = D.grow_steps(img, where, to)
        fs = D.fs_size(where)
        if fs + D.FS_SLACK < to:
            raise D.DataError(f"the filesystem is {D.gib_text(fs)} after resize2fs, not "
                              f"{D.gib_text(to)}")
    except Exception as e:  # noqa: BLE001 — the grow file is there: the next ensure finishes
        return _fail(platform, st, project, t, pid,
                     f"{_text(e)}; the approved size {D.size_text(to)} is recorded, so the next "
                     f"huta data ensure {t.project} {t.name} (or release) finishes the growth",
                     log)
    st.plan_transition(pid, S.APPROVED, "applied",
                       f"data volume grown to {D.size_text(to)}" + by)
    st.event("data-grow", f"{pid}: grown to {to} bytes ({', '.join(said) or 'already there'})"
             + by, pid, project.name, t.name)
    from . import notify as N
    import html
    N.send(platform, st, html.escape(f"💾 {project.name}/{t.name} data grown to "
                                     f"{D.gib_text(to)}", quote=False))
    _tell(platform, st, pid)
    log(f"{project.name}/{t.name}: data volume grown to {D.size_text(to)}")
    return "applied"


def _text(e: Exception) -> str:
    return str(e) if isinstance(e, (D.DataError, ConfigError)) and str(e) \
        else f"{type(e).__name__}: {e}"


def _fail(platform, st, project, t, pid: str, msg: str, log) -> str:
    st.plan_transition(pid, S.APPROVED, "failed", msg[:1000])
    st.event("data-grow", f"{pid}: failed: {msg}"[:1000], pid, project.name, t.name)
    from . import notify as N
    import html
    N.send(platform, st, html.escape(f"💾 {project.name}/{t.name} data grow {pid} failed: "
                                     f"{msg}"[:900], quote=False))
    _tell(platform, st, pid)
    log(f"{project.name}/{t.name}: data grow {pid} failed: {msg}")
    return "failed"


# ------------------------------------------------------------------ recovery

def unit_name(t: Target) -> str:
    """One recovery unit per target: systemd refuses a second while one runs."""
    return f"huta-datagrow_{t.project}_{t.name}"


def _start_unit(platform: Platform, t: Target, pid: str) -> str | None:
    """systemd-run the recovery of plan pid (`huta data run-op <id>`, up to 45 minutes: a
    resize2fs may take 30). None when it started; else why not (a unit of the target still
    running is one reason: the next tick tries again)."""
    import subprocess
    argv = ["systemd-run", f"--unit={unit_name(t)}", "--collect", "--quiet",
            f"--property=RuntimeMaxSec={UNIT_SECONDS}", HUTA, "data", "run-op", pid]
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=30, cwd="/")
    except (OSError, subprocess.TimeoutExpired) as e:
        return type(e).__name__
    return None if r.returncode == 0 else ((r.stderr or r.stdout or "").strip()[-300:]
                                           or f"exit {r.returncode}")


def settle_approved(platform: Platform, st, project: Project, t: Target, pid: str, log) -> None:
    """reconcile's generic loop and the sweep, for an approved data-grow plan whose process is
    gone: never finished inline (a resize2fs may take 30 minutes, longer than a monitor tick
    or a release should wait). It starts the plan's recovery unit, which waits for the
    target and data locks and runs apply() again (run_unit)."""
    why = _start_unit(platform, t, pid)
    if why is None:
        st.event("data-grow", f"{pid}: interrupted; its recovery runs in {unit_name(t)}", pid,
                 project.name, t.name)
        log(f"data grow {pid}: interrupted; finished by the unit {unit_name(t)}")
    else:
        log(f"data grow {pid}: its recovery unit did not start ({why}); the next tick tries "
            "again")


def run_unit(platform: Platform, registry: dict, st, pid: str, log) -> int:
    """`huta data run-op <id>` for a data-grow plan: the recovery unit. Waits for the target
    lock, then the data lock, and finishes the plan if it is still approved."""
    from . import datause as DU
    row = st.plan_row(pid)
    if row is None or row["kind"] != KIND:
        raise ConfigError(f"no data grow plan {pid}")
    if row["state"] != S.APPROVED:
        log(f"data grow {pid} is {row['state']}: nothing to do")
        return 0
    project = registry.get(row["project"])
    t = project.targets.get(row["target"]) if project else None
    end = time.monotonic() + LOCK_WAIT          # one deadline for both lock waits
    try:
        tfd = st.acquire(row["project"], row["target"], wait=LOCK_WAIT)
    except RuntimeError:
        log(f"data grow {pid}: the target stayed busy; the next tick tries again")
        return 1
    try:
        try:
            dfd = st.acquire(row["project"], DU.LOCK.format(t=row["target"]),
                             wait=max(0.0, end - time.monotonic()))
        except RuntimeError:
            log(f"data grow {pid}: a data operation stayed busy; the next tick tries again")
            return 1
        try:
            row = st.plan_row(pid)
            if row["state"] != S.APPROVED:
                return 0
            if t is None:
                st.plan_transition(pid, S.APPROVED, "failed", "the target is no longer in the "
                                   "registry; nothing changed")
                return 1
            state = apply(platform, st, project, t, pid, json.loads(row["plan"]), log,
                          by=" (finished after an interruption)")
            log(f"data grow {pid}: {state}")
            return 0 if state == "applied" else 1
        finally:
            os.close(dfd)
    finally:
        os.close(tfd)


def sweep(platform: Platform, registry: dict, st, now: float | None = None,
          log=lambda _m: None) -> int:
    """The monitor tick: a planned data-grow past 30 minutes is superseded; an approved one
    whose process is gone (its target lock is free) gets its recovery unit (settle_approved).
    Returns the number of plans acted on. Never raises for one plan."""
    now = time.time() if now is None else now
    done = 0
    rows = st.db.execute("SELECT id, project, target, state, created FROM plans WHERE kind=?"
                         " AND state IN (?, ?)", (KIND, *OPEN)).fetchall()
    for r in rows:
        pid = r["id"]
        try:
            if r["state"] == S.PLANNED and now - r["created"] <= PLAN_TTL:
                continue
            project = registry.get(r["project"])
            t = project.targets.get(r["target"]) if project else None
            try:
                fd = st.acquire(r["project"], r["target"], wait=0)
            except RuntimeError:
                continue                     # an approval or its recovery holds it
            try:
                if r["state"] == S.PLANNED:
                    _expire(platform, st, pid)
                elif t is None:
                    st.plan_transition(pid, S.APPROVED, "failed", "the target is no longer in "
                                       "the registry; nothing changed")
                else:
                    settle_approved(platform, st, project, t, pid, log)
                done += 1
            finally:
                os.close(fd)
        except Exception as e:  # noqa: BLE001 — the next tick tries again
            log(f"data grow {pid}: sweep failed: {type(e).__name__}: {e}"[:500])
    return done


# ------------------------------------------------------------------ views

def runs_lines(st, project: Project, t: Target) -> list[str]:
    """huta data runs: the target's grow plans, newest first."""
    rows = st.db.execute("SELECT * FROM plans WHERE project=? AND target=? AND kind=? ORDER BY"
                         " created DESC LIMIT 10", (project.name, t.name, KIND)).fetchall()
    lines = [f"{project.name}/{t.name} grow plans (newest first):"]
    for r in rows:
        plan = json.loads(r["plan"])
        lines.append(f"{r['id']}  {time.strftime('%m-%d %H:%M', time.localtime(r['created']))}  "
                     f"{r['state']:<11}  {plan.get('who', '?')}  {D.gib_text(plan['from'])} → "
                     f"{D.gib_text(plan['to'])}")
        if r["state"] == S.PLANNED:
            lines.append("    waits for the owner until " + time.strftime(
                "%H:%M", time.localtime(r["created"] + PLAN_TTL)))
        elif r["state"] != S.APPROVED:
            why = _why(st, r["id"], r["state"])
            if why and why != r["state"]:
                lines.append(f"    {why[:400]}")
    if not rows:
        lines.append("(none)")
    return lines


def size_note(platform: Platform, t: Target) -> str:
    """huta data status's size: `12g (grown by plan <id> on <date>; the registry says 2g)`."""
    g = D.grown(platform, t)
    if g is None or g["bytes"] <= t.data["bytes"]:
        return t.data["size"]
    when = time.strftime("%Y-%m-%d", time.localtime(g.get("at") or 0))
    return (f"{D.size_text(g['bytes'])} (grown by plan {g.get('plan', '?')} on {when}; the "
            f"registry says {t.data['size']})")
