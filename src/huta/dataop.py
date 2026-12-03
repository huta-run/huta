"""Deletes outside the cleanable directories, with the owner's tap and an undo
(docs/PLAN-data-files.md, D3).

A box's `huta data rm|prune` whose paths all lie outside the live release's `[state]
cleanable` directories (registry data.rm, default true) doesn't delete. The host walks the
request first, in datafs's confined child, and writes a manifest: each entry's exact path, type,
dev, ino, size and mtime_ns, at most 20 000 entries. It is a root-only file,
<state>/dataops/<id>/manifest.json, and its sha256 goes in a plan of kind `data-rm` with the
counts, the three largest paths (through the name gate), the requesting box, the live release
and the request. One open data-rm plan per target. The owner approves it in Telegram (✅/❌, 30
minutes) or with `huta approve <id>` on the host.

Approving (cli._approve_plan → approve(), under the target lock) checks the plan again (the live
release, data.rm, the box's grant, [backup], the manifest's hash) and starts the work in its own
transient unit, `huta-dataop_<p>_<t>` running the hidden `huta data run-op <id>`, so neither the
Telegram press unit's 20 minutes nor the pull intake waits for it. The unit takes the plan's run
lock (<state>/dataops/<id>/run.lock) first, then the target lock (a running job, backup or
release finishes first), then the data lock `_data-<t>`. Approve waits until the run lock is
held, so from then on reconcile knows the plan is in hand: an approved data-rm plan whose run
lock is free and that has no phase is failed (nothing was deleted). The unit:

  a. records the phase stage `data-op` (op rm, the plan id, the step) before any change;
  b. stops every running container of the target (the stopped marker is respected: if the
     operator had stopped it, it stays stopped) and checks no job runs;          step "stopped"
  c. checks the backup directory has room for the manifest's bytes plus slack;
  d. copies every entry that still matches into <backup dir>/<p>/<t>/undo/<id>/files/, as the
     project's uid, through fds (datafs.copy_aside), fsynced; the list of copied entries is a
     root-only file next to the manifest;                                        step "copied"
  e. unlinks only entries that were copied and still match (datafs.delete_exact: the D2
     deleter's ancestry check, the copy's presence checked before each unlink), directories
     last when empty;                                     step "deleting", then "deleted"
  f. starts what it stopped, records step "started", moves the plan approved → applied with
     the counts, clears the phase, and edits the plan's Telegram message.

Any failure in the unit settles the same way a crash does (settle()): before the first unlink
the partial undo copy is removed and the plan is failed; once deleting began, needs-human (the
undo copy holds every matched file); with the delete done, applied. A delete is never resumed.
Then reconcile starts the routed slot. The unit's ExecStopPost (`run-op <id> --finish`) runs
that recovery when the unit itself was killed (RuntimeMaxSec, a crash).

`huta data undo <id>` (the operator, on the host) puts the copies back where nothing exists
under that name now, under the same locks with the site stopped, and lists what it skipped. It
records the phase stage `data-op` with op undo (an interrupted undo is just run again: it skips
what is back). Undo copies and manifests are kept 7 days after the delete, then the monitor
tick's sweep removes them (an event says so).
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from . import data as D
from . import datafs as F
from . import recipe as RC
from . import store as S
from .cfg import ConfigError, Platform, Project, Target
from .runtime import data_paths

KIND = "data-rm"
PLAN_TTL = 30 * 60                 # = cli.PLAN_TTL: the owner's 30 minutes
UNDO_KEEP = 7 * 86400              # an undo copy is kept this long after the delete
JOB_WAIT = 30 * 60                 # the unit waits this long for a running job or backup
START_WAIT = 30                    # approve waits this long for the unit to take its run lock
RUNTIME = JOB_WAIT + F.COPY_SECONDS + F.DELETE_SECONDS + 600   # the unit's RuntimeMaxSec
HUTA = "/usr/local/sbin/huta"
ID_RE = re.compile(r"[0-9a-f]{8}")
SHOWN_PATHS = 10                   # paths listed in the Telegram message
OPEN = (S.PLANNED, S.APPROVED)
BEFORE_DELETE = (None, "stopping", "stopped", "copying", "copied")


def room_needed(size: int) -> int:
    """Free space the backup directory must have for a copy of `size` bytes: the bytes plus
    5 % and 256 MiB (the backups that share the disk must keep working)."""
    return size + size // 20 + (256 << 20)


def backup_free(platform: Platform) -> int:
    """Free bytes where the undo copies go (the backup directory, or the nearest parent that
    exists before the first copy makes it)."""
    p = Path(platform.backup["dir"])
    while not p.exists() and p != p.parent:
        p = p.parent
    return shutil.disk_usage(p).free


def unit_name(t: Target) -> str:
    return f"huta-dataop_{t.project}_{t.name}"


def ops_dir(platform: Platform, pid: str) -> Path:
    if not ID_RE.fullmatch(pid):
        raise ConfigError(f"bad plan id {pid!r}")
    return platform.state_dir / "dataops" / pid


def undo_dir(platform: Platform, project: str, target: str, pid: str) -> Path:
    """<backup dir>/<p>/<t>/undo/<id>: root-only; its files/ is the project's (the confined
    child writes and reads the copies there, as the project's uid)."""
    if not ID_RE.fullmatch(pid):
        raise ConfigError(f"bad plan id {pid!r}")
    return Path(platform.backup["dir"]) / project / target / "undo" / pid


def _human(n) -> str:
    from .datause import human
    return human(n)


def _n(n: int) -> str:
    return f"{n:,}".replace(",", " ")


def _refused(outcome: str, msg: str) -> ConfigError:
    e = ConfigError(msg)
    e.outcome = outcome
    return e


def _tell(platform: Platform, st, pid: str) -> None:
    """The plan's Telegram history message (and the owner's DM), edited in place; never fails
    (= cli.tell, without importing the CLI)."""
    from . import notify as N
    N.history(platform, st, pid, True, timeout=25)
    N.refresh_ask(platform, st, pid)


def _write_new(path: Path, data: bytes) -> None:
    """A root-only file huta writes once: O_EXCL, 0600, fsynced, its directory too."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view):]
        os.fsync(fd)
    finally:
        os.close(fd)
    dfd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)


def _read(path: Path, limit: int = F.MANIFEST_ANSWER) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        out = bytearray()
        while chunk := os.read(fd, 1 << 20):
            out += chunk
            if len(out) > limit:
                raise ConfigError(f"{path.name} is larger than {limit} bytes")
        return bytes(out)
    finally:
        os.close(fd)


def load_manifest(platform: Platform, pid: str, sha256: str) -> list[dict]:
    """The plan's manifest entries, if the file still has the hash the plan recorded."""
    try:
        raw = _read(ops_dir(platform, pid) / "manifest.json")
    except OSError:
        raise ConfigError("the manifest file is gone") from None
    if hashlib.sha256(raw).hexdigest() != sha256:
        raise ConfigError("the manifest changed since planning")
    m = json.loads(raw)
    return m["entries"]


def load_copied(platform: Platform, pid: str) -> list[int]:
    try:
        return [int(i) for i in json.loads(_read(ops_dir(platform, pid) / "copied.json"))]
    except (OSError, ValueError, TypeError):
        return []


def open_plan(st, t: Target):
    return st.db.execute("SELECT * FROM plans WHERE project=? AND target=? AND kind=? AND"
                         " state IN (?, ?) ORDER BY created DESC LIMIT 1",
                         (t.project, t.name, KIND, *OPEN)).fetchone()


def _expire(platform: Platform, st, pid: str) -> None:
    """A planned data-rm past its 30 minutes: superseded, its buttons retired."""
    from . import notify as N
    try:
        st.plan_transition(pid, S.PLANNED, S.SUPERSEDED, "approval expired (30 min)")
    except RuntimeError:
        return
    N.close_ask(platform, st, pid)
    _tell(platform, st, pid)


# ------------------------------------------------------------------ the request (a box)

def request(platform: Platform, st, project: Project, t: Target, action: str,
            paths: list[str], age: int | None, glob: str | None, dry_run: bool, who: str,
            box: str | None, transport: str | None = None) -> dict:
    """A box's rm or prune whose paths all lie outside the live release's cleanable
    directories: the walk, the manifest and the plan (module docstring). {"text", "cut"}.
    Takes the data lock (no waiting) for the walk; nothing on the volume changes."""
    from . import datause as DU
    key = f"{project.name}/{t.name}"
    if not D.rm(t):
        raise _refused("rm off", f"deletes outside the cleanable directories are off for {key} "
                       "(the registry's data.rm); ask the operator")
    if not platform.backup:
        raise _refused("no backup", "nowhere to copy the files aside; ask the operator")
    why = authorized(platform, project, box, transport)
    if why:
        raise _refused("not authorized", f"{why}; ask the operator")
    live = st.live(project.name, t.name)
    if not live:
        raise _refused("nothing live", f"nothing is live for {key}: a delete plan is checked "
                       "against the live release")
    _img, where = data_paths(platform, t)
    if not D.mounted(where):
        raise _refused("not mounted", f"the data volume of {key} is not mounted; ask the "
                       f"operator (huta data ensure {t.project} {t.name})")
    try:
        dev = D.volume_dev(where)
    except (D.DataError, OSError):
        raise _refused("not the volume", f"the data volume of {key} is not its loop mount; "
                       "ask the operator") from None
    try:
        dfd = st.acquire(project.name, DU.LOCK.format(t=t.name), wait=0)
    except RuntimeError:
        raise _refused("busy", f"a data operation of {key} is running; try again") from None
    try:
        return _request_locked(platform, st, project, t, action, paths, age, glob, dry_run,
                               who, box, live["release_id"], where, dev, transport)
    finally:
        os.close(dfd)


def _request_locked(platform, st, project, t, action, paths, age, glob, dry_run, who, box,
                    rid, where, dev, transport) -> dict:
    from . import datause as DU
    key = f"{project.name}/{t.name}"
    if RC._phase_file(platform, t).exists():
        raise _refused("phase", f"a release or data operation of {key} was interrupted; the "
                       f"operator runs huta reconcile {t.project} {t.name} first")
    if RC.import_marker(platform, t).exists():
        raise _refused("import", f"a data import of {key} was interrupted; the operator runs "
                       "huta data import again first")
    if not dry_run:
        have = open_plan(st, t)
        if have is not None and have["state"] == S.PLANNED \
                and time.time() - have["created"] > PLAN_TTL:
            _expire(platform, st, have["id"])
            have = open_plan(st, t)
        if have is not None:
            what = ("is being applied" if have["state"] == S.APPROVED else
                    "waits for the owner (it expires 30 minutes after it was made)")
            raise _refused("open plan", f"a delete plan of {key} is open: {have['id']} {what}; "
                           f"one at a time (huta data runs {t.project} {t.name})")
    items, _used = DU._plan_items(t, paths, action, [], host=True)
    rels = [it["rel"] for it in items]
    namer = DU.Namer(platform, project, t)
    t0 = time.monotonic()
    try:
        m = F.manifest(where, action, rels, older_than=age, glob=glob, uid=project.uid, dev=dev)
    except F.DataFsError as e:
        if str(e) == "timeout":
            raise _refused("timeout", f"the data volume of {key} did not answer in "
                           f"{F.SECONDS + F.SLACK} s (a backup may have it frozen); try again "
                           "in a minute") from None
        raise _refused("too many" if str(e) == F.TOO_MANY else "walk refused", str(e)) from None
    took = time.monotonic() - t0
    entries = m["entries"]
    files = [e for e in entries if e["t"] != "d"]
    ndirs = len(entries) - len(files)
    alloc = sum(e["blocks"] * 512 for e in files)
    size = sum(e["size"] for e in files)
    biggest = sorted(files, key=lambda e: (-e["blocks"], e["p"]))
    shown = ", ".join(namer(p) for p in paths[:5]) + (f" and {len(paths) - 5} more"
                                                     if len(paths) > 5 else "")
    if action == "prune":
        shown += f", older than {DU._age(age)}" + (f", names {namer(glob)!r}" if glob else "")
    head = f"{key} data {action}{' --dry-run' if dry_run else ''}: {shown}"
    notes = _walk_notes(m)
    if not entries:
        raise _refused("nothing", "\n".join(
            [head, "nothing to delete: " + ("none of the paths exist" if m["missing"] == len(rels)
                                            else "nothing there matches")] + notes))
    counts = (f"{_n(len(files))} files and {_n(ndirs)} directories, {_human(alloc)} allocated")
    if dry_run:
        st.event(f"data-{action}", f"{who}: dry run outside cleanable: {len(files)} files, "
                 f"{ndirs} dirs, {alloc} bytes, {took:.1f} s", None, project.name, t.name)
        return {"text": DU._fit("\n".join(
            [head, "DRY RUN: no plan was made",
             f"outside the live release's cleanable directories: {counts}",
             "without --dry-run this asks the owner to delete them (one tap in Telegram); on "
             "approval the site stops, the files are copied aside and deleted, and the site "
             "starts again"] + notes)), "cut": False}
    free = backup_free(platform)
    if free < room_needed(size):
        raise _refused("no room", f"the backup directory has {_human(free)} free, too little "
                       f"to copy {_human(size)} aside; ask the operator")
    pid = st.new_id()
    d = ops_dir(platform, pid)
    d.parent.mkdir(mode=0o700, exist_ok=True)
    d.mkdir(mode=0o700)
    raw = json.dumps({"v": 1, "id": pid, "project": project.name, "target": t.name,
                      "entries": entries}, sort_keys=True, ensure_ascii=True).encode()
    _write_new(d / "manifest.json", raw)
    digest = hashlib.sha256(raw).hexdigest()
    largest = [namer(e["p"]) for e in biggest[:3]]
    plan = {"lines": _lines(t, pid, who, action, paths, age, glob, namer, files, ndirs, alloc,
                            biggest, digest, m),
            "manifest_sha256": digest, "files": len(files), "dirs": ndirs, "bytes": alloc,
            "size": size, "largest": largest, "box": box, "transport": transport, "who": who,
            "live": rid,
            "request": {"action": action, "paths": list(paths), "older_than": age,
                        "glob": glob},
            "other": m["other"], "missing": m["missing"]}
    st.new_plan(project.name, t.name, KIND, plan, pid=pid)
    st.event("data-rm-plan", f"{who}: {action} outside cleanable: {len(files)} files, {ndirs} "
             f"dirs, {alloc} bytes, manifest {digest[:12]}, {took:.1f} s", pid, project.name,
             t.name)
    from . import notify as N
    _tell(platform, st, pid)
    N.ask_owner(platform, st, pid, PLAN_TTL)
    return {"text": DU._fit("\n".join(
        [head,
         f"PLANNED: plan {pid} asks the owner to delete {counts}: they are outside the live "
         "release's cleanable directories",
         f"manifest sha256 {digest[:12]}…",
         f"the owner approves it in Telegram within 30 minutes (or huta approve {pid} on the "
         f"host); see it with huta data runs {t.project} {t.name}",
         "on approval the site stops, every listed file that is unchanged is copied aside "
         "(the operator can put them back for 7 days: huta data undo), deleted, and the site "
         "starts again"] + notes)), "cut": False, "plan": pid}


def _walk_notes(m: dict) -> list[str]:
    notes = []
    if m["missing"]:
        notes.append(f"{m['missing']} of the paths were not there")
    if m["other"]:
        notes.append(f"{m['other']} entries are not files, symlinks or directories (fifos, "
                     "sockets, devices): never listed, so their directories stay")
    if m["other_fs"]:
        notes.append(f"{m['other_fs']} directories on another filesystem were skipped")
    if m["deep"]:
        notes.append(f"{m['deep']} directories nested deeper than {F.MAX_NEST} were skipped")
    errs = sum(m["errors"].values())
    if errs:
        notes.append(f"{errs} entries could not be read ("
                     + ", ".join(f"{n} {k}" for k, n in sorted(m["errors"].items()))
                     + "): left alone, with their directories")
    return [f"note: {n}" for n in notes]


def _cut(name: str, n: int) -> str:
    return name if len(name) <= n else name[:n - 1] + "…"


def _lines(t, pid, who, action, paths, age, glob, namer, files, ndirs, alloc, biggest, digest,
           m) -> list[str]:
    """The Telegram plan: one ⚠️ line (render_plan puts it first), then who asked and the
    largest paths. Every name passed the gate (and \\u escapes); render_plan HTML-escapes."""
    from . import datause as DU
    largest = ", ".join(_cut(namer(e["p"]), 40) for e in biggest[:3])
    more = ", …" if len(biggest) > 3 else ""
    lines = [f"⚠️ DATA DELETE {t.project} → {t.name}: {_n(len(files))} files, {_human(alloc)}, "
             f"largest {largest}{more}; manifest {digest[:12]}; the site stops for the delete; "
             f"the files are copied aside first (undo: huta data undo {pid})"]
    req = ", ".join(_cut(namer(p), 80) for p in paths[:3]) + (
        f" and {len(paths) - 3} more" if len(paths) > 3 else "")
    if action == "prune":
        req += f" older than {DU._age(age)}" + (f", names {_cut(namer(glob), 40)!r}" if glob else "")
    lines.append(f"asked by {who}: {action} {req}"
                 + (f" · and {_n(ndirs)} directories left empty" if ndirs else ""))
    for e in biggest[:SHOWN_PATHS]:
        lines.append(f"{_cut(namer(e['p']), 200)} · {_human(e['blocks'] * 512)}")
    if len(biggest) > SHOWN_PATHS:
        lines.append(f"… and {_n(len(biggest) - SHOWN_PATHS)} more (the manifest lists all)")
    return lines


# ------------------------------------------------------------------ approval (the owner)

def _lock_path(platform: Platform, pid: str) -> Path:
    return ops_dir(platform, pid) / "run.lock"


def run_lock_held(platform: Platform, pid: str) -> bool:
    """The plan's unit holds its run lock (it takes it first and keeps it to the end)."""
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


def _start_unit(platform: Platform, t: Target, pid: str) -> str | None:
    """systemd-run the plan's unit (as snapdeliver._start starts a prepare). None when it
    started; else why not."""
    argv = ["systemd-run", f"--unit={unit_name(t)}", "--collect", "--quiet",
            f"--property=RuntimeMaxSec={RUNTIME}",
            f"--property=ExecStopPost=-{HUTA} data run-op {pid} --finish",
            HUTA, "data", "run-op", pid]
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=30, cwd="/")
    except (OSError, subprocess.TimeoutExpired) as e:
        return type(e).__name__
    return None if r.returncode == 0 else ((r.stderr or r.stdout or "").strip()[-300:]
                                           or f"exit {r.returncode}")


def authorized(platform: Platform, project: Project, box: str | None,
               transport: str | None) -> str | None:
    """Why this box may not have a delete of the project now, or None: still one of the
    project's boxes, and still reachable the way it asked (pull: the configured container;
    push: still enrolled, its key and registry login in place). As snapdeliver._authorized."""
    from . import accounts as A
    from .cfg import BOX_RE
    if not box or box not in project.boxes:
        return f"box {box} is no longer granted {project.name}"
    if transport == "pull":
        if not platform.pull or box != platform.pull.get("container"):
            return f"box {box} is not the configured pull container"
    elif transport == "push":
        if not platform.push or not BOX_RE.match(box):
            return "there is no push transport on this host"
        if not (A.HOME_ROOT / box / ".ssh" / "authorized_keys").is_file() \
                or not (platform.secrets_dir / "registry" / box).is_file():
            return f"box {box} is no longer enrolled (huta revoke)"
    else:
        return f"the plan records no transport the box asked over ({transport!r})"
    return None


def recheck(platform: Platform, st, project: Project, t: Target, plan: dict) -> str | None:
    """Why the plan no longer holds (None: it does). Under the target lock."""
    live = st.live(project.name, t.name)
    if (live["release_id"] if live else None) != plan["live"]:
        return "a release went live since the delete was planned"
    if not D.rm(t):
        return "deletes outside cleanable directories were turned off (data.rm) since planning"
    why = authorized(platform, project, plan.get("box"), plan.get("transport"))
    if why:
        return why
    if not platform.backup:
        return "nowhere to copy the files aside (no [backup] on the host)"
    return None


def approve(platform: Platform, st, project: Project, t: Target, pid: str, plan: dict,
            via: str, log) -> int:
    """cli._approve_plan for a data-rm plan: the caller holds the target lock and has checked
    the plan is planned and not expired. Re-check, approve, start the unit, wait until it holds
    the plan's run lock."""
    from . import notify as N
    stale = recheck(platform, st, project, t, plan)
    if stale is None:
        try:
            load_manifest(platform, pid, plan["manifest_sha256"])
        except (ConfigError, ValueError, KeyError) as e:
            stale = str(e)
    if stale:
        st.plan_transition(pid, S.PLANNED, S.SUPERSEDED, stale)
        N.close_ask(platform, st, pid)
        _tell(platform, st, pid)
        _remove(platform, t.project, t.name, pid)
        raise ConfigError(f"{stale}; ask for the delete again")
    st.plan_transition(pid, S.PLANNED, S.APPROVED, f"approved {via}")
    N.close_ask(platform, st, pid)
    _tell(platform, st, pid)
    # The lock file exists before the unit starts, so the wait below can tell "held".
    os.close(os.open(_lock_path(platform, pid), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600))
    why = _start_unit(platform, t, pid)
    end = time.monotonic() + START_WAIT
    while why is None and not run_lock_held(platform, pid):
        if time.monotonic() > end:
            why = f"it held no run lock after {START_WAIT} s"
            break
        time.sleep(0.2)
    if why is not None:
        if st.plan_row(pid)["state"] == S.APPROVED and not run_lock_held(platform, pid):
            st.plan_transition(pid, S.APPROVED, "failed",
                               f"the delete did not start ({why}); nothing was deleted")
            st.event("data-op-end", f"{pid}: did not start; nothing was deleted", pid,
                     project.name, t.name)
            _tell(platform, st, pid)
        raise ConfigError(f"the delete did not start: {why}")
    log(f"approved; the delete runs in its own unit {unit_name(t)} (the site stops meanwhile). "
        f"huta data runs {t.project} {t.name} shows its outcome")
    return 0


# ------------------------------------------------------------------ the unit

class _Fail(Exception):
    """A refusal inside the unit: the plan fails with this text."""


def run_op(platform: Platform, registry: dict, st, pid: str, log, finish: bool = False) -> int:
    """`huta data run-op <id>`: the approved plan's work (module docstring). --finish (the
    unit's ExecStopPost): when the unit ended with the plan still approved or its phase still
    recorded, reconcile the target now (it settles the plan and starts the routed slot)."""
    row = st.plan_row(pid) if ID_RE.fullmatch(pid or "") else None
    if row is not None and row["kind"] == "maint":
        from . import maint as M            # a [[maint]] run's unit (D4)
        return M.run_unit(platform, registry, st, pid, log, finish=finish)
    if row is not None and row["kind"] == "data-grow" and not finish:
        from . import datagrow as DG        # an interrupted growth's recovery unit
        return DG.run_unit(platform, registry, st, pid, log)
    if row is None or row["kind"] != KIND:
        raise ConfigError(f"no data delete plan {pid}")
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
            raise ConfigError(f"plan {pid} runs already") from None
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


def _finish(platform, st, project, t, pid, log) -> int:
    try:
        ph = RC._phase_get(platform, t)
    except RC.RecipeError:
        ph = None
    mine = bool(ph and ph.get("stage") == "data-op" and ph.get("rid") == pid)
    flag = ops_dir(platform, pid) / "needs-start"
    if not mine and st.plan_row(pid)["state"] != S.APPROVED and not flag.exists():
        return 0
    with st.lock(project.name, t.name, wait=600):
        RC.reconcile(platform, st, project, t, log)
    flag.unlink(missing_ok=True)
    return 0


def _write_flag(platform, pid: str, name: str) -> None:
    try:
        os.close(os.open(ops_dir(platform, pid) / name, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW
                         | os.O_CLOEXEC, 0o600))
    except OSError:
        pass


def _fail_unstarted(platform, st, project, t, pid, why: str) -> None:
    """Nothing was changed: the plan fails (if nobody decided it meanwhile)."""
    if st.plan_row(pid)["state"] != S.APPROVED:
        return
    st.plan_transition(pid, S.APPROVED, "failed", f"{why}; nothing was deleted")
    st.event("data-op-end", f"{pid}: failed before it started; nothing was deleted", pid,
             project.name, t.name)
    _tell(platform, st, pid)


def _phase(platform, t, pid: str, step: str, **more) -> None:
    RC._phase_set(platform, t, v=RC.PHASE_VERSION, stage="data-op", op=more.pop("op", "rm"),
                  rid=pid, step=step, **more)


def _stop_all(t: Target) -> list[str]:
    """Stop every running container of the target (the writers); their ids."""
    stopped = []
    for _slot, members in RC.slot_members(t).items():
        for c in members.values():
            if c["running"]:
                RC.stop_container(c["id"])
                stopped.append(c["id"])
    if any(c["running"] for m in RC.slot_members(t).values() for c in m.values()):
        raise _Fail("a container of the target would not stop")
    if RC.jobs_running(t):
        raise _Fail("a job of the target is running")
    return stopped


def _start(platform, st, project, t, stopped: list[str]) -> str:
    """Start what the delete stopped, unless the operator had stopped the target (huta stop).
    A note for the outcome when the site doesn't report healthy (the delete stands)."""
    from . import spec as SP
    if RC.stopped_marker(platform, t).exists():
        return "; the target stays stopped (huta stop; huta start starts it)"
    for cid in stopped:
        RC.start_container(cid)
    live = st.live(project.name, t.name)
    if not stopped or not live:
        return ""
    rel = st.release(live["release_id"])
    try:
        RC.wait_health(t.slots[RC.SLOTS.index(live["slot"])], SP.health(json.loads(
            rel["app_toml"])), rel["sha"], timeout=max(60, t.health_timeout))
    except Exception:  # noqa: BLE001 — the delete is done; the owner hears of the site
        return "; the site did not report healthy after it started (huta status)"
    return ""


def _make_undo(platform, project, t, pid) -> Path:
    """<backup>/<p>/<t>/undo/<id>/files: root-only parents, files/ the project's."""
    root = Path(platform.backup["dir"])
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    D.assert_root_dir(root)
    base = undo_dir(platform, t.project, t.name, pid)
    for d in (base.parent.parent.parent, base.parent.parent, base.parent):
        d.mkdir(mode=0o700, exist_ok=True)
    base.mkdir(mode=0o700)
    files = base / "files"
    files.mkdir(mode=0o700)
    if os.geteuid() == 0:
        os.chown(files, project.uid, project.uid)
    # Each new directory's entry must be on disk before anything is deleted, or after a power
    # loss the copies could be unreachable while the originals are gone: fsync every directory
    # from files/ up to the backup root (each fsync makes its own entries durable).
    for d in (files, base, base.parent, base.parent.parent, base.parent.parent.parent, root):
        _fsync_dir(d)
    return files


def _fsync_dir(d: Path) -> None:
    fd = os.open(d, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _remove(platform, project: str, target: str, pid: str) -> None:
    """A plan's undo copy and manifest directory (huta's own trees; rmtree never follows a
    link)."""
    if platform.backup:
        u = undo_dir(platform, project, target, pid)
        if u.exists() and not u.is_symlink():
            shutil.rmtree(u)
    d = ops_dir(platform, pid)
    if d.exists() and not d.is_symlink():
        shutil.rmtree(d)


def _run_locked(platform, st, project, t, pid, log) -> int:
    key = f"{project.name}/{t.name}"
    row = st.plan_row(pid)
    if row["state"] != S.APPROVED:
        log(f"plan {pid} is {row['state']}: nothing to do")
        return 0
    plan = json.loads(row["plan"])
    try:
        if RC._phase_file(platform, t).exists():
            raise _Fail(f"a release or data operation of {key} was interrupted (huta reconcile "
                        "first)")
        if RC.import_marker(platform, t).exists():
            raise _Fail(f"a data import of {key} was interrupted")
        stale = recheck(platform, st, project, t, plan)
        if stale:
            raise _Fail(stale)
        try:
            entries = load_manifest(platform, pid, plan["manifest_sha256"])
        except (ConfigError, ValueError, KeyError) as e:
            raise _Fail(str(e)) from None
        _img, where = data_paths(platform, t)
        if not D.mounted(where):
            raise _Fail(f"the data volume of {key} is not mounted")
        try:
            dev = D.volume_dev(where)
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
    except _Fail as e:
        _fail_unstarted(platform, st, project, t, pid, str(e))
        return 1
    st.event("data-op-start", f"{pid}: stopping the site, then copying {plan['files']} files "
             f"aside and deleting them", pid, project.name, t.name)
    _phase(platform, t, pid, "stopping")
    try:
        stopped = _stop_all(t)
        _phase(platform, t, pid, "stopped", stopped=stopped)
        size = sum(e["size"] for e in entries if e["t"] != "d")
        free = backup_free(platform)
        if free < room_needed(size):
            raise _Fail(f"the backup directory has {_human(free)} free, too little to copy "
                        f"{_human(size)} aside")
        files = _make_undo(platform, project, t, pid)
        _phase(platform, t, pid, "copying", stopped=stopped)
        cp = F.copy_aside(where, files, entries, uid=project.uid, dev=dev)
        _write_new(ops_dir(platform, pid) / "copied.json", json.dumps(cp["copied"]).encode())
        copied_bytes = sum(entries[i]["size"] for i in cp["copied"])
        st.event("data-op-copied", f"{pid}: {len(cp['copied'])} copied aside ({copied_bytes} "
                 f"bytes), {cp['changed']} changed, {cp['missing']} missing"
                 + (f", errors {cp['errors']}" if cp["errors"] else ""), pid, project.name,
                 t.name)
        _phase(platform, t, pid, "copied", stopped=stopped)
        _phase(platform, t, pid, "deleting", stopped=stopped)
        dl = F.delete_exact(where, files, entries, cp["copied"], uid=project.uid, dev=dev)
        counts = {"deleted": dl["deleted"], "dirs": dl["dirs"], "bytes": dl["bytes"],
                  "changed": cp["changed"] + dl["changed"]
                  + sum(n for k, n in cp["errors"].items()),
                  "missing": cp["missing"] + dl["missing"],
                  "errors": sum(dl["errors"].values()),
                  "free": dl["after"]["avail"] - dl["before"]["avail"]}
        _phase(platform, t, pid, "deleted", stopped=stopped, counts=counts)
        st.event("data-op-deleted", f"{pid}: {dl['deleted']} files and {dl['dirs']} dirs "
                 f"deleted, {dl['bytes']} bytes unlinked, {dl['changed']} changed, "
                 f"{dl['missing']} missing" + (f", errors {dl['errors']}" if dl["errors"] else ""),
                 pid, project.name, t.name)
        note = _start(platform, st, project, t, stopped)
        _phase(platform, t, pid, "started", stopped=stopped, counts=counts, note=note)
        _applied(platform, st, project, t, pid, counts, note)
        log(f"outcome: applied ({counts['deleted']} files deleted)")
        return 0
    except Exception as e:  # noqa: BLE001 — every failure ends in a recorded outcome
        why = str(e) if isinstance(e, _Fail) else f"{type(e).__name__}: {e}"
        try:
            ph = RC._phase_get(platform, t)
        except RC.RecipeError:
            ph = None
        if ph and ph.get("stage") == "data-op":
            settle(platform, st, project, t, ph, log, why=why)
        if not F.children_gone():
            # A child killed at its deadline may still be copying or deleting: the writers
            # stay stopped. The unit's ExecStopPost (after systemd killed the whole unit,
            # that child included) reconciles and starts them.
            _write_flag(platform, pid, "needs-start")
            log("a killed child of the delete has not ended: the site stays stopped until the "
                "unit is gone")
            return 1
        try:
            RC.reconcile(platform, st, project, t, log)      # the routed slot comes back
        except Exception as e2:  # noqa: BLE001
            log(f"reconcile after the failed delete: {type(e2).__name__}: {e2}")
        log(f"outcome: {st.plan_row(pid)['state']} ({why})")
        return 1


def _outcome(pid: str, c: dict, note: str = "") -> str:
    until = time.strftime("%m-%d %H:%M", time.localtime(time.time() + UNDO_KEEP))
    delta = c.get("free", 0)
    return (f"deleted {_n(c['deleted'])} files and {_n(c['dirs'])} directories "
            f"({_human(c['bytes'])} unlinked, free space {'+' if delta >= 0 else '−'}"
            f"{_human(abs(delta))}); {_n(c['changed'])} changed and skipped, "
            f"{_n(c['missing'])} missing" + (f", {c['errors']} errors" if c.get("errors") else "")
            + f"; undo: huta data undo {pid} (until {until})" + note)


def _applied(platform, st, project, t, pid, counts: dict, note: str, by: str = "") -> None:
    msg = _outcome(pid, counts, note) + by
    st.plan_transition(pid, S.APPROVED, "applied", msg)
    RC._phase_clear(platform, t)
    st.event("data-op-end", f"{pid}: applied: {counts['deleted']} files, {counts['dirs']} dirs, "
             f"{counts['bytes']} bytes, {counts['changed']} changed, {counts['missing']} missing"
             + by, pid, project.name, t.name)
    _tell(platform, st, pid)


# ------------------------------------------------------------------ recovery

def settle(platform: Platform, st, project: Project, t: Target, phase: dict, log,
           why: str | None = None) -> None:
    """A recorded `data-op` phase whose process is gone (reconcile) or failed (the unit's own
    error path, why = what failed): never resumed. op undo: the phase goes (run the undo again).
    op rm, plan approved: before the first unlink, the partial undo copy is removed and the
    plan fails; once deleting began, needs-human; deleted, applied with the recorded counts.
    The caller starts the routed slot (reconcile does, below this)."""
    pid = phase.get("rid", "")
    step = phase.get("step")
    if phase.get("op") in ("maint", "maint-undo"):
        from . import maint as M            # docs/PLAN-data-files.md, D4
        return M.settle(platform, st, project, t, phase, log, why=why)
    if phase.get("op") == "undo":
        st.event("data-undo", f"{pid}: undo interrupted ({why or 'huta stopped'}); run huta "
                 f"data undo {pid} again (it skips what is back)", pid, project.name, t.name)
        RC._phase_clear(platform, t)
        log(f"reconcile: an interrupted undo of {pid}; run it again")
        return
    row = st.plan_row(pid) if ID_RE.fullmatch(pid or "") else None
    if row is None or row["state"] != S.APPROVED:
        RC._phase_clear(platform, t)        # its outcome is recorded already
        return
    by = "" if why else " (finished by reconcile)"
    if step in ("deleted", "started") and isinstance(phase.get("counts"), dict):
        _applied(platform, st, project, t, pid, phase["counts"], phase.get("note", ""), by=by)
        log(f"reconcile: the delete {pid} had finished: applied")
        return
    if step in BEFORE_DELETE:
        _remove_undo(platform, t, pid)
        msg = (f"{why}; nothing was deleted" if why
               else "interrupted before anything was deleted")
        st.plan_transition(pid, S.APPROVED, "failed", msg)
        st.event("data-op-end", f"{pid}: failed before deleting: {msg}"[:1000], pid,
                 project.name, t.name)
    else:
        msg = (f"{why}, after deleting started" if why else
               "interrupted after deleting started") + \
            f"; the undo copy holds every matched file (huta data undo {pid})"
        st.plan_transition(pid, S.APPROVED, S.NEEDS_HUMAN, msg)
        st.event("data-op-end", f"{pid}: needs-human: {msg}"[:1000], pid, project.name, t.name)
    RC._phase_clear(platform, t)
    _tell(platform, st, pid)
    log(f"reconcile: the delete {pid} ended {st.plan_row(pid)['state']}")


def _remove_undo(platform, t, pid) -> None:
    if platform.backup:
        u = undo_dir(platform, t.project, t.name, pid)
        if u.exists() and not u.is_symlink():
            shutil.rmtree(u)


def settle_approved(platform: Platform, st, project: Project, t: Target, pid: str, log) -> None:
    """reconcile's generic loop, for an approved data-rm plan with no phase: left alone while
    its unit holds the run lock (it is waiting for the target lock); else it never got as far
    as its phase, so nothing was deleted."""
    if run_lock_held(platform, pid):
        log(f"reconcile: the delete {pid} is running (its unit holds the run lock)")
        return
    _remove_undo(platform, t, pid)
    st.plan_transition(pid, S.APPROVED, "failed", "interrupted before anything was deleted "
                       "(reconcile)")
    st.event("data-op-end", f"{pid}: failed: interrupted before it started", pid, project.name,
             t.name)
    _tell(platform, st, pid)


# ------------------------------------------------------------------ undo (the operator)

def undo(platform: Platform, registry: dict, st, pid: str, log) -> int:
    """`huta data undo <id>`: the copies back where nothing has their name now, the site
    stopped meanwhile; prints what was skipped."""
    row = st.plan_row(pid) if ID_RE.fullmatch(pid or "") else None
    if row is not None and row["kind"] == "maint":
        from . import maint as M            # a [[maint]] run: its recovery point back (D4)
        return M.undo(platform, registry, st, pid, log)
    if row is None or row["kind"] != KIND:
        raise ConfigError(f"no data delete plan or maint run {pid}")
    if row["state"] not in ("applied", S.NEEDS_HUMAN):
        raise ConfigError(f"plan {pid} is {row['state']}: nothing was deleted, nothing to undo")
    project = registry[row["project"]]
    t = project.targets[row["target"]]
    key = f"{project.name}/{t.name}"
    plan = json.loads(row["plan"])
    if not platform.backup:
        raise ConfigError("no [backup] on the host: there is no undo copy")
    files = undo_dir(platform, t.project, t.name, pid) / "files"
    if not files.is_dir() or files.is_symlink():
        raise ConfigError(f"the undo copy of {pid} is gone (copies are kept "
                          f"{UNDO_KEEP // 86400} days)")
    entries = load_manifest(platform, pid, plan["manifest_sha256"])
    copied = load_copied(platform, pid)
    _img, where = data_paths(platform, t)
    if not D.mounted(where):
        raise ConfigError(f"the data volume of {key} is not mounted (huta data ensure)")
    dev = D.volume_dev(where)
    from . import datause as DU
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
            return _undo_locked(platform, st, project, t, pid, entries, copied, files, where,
                                dev, log)
        finally:
            os.close(dfd)
    finally:
        os.close(tfd)


def _undo_locked(platform, st, project, t, pid, entries, copied, files, where, dev, log) -> int:
    from . import datause as DU
    st.event("data-undo", f"{pid}: start: {len(copied)} files from the undo copy", pid,
             project.name, t.name)
    _phase(platform, t, pid, "stopping", op="undo")
    try:
        stopped = _stop_all(t)
        _phase(platform, t, pid, "restoring", op="undo", stopped=stopped)
        res = F.put_back(where, files, entries, copied, uid=project.uid, dev=dev)
        note = _start(platform, st, project, t, stopped)
    except Exception as e:  # noqa: BLE001 — recorded, then the site comes back
        why = str(e) if isinstance(e, _Fail) else f"{type(e).__name__}: {e}"
        if not F.children_gone():
            # Its child was killed at the deadline but hasn't ended (a frozen volume): it may
            # still write. The writers stay stopped and the phase stays, so nothing else
            # starts them or touches the volume; reconcile finishes once it is gone.
            st.event("data-undo", f"{pid}: undo failed ({why}); its child has not ended, the "
                     "site stays stopped", pid, project.name, t.name)
            raise ConfigError(f"the undo of {pid} failed: {why}; its child process has not "
                              "ended, so the site stays stopped: run huta reconcile "
                              f"{t.project} {t.name} once it has (then the undo again)") from None
        try:
            ph = RC._phase_get(platform, t)
        except RC.RecipeError:
            ph = None
        if ph:
            settle(platform, st, project, t, ph, log, why=why)
        try:
            RC.reconcile(platform, st, project, t, log)
        except Exception as e2:  # noqa: BLE001
            log(f"reconcile after the failed undo: {type(e2).__name__}: {e2}")
        raise ConfigError(f"the undo of {pid} failed: {why}; run it again (it skips what is "
                          "back)") from None
    RC._phase_clear(platform, t)
    kinds: dict = {}
    for _p, why in res["skipped"]:
        kinds[why] = kinds.get(why, 0) + 1
    st.event("data-undo", f"{pid}: end: {res['restored']} files put back, {res['dirs']} "
             f"directories made, {res['skipped_n']} skipped"
             + (" (" + ", ".join(f"{n} {k}" for k, n in sorted(kinds.items())) + ")"
                if kinds else ""), pid, project.name, t.name)
    namer = DU.Namer(platform, project, t)
    log(f"{project.name}/{t.name} undo of {pid}: {_n(res['restored'])} files put back, "
        f"{_n(res['dirs'])} directories made, {_n(res['skipped_n'])} skipped" + note)
    why_word = {"exists": "something has that name now", "no copy": "not in the undo copy",
                "in the way": "a file or symlink is where its directory was"}
    for path, why in res["skipped"]:
        log(f"  skipped {namer(path)}: {why_word.get(why, why)}")
    if res["skipped_n"] > len(res["skipped"]):
        log(f"  … and {res['skipped_n'] - len(res['skipped'])} more")
    return 0


# ------------------------------------------------------------------ runs and the sweep

def runs_text(platform: Platform, st, project: Project, t: Target) -> str:
    """`huta data runs <p> <t>` (box and host): the target's delete plans, newest first, with
    their outcome and undo, then the recent rm/prune events of the cleanable directories."""
    from . import datause as DU
    namer = DU.Namer(platform, project, t)
    key = f"{project.name}/{t.name}"
    rows = st.db.execute("SELECT * FROM plans WHERE project=? AND target=? AND kind=? ORDER BY"
                         " created DESC LIMIT 20", (project.name, t.name, KIND)).fetchall()
    lines = [f"{key} deletes outside cleanable (plans, newest first):"]
    now = time.time()
    for r in rows:
        plan = json.loads(r["plan"])
        req = plan.get("request", {})
        paths = req.get("paths", [])
        what = ", ".join(_cut(namer(p), 80) for p in paths[:3]) + (
            f" and {len(paths) - 3} more" if len(paths) > 3 else "")
        if req.get("action") == "prune" and req.get("older_than"):
            what += f" older than {DU._age(req['older_than'])}"
        lines.append(f"{r['id']}  {time.strftime('%m-%d %H:%M', time.localtime(r['created']))}  "
                     f"{r['state']:<11}  {plan.get('who', '?')}  {req.get('action', 'rm')} "
                     f"{what}: {_n(plan.get('files', 0))} files, {_human(plan.get('bytes', 0))}")
        if r["state"] == S.PLANNED:
            left = r["created"] + PLAN_TTL - now
            lines.append("    waits for the owner until "
                         + time.strftime("%H:%M", time.localtime(r["created"] + PLAN_TTL))
                         if left > 0 else "    expired (not approved in 30 minutes)")
        else:
            why = next((ev["msg"] for ev in st.events(r["id"], limit=20)
                        if ev["kind"] == r["state"]), "")
            if why:
                lines.append(f"    {why[:400]}")
        if r["state"] in ("applied", S.NEEDS_HUMAN) and platform.backup \
                and undo_dir(platform, t.project, t.name, r["id"]).is_dir():
            until = time.strftime("%m-%d %H:%M", time.localtime(r["updated"] + UNDO_KEEP))
            lines.append(f"    undo copy kept until {until} (the operator: huta data undo "
                         f"{r['id']})")
    if not rows:
        lines.append("(none)")
    ev = st.db.execute("SELECT * FROM events WHERE project=? AND target=? AND kind IN"
                       " ('data-rm', 'data-prune') ORDER BY id DESC LIMIT 20",
                       (project.name, t.name)).fetchall()
    lines += ["", "rm/prune events (recent, newest first; outside cleanable: dry runs and "
              "refusals):"]
    for e in ev:
        lines.append(f"{time.strftime('%m-%d %H:%M', time.localtime(e['ts']))}  {e['kind']:<10}  "
                     f"{e['msg'][:300]}")
    if not ev:
        lines.append("(none)")
    from . import maint as M
    lines += [""] + M.runs_lines(platform, st, project, t)
    from . import datagrow as DG
    lines += [""] + DG.runs_lines(st, project, t)
    return DU._fit("\n".join(lines))


def sweep(platform: Platform, registry: dict, st, now: float | None = None,
          log=lambda _m: None) -> int:
    """The monitor tick: planned data-rm plans past 30 minutes are superseded; the manifest
    and undo copy of a plan that never deleted are removed; those of an applied or needs-human
    plan after 7 days (event data-undo). A target that is busy waits for the next tick.
    Returns the number of plans whose files were removed. Never raises for one plan."""
    now = time.time() if now is None else now
    done = 0
    rows = st.db.execute("SELECT id, project, target, state, created, updated FROM plans"
                         " WHERE kind=?", (KIND,)).fetchall()
    for r in rows:
        pid, state = r["id"], r["state"]
        try:
            has = ops_dir(platform, pid).exists() or (
                platform.backup and undo_dir(platform, r["project"], r["target"], pid).exists())
            expired = state == S.PLANNED and now - r["created"] > PLAN_TTL
            old = state in ("applied", S.NEEDS_HUMAN) and now - r["updated"] > UNDO_KEEP
            gone = state in (S.REJECTED, S.SUPERSEDED, "failed")
            if not (expired or (has and (old or gone))):
                continue
            try:
                fd = st.acquire(r["project"], r["target"], wait=0)
            except RuntimeError:
                continue
            try:
                if expired and st.plan_row(pid)["state"] == S.PLANNED:
                    _expire(platform, st, pid)
                    gone = True
                if not (old or gone):
                    continue
                try:
                    from . import datause as DU
                    dfd = st.acquire(r["project"], DU.LOCK.format(t=r["target"]), wait=0)
                except RuntimeError:
                    continue
                try:
                    _remove(platform, r["project"], r["target"], pid)
                finally:
                    os.close(dfd)
                done += 1
                if old:
                    st.event("data-undo", f"{pid}: the undo copy was removed after "
                             f"{UNDO_KEEP // 86400} days", pid, r["project"], r["target"])
                    log(f"data delete {pid}: undo copy removed after 7 days")
            finally:
                os.close(fd)
        except Exception as e:  # noqa: BLE001 — the next tick tries again
            log(f"data delete {pid}: sweep failed: {type(e).__name__}")
    return done
