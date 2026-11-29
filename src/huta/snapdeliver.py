"""Approval and pull delivery of a data snapshot (docs/PLAN-snapshot.md, steps 1 and 7-9;
milestone S3).

    request (a box)  →  preparing (snapprep, in its own unit)  →  ready + its plan
    →  ✅ Send / huta approve: re-checks  →  approved  →  outbox copy  →  delivered
    →  deleted at delete_after (snapshot.sweep)
    ready  →  rejected (❌ / huta reject, a failed re-check) or expired  →  deleted

Every step and decision runs under the target's snapshot lock (`_snapshot-<target>`), never the
target lock, never reconcile. A snapshot plan is never left `approved`: a delivery ends
`delivered`, `failed` or `rejected`, and `snapshot.sweep` finishes one whose process died
(`recover`). Each durable delivery step is a step (snapprep._step) so the crash tests can die
after it.

The outbox is the box's own mount: root writes there only through directory fds, never
following a link (`O_NOFOLLOW`, `O_EXCL` temp names), and the published file is hashed again
from its own fd. What a box learns is `box_view`: huta's facts and fixed refusal codes, never
the command's output, events or file names inside the snapshot.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
import time
import unicodedata

from . import snapprep as SP
from . import snapshot as SN
from . import store as S
from .cfg import Platform, Project, Target, redact

REASON_MAX = 200
REASON_BAD = ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp")   # control, format/bidi, line breaks
OUTBOX_SLACK = 64 << 20       # free space the outbox keeps beyond the file
PREPARE_SLACK = 20 * 60       # RuntimeMaxSec beyond sanitize's timeout and the check's 5 min
HUTA = "/usr/local/sbin/huta"
DOCKER = "/usr/bin/docker"
DIR_FLAGS = SN.DIR_FLAGS


def outbox_file(row) -> str:
    """The published file's name (project, target and snapshot names are [a-z0-9-])."""
    return f"{row['project']}-{row['target']}-{row['name']}.tar.gz"


def outbox_path(row) -> str:
    """Where the file is, relative to the outbox."""
    return f"snapshots/{row['id']}/{outbox_file(row)}"


# ------------------------------------------------------------------ request

def check_reason(reason) -> str:
    """The box's reason: at most 200 characters on one line, no control, format (bidi) or
    unassigned characters; then redacted. It is stored and shown escaped, prefixed "box says:"
    in the approval message, and never reaches the sanitize command."""
    if reason is None or reason == "":
        return ""
    if not isinstance(reason, str) or len(reason) > REASON_MAX:
        raise RuntimeError(f"reason: one line of text, at most {REASON_MAX} characters")
    if any(unicodedata.category(c) in REASON_BAD for c in reason):
        raise RuntimeError("reason: one line of printable text (no control, format or "
                           "direction characters)")
    return redact(reason.strip())


def _authorized(platform: Platform, project: Project, box: str, transport: str) -> str | None:
    """Why this box can't get a snapshot of the project now, or None."""
    if transport == "push":
        return "push delivery of snapshots comes with milestone S4"
    if transport != "pull" or not platform.pull:
        return "snapshots are delivered over the pull transport only"
    if box not in project.boxes:
        return f"box {box} is no longer one of the project's boxes"
    if box != platform.pull.get("container"):
        return f"box {box} is not the configured pull container"
    if not platform.pull.get("owner_gid"):
        return "[transport.pull] owner_gid is not set"
    return None


def _open_for(st, project: str, target: str, box: str, transport: str, name: str):
    return st.db.execute("SELECT * FROM snapshots WHERE project=? AND target=? AND box=? AND"
                         " transport=? AND name=? AND state IN (?,?,?)",
                         (project, target, box, transport, name, *S.SNAP_OPEN)).fetchone()


def _backup_ok(platform: Platform, t: Target) -> None:
    """The cheap check before any row: a backup copy exists and is young enough (the prepare
    checks again on the copy it pins)."""
    from .data import backup_dir, copy_time
    made = copy_time(backup_dir(platform, t)) if platform.backup else None
    if made is None:
        raise RuntimeError(f"{t.project}/{t.name} has no backup copy yet")
    cap = t.snapshot.get("max_age")
    if cap and time.time() - made > cap:
        raise RuntimeError(f"the last backup copy of {t.project}/{t.name} is "
                           f"{(time.time() - made) / 86400:.1f} d old (at most "
                           f"{cap / 86400:.1f} d)")


def request(platform: Platform, st, project: Project, t: Target, name: str, box: str,
            transport: str, reason: str = "") -> dict:
    """A box asks for snapshot `name` of a target. Refusals (RuntimeError, safe to show the
    box) come before any row and don't count toward per_day. A repeat for the same box,
    target and name while one is open answers that id. Otherwise a `preparing` row and its
    prepare unit. Returns {"id", "state", "repeat"}."""
    if transport == "push":
        raise RuntimeError("snapshots over push come with push delivery (milestone S4); ask "
                           "over the pull transport")
    if transport != "pull" or not platform.pull:
        raise RuntimeError("snapshots are delivered over the pull transport only")
    if box not in project.boxes:
        raise RuntimeError(f"no project {project.name!r} for box {box}")
    if not platform.pull.get("owner_gid"):
        raise RuntimeError("the host's [transport.pull] has no owner_gid, which snapshot "
                           "delivery needs: the operator has to set it")
    why = _authorized(platform, project, box, transport)
    if why:
        raise RuntimeError(why)
    if not t.snapshot:
        raise RuntimeError(f"{project.name}/{t.name} allows no snapshots (registry)")
    reason = check_reason(reason)
    again = _open_for(st, project.name, t.name, box, transport, name)
    if again is not None:
        return {"id": again["id"], "state": again["state"], "repeat": True}
    _backup_ok(platform, t)
    try:
        sid = SP.create(platform, st, project, t, name, box, transport, reason)
    except Exception:
        # Two requests raced: the loser of the insert answers the winner's id.
        again = _open_for(st, project.name, t.name, box, transport, name)
        if again is not None:
            return {"id": again["id"], "state": again["state"], "repeat": True}
        raise
    _start(platform, st, project, t, sid)
    return {"id": sid, "state": st.snapshot(sid)["state"], "repeat": False}


def _start(platform: Platform, st, project: Project, t: Target, sid: str) -> None:
    """The prepare runs as its own transient unit with a fixed name and a deadline; when it
    stops, however it stops, systemd removes its fixed containers. A start that fails fails
    the row at once (start-failed)."""
    d = json.loads(st.snapshot(sid)["definition"])
    budget = int(d.get("timeout") or 1800) + SP.CHECK_TIMEOUT + PREPARE_SLACK
    argv = ["systemd-run", f"--unit={SN.unit(sid)}", "--collect", "--quiet",
            f"--property=RuntimeMaxSec={budget}",
            f"--property=ExecStopPost=-{DOCKER} rm -f {' '.join(SN.containers(sid))}",
            HUTA, "snapshot", "prepare", "--id", sid]
    try:
        r = SN._sh(argv, timeout=30)
        if r.returncode == 0:
            return
        why = (r.stderr or r.stdout or "").strip()[-300:]
    except (OSError, subprocess.TimeoutExpired) as e:
        why = type(e).__name__
    try:
        fd = st.acquire(project.name, SN.lock_name(t.name), wait=60)
    except RuntimeError:
        return                     # the unit runs after all: it records the outcome
    try:
        row = st.snapshot(sid)
        if row["state"] != S.SNAP_PREPARING or SN.unit_alive(sid):
            return
        st.event("snapshot-refused", f"{sid}: start-failed: {why}"[:1000], None, project.name,
                 t.name)
        st.snapshot_transition(sid, S.SNAP_PREPARING, S.SNAP_FAILED, "refused: start-failed",
                               refusal="start-failed")
        try:
            SN.remove_files(platform, project.name, t.name, sid)
        except Exception:  # noqa: BLE001 — the sweep removes what is left
            pass
    finally:
        os.close(fd)


# ------------------------------------------------------------------ the plan

def _ago(secs: float) -> str:
    if secs < 3600:
        return f"{max(0, int(secs // 60))} min"
    if secs < 2 * 86400:
        return f"{secs / 3600:.1f} h"
    return f"{secs / 86400:.1f} d"


def _size(n: int) -> str:
    for unit, shift in (("GiB", 30), ("MiB", 20), ("KiB", 10)):
        if n >= 1 << shift:
            return f"{n / (1 << shift):.1f} {unit}"
    return f"{n} bytes"


def make_plan(platform: Platform, t: Target, row, fields: dict) -> dict:
    """A ready snapshot's plan: `lines`, huta's own facts (the box's reason last, prefixed),
    and `bind`, everything the approval re-checks."""
    source = json.loads(fields["source"])
    made = source.get("copy_time")
    keep = t.snapshot["keep"]
    lines = [f"snapshot {row['name']} for box {row['box']} ({row['transport']})",
             f"release {row['release_id']} · commit {source.get('sha', '?')[:12]}"]
    if made:
        age = time.time() - made
        when = time.strftime("%m-%d %H:%M", time.localtime(made))
        if age > 86400:
            lines.append(f"⚠️ the backup copy is {_ago(age)} old ({when})")
        else:
            lines.append(f"backup copy of {when} ({_ago(age)} old)")
    lines += [f"{_size(fields['size'])} packed, {fields['files']} files",
              f"sha256 {fields['sha256']}",
              f"deleted from the host {_ago(keep)} after delivery",
              "sanitized by the repo's command; huta did not inspect the content"]
    if row["reason"]:
        lines.append(f"box says: {row['reason']}")
    bind = {"box": row["box"], "transport": row["transport"], "target": row["target"],
            "def_hash": row["def_hash"], "release": row["release_id"], "copy_time": made,
            "sha256": fields["sha256"], "size": fields["size"], "files": fields["files"],
            "keep": keep, "needles": fields["needles"]}
    return {"lines": lines, "bind": bind}


def _recheck(platform: Platform, registry: dict, row, plan: dict) -> str | None:
    """Why the approved artifact may no longer go to its box, or None: the registry, the box,
    the record against its plan, the project's secrets (a new one must be scanned for)."""
    bind = plan.get("bind") or {}
    project = registry.get(row["project"])
    t = project.targets.get(row["target"]) if project else None
    if t is None or t.kind == "gateway":
        return "the target is no longer in the registry"
    if not t.snapshot:
        return "the target no longer allows snapshots"
    if t.snapshot["keep"] != bind.get("keep"):
        return "the target's snapshot keep changed"
    why = _authorized(platform, project, row["box"], row["transport"])
    if why:
        return why
    try:
        made = json.loads(row["source"] or "{}").get("copy_time")
    except ValueError:
        made = None
    have = {"box": row["box"], "transport": row["transport"], "target": row["target"],
            "def_hash": row["def_hash"], "release": row["release_id"], "copy_time": made,
            "sha256": row["sha256"], "size": row["size"], "files": row["files"],
            "keep": t.snapshot["keep"], "needles": row["needles"]}
    if have != bind:
        return "the record doesn't match its plan"
    try:
        fp = SP.needle_set(platform, project.name, t.snapshot["canaries"])[2]
    except SP.Refused as e:
        return f"the project's secrets can't be read ({e.code})"
    if fp != bind["needles"]:
        return "the project's secrets changed since it was scanned"
    return None


def _verified(platform: Platform, row) -> tuple[int | None, str | None]:
    try:
        return SP.open_verified(platform, row), None
    except (OSError, RuntimeError, SN.SnapshotError) as e:
        return None, f"the artifact: {getattr(e, 'strerror', None) or e}"


# ------------------------------------------------------------------ decisions

def _locked(st, row):
    return st.acquire(row["project"], SN.lock_name(row["target"]), wait=60)


def _rows(st, sid: str):
    row = st.snapshot(sid) if SN.ID_RE.fullmatch(sid or "") else None
    pr = st.plan_row(sid) if row is not None else None
    if row is None or pr is None or pr["kind"] != "snapshot":
        raise RuntimeError(f"no snapshot plan {sid}")
    return row, pr


def _expire_locked(platform: Platform, st, row, log) -> None:
    st.snapshot_transition(row["id"], S.SNAP_READY, S.SNAP_EXPIRED, "approval expired (30 min)",
                           plan=(S.PLANNED, S.SUPERSEDED))
    SN.tell(platform, st, row["id"], close=True)
    SN._delete(platform, st, st.snapshot(row["id"]), log)


def _refuse_locked(platform: Platform, st, row, frm_plan: str | None, to_plan: str, why: str,
                   log) -> None:
    """A re-check failed: the row is rejected, its plan moved (frm_plan None: only if it is
    there and approved), its files removed."""
    if frm_plan is None:
        pr = st.plan_row(row["id"])
        frm_plan = S.APPROVED if pr is not None and pr["state"] == S.APPROVED else None
    st.event("snapshot-refused", f"{row['id']}: superseded: {why}"[:1000], None, row["project"],
             row["target"])
    st.snapshot_transition(row["id"], row["state"], S.SNAP_REJECTED, f"not sent: {why}",
                           plan=(frm_plan, to_plan) if frm_plan else None, refusal="superseded")
    SN.tell(platform, st, row["id"], close=True)
    SN._delete(platform, st, st.snapshot(row["id"]), log)
    log(f"snapshot {row['id']}: not sent ({why})")


def approve(platform: Platform, registry: dict, st, sid: str, via: str,
            log=lambda _m: None) -> str:
    """`huta approve <id>` and the ✅ Send press: under the snapshot lock only, re-check
    everything the plan binds, then row and plan approved (one transaction), then deliver from
    the fd that was hashed. Returns the row's final state."""
    row, pr = _rows(st, sid)
    fd = _locked(st, row)
    try:
        row, pr = _rows(st, sid)
        if pr["state"] != S.PLANNED or row["state"] != S.SNAP_READY:
            raise RuntimeError(f"snapshot {sid} is {row['state']} (its plan {pr['state']}), not "
                               "waiting for approval")
        if time.time() - pr["created"] > SN.PLAN_TTL:
            _expire_locked(platform, st, row, log)
            return st.snapshot(sid)["state"]
        plan = json.loads(pr["plan"])
        why = _recheck(platform, registry, row, plan)
        src = None
        if why is None:
            src, why = _verified(platform, row)
        if why is not None:
            _refuse_locked(platform, st, row, S.PLANNED, S.SUPERSEDED, why, log)
            return st.snapshot(sid)["state"]
        try:
            st.snapshot_transition(sid, S.SNAP_READY, S.SNAP_APPROVED, f"approved {via}",
                                   plan=(S.PLANNED, S.APPROVED))
            SP._step("approved")
            SN.tell(platform, st, sid, close=True)
            return _deliver(platform, st, st.snapshot(sid), src, plan["bind"]["keep"], log)
        finally:
            os.close(src)
    finally:
        os.close(fd)


def recover(platform: Platform, registry: dict, st, row, log=lambda _m: None) -> str:
    """An `approved` row whose process died (the sweep holds its lock): the same re-checks,
    then the delivery again (a published copy whose hash matches is kept); a refusal ends
    rejected. Returns the final state."""
    sid = row["id"]
    pr = st.plan_row(sid)
    if pr is None or pr["kind"] != "snapshot" or pr["state"] != S.APPROVED:
        st.snapshot_transition(sid, S.SNAP_APPROVED, S.SNAP_FAILED,
                               "approved without an approved plan", refusal="delivery-failed")
        SN._delete(platform, st, st.snapshot(sid), log)
        return st.snapshot(sid)["state"]
    plan = json.loads(pr["plan"])
    why = _recheck(platform, registry, row, plan)
    src = None
    if why is None:
        src, why = _verified(platform, row)
    if why is not None:
        _refuse_locked(platform, st, row, S.APPROVED, S.REJECTED, why, log)
        return st.snapshot(sid)["state"]
    try:
        log(f"snapshot {sid}: finishing an interrupted delivery")
        return _deliver(platform, st, row, src, plan["bind"]["keep"], log)
    finally:
        os.close(src)


def refuse(platform: Platform, st, row, why: str, log=lambda _m: None) -> None:
    """An approved row that can't be re-checked (the sweep holds its lock): rejected, its plan
    too, its files removed."""
    _refuse_locked(platform, st, row, None, S.REJECTED, why, log)


def reject(platform: Platform, st, sid: str, via: str, log=lambda _m: None) -> None:
    """`huta reject <id>` and the ❌ press: under the snapshot lock only; row and plan
    rejected, then its files go."""
    row, _pr = _rows(st, sid)
    fd = _locked(st, row)
    try:
        row, pr = _rows(st, sid)
        if pr["state"] != S.PLANNED or row["state"] != S.SNAP_READY:
            raise RuntimeError(f"snapshot {sid} is {row['state']} (its plan {pr['state']}), not "
                               "waiting for approval")
        st.snapshot_transition(sid, S.SNAP_READY, S.SNAP_REJECTED, f"rejected {via}",
                               plan=(S.PLANNED, S.REJECTED))
        SN.tell(platform, st, sid, close=True)
        SN._delete(platform, st, st.snapshot(sid), log)
    finally:
        os.close(fd)


def expire(platform: Platform, st, sid: str, log=lambda _m: None) -> None:
    """A press after the 30 minutes: expired now, not at the next sweep. Nothing if it was
    decided meanwhile."""
    row, _pr = _rows(st, sid)
    fd = _locked(st, row)
    try:
        row, pr = _rows(st, sid)
        if pr["state"] == S.PLANNED and row["state"] == S.SNAP_READY:
            _expire_locked(platform, st, row, log)
    finally:
        os.close(fd)


# ------------------------------------------------------------------ pull delivery

def _deliver(platform: Platform, st, row, src: int, keep: int, log) -> str:
    """Publish the verified artifact in the box's outbox, then record it delivered (plan
    applied) with its deletion deadline, then drop the host's copy. A delivery that can't
    finish ends failed (plan failed) with everything removed."""
    sid = row["id"]
    try:
        _publish(platform, row, src)
    except Exception as e:  # noqa: BLE001 — every failure ends in a recorded state
        code = e.code if isinstance(e, SP.Refused) else "delivery-failed"
        st.event("snapshot-refused", f"{sid}: {code}: {type(e).__name__}: {e}"[:1000], None,
                 row["project"], row["target"])
        st.snapshot_transition(sid, S.SNAP_APPROVED, S.SNAP_FAILED, f"not delivered: {code}",
                               plan=(S.APPROVED, "failed"), refusal=code)
        SN._delete(platform, st, st.snapshot(sid), log)
        log(f"snapshot {sid}: not delivered ({code})")
        return st.snapshot(sid)["state"]
    now = time.time()
    st.snapshot_transition(sid, S.SNAP_APPROVED, S.SNAP_DELIVERED,
                           f"delivered to box {row['box']}: {outbox_path(row)} in its outbox",
                           plan=(S.APPROVED, "applied"), delivered=now, delete_after=now + keep)
    SP._step("delivered")
    try:
        remove_host_copy(platform, row)
        SP._step("host copy removed")
    except Exception as e:  # noqa: BLE001 — the sweep tries again; the deadline removes all
        st.event("snapshot-cleanup-failed", f"host copy: {type(e).__name__}: {e}"[:300], sid,
                 row["project"], row["target"])
    SN.tell(platform, st, sid)
    log(f"snapshot {sid}: delivered ({outbox_path(row)})")
    return S.SNAP_DELIVERED


def remove_host_copy(platform: Platform, row) -> None:
    """The work directory (the artifact) of a snapshot delivered over pull: one copy while it
    is kept, the box's."""
    w = SN.work_dir(platform, row["project"], row["target"], row["id"])
    SN._release_scratch(w, SN.work_root(platform))
    SN._rm_strict(w, w.parent, SN.work_root(platform))


def _subdir(dfd: int, name: str, gid: int) -> int:
    """A directory huta owns in the outbox, root:<gid> 0750, opened without following a
    link; one the box made (not root's) is refused."""
    try:
        os.mkdir(name, 0o700, dir_fd=dfd)
    except FileExistsError:
        pass
    fd = os.open(name, DIR_FLAGS, dir_fd=dfd)
    try:
        if os.fstat(fd).st_uid != os.geteuid():
            raise RuntimeError(f"the outbox's {name}/ is not root's")
        os.fchown(fd, 0, gid)
        os.fchmod(fd, 0o750)
        return fd
    except BaseException:
        os.close(fd)
        raise


def _hash_fd(fd: int) -> tuple[int, str]:
    h, n = hashlib.sha256(), 0
    for chunk in iter(lambda: os.read(fd, SP.CHUNK), b""):
        h.update(chunk)
        n += len(chunk)
    return n, h.hexdigest()


def _published_ok(ifd: int, fname: str, row) -> bool:
    """The published file is root's own regular file with the row's size and sha256 (hashed
    from its own fd)."""
    try:
        fd = os.open(fname, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=ifd)
    except OSError:
        return False
    try:
        s = os.fstat(fd)
        if not stat.S_ISREG(s.st_mode) or s.st_uid != os.geteuid() or s.st_nlink != 1 \
                or s.st_size != row["size"]:
            return False
        return _hash_fd(fd) == (row["size"], row["sha256"])
    finally:
        os.close(fd)


def _unlink(dfd: int, name: str) -> None:
    try:
        os.unlink(name, dir_fd=dfd)
    except FileNotFoundError:
        pass


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view):]


def _sync_up(*fds: int) -> None:
    for fd in fds:
        os.fsync(fd)


def _publish(platform: Platform, row, src: int) -> None:
    """<outbox>/snapshots/<id>/<file>: through a temp file (O_EXCL), fsync, rename, fsync the
    directories, then the published file hashed again. A published copy that already matches
    (a recovery) is kept; anything else there is replaced."""
    gid = platform.pull["owner_gid"]
    fname = outbox_file(row)
    tmp = f".{fname}.tmp"
    rfd = os.open(platform.pull["outbox"], DIR_FLAGS)
    try:
        sfd = _subdir(rfd, "snapshots", gid)
        try:
            ifd = _subdir(sfd, row["id"], gid)
            try:
                _unlink(ifd, tmp)
                if _published_ok(ifd, fname, row):
                    # A recovery: the copy is there, but its directory entries may not be
                    # on disk yet; the fsyncs below still run.
                    _sync_up(ifd, sfd, rfd)
                    return
                _unlink(ifd, fname)
                v = os.fstatvfs(ifd)
                if v.f_bavail * v.f_frsize < row["size"] + OUTBOX_SLACK:
                    raise SP.Refused("no-outbox-room", f"{v.f_bavail * v.f_frsize >> 20} MiB "
                                     "free in the outbox")
                out = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600,
                              dir_fd=ifd)
                try:
                    os.fchown(out, 0, gid)
                    os.fchmod(out, 0o640)
                    os.lseek(src, 0, os.SEEK_SET)
                    h, n = hashlib.sha256(), 0
                    for chunk in iter(lambda: os.read(src, SP.CHUNK), b""):
                        h.update(chunk)
                        n += len(chunk)
                        _write_all(out, chunk)
                    os.fsync(out)
                finally:
                    os.close(out)
                if (n, h.hexdigest()) != (row["size"], row["sha256"]):
                    raise RuntimeError("the artifact changed while it was copied")
                SP._step("outbox tmp")
                os.rename(tmp, fname, src_dir_fd=ifd, dst_dir_fd=ifd)
                os.fsync(ifd)
                SP._step("outbox renamed")
                if not _published_ok(ifd, fname, row):
                    raise RuntimeError("the published copy doesn't match the approved hash")
            finally:
                os.close(ifd)
            os.fsync(sfd)
        finally:
            os.close(sfd)
        os.fsync(rfd)         # snapshots/ may be new: its entry must survive a power loss too
    finally:
        os.close(rfd)


# ------------------------------------------------------------------ what a box sees

BOX_FIELDS = ("id", "name", "state", "created", "refusal", "size", "sha256", "delete_after")
BOX_DERIVED = ("deleted", "file", "path")   # set by box_view from the row, never more


def box_rows(st, project: str, target: str, box: str, transport: str, limit: int = 50) -> list:
    """The box's own snapshots of a target, newest first."""
    return st.db.execute("SELECT * FROM snapshots WHERE project=? AND target=? AND box=? AND"
                         " transport=? ORDER BY created DESC LIMIT ?",
                         (project, target, box, transport, limit)).fetchall()


def box_view(platform: Platform, row) -> dict:
    """Only huta's own facts: never the output, events, file names inside or the reason."""
    v = {k: row[k] for k in BOX_FIELDS}
    if row["state"] == S.SNAP_DELETED:
        # Gone already: when it went, not when it was due (an `rm` or reject goes early).
        v["delete_after"], v["deleted"] = None, row["updated"]
    if row["state"] == S.SNAP_DELIVERED and row["transport"] == "pull":
        v["file"] = outbox_file(row)
        v["path"] = outbox_path(row)
    return v


def box_row(st, sid: str, box: str, transport: str):
    """The box's own row, or a RuntimeError that reads the same for another box's id and a
    missing one."""
    row = st.snapshot(sid) if isinstance(sid, str) and SN.ID_RE.fullmatch(sid) else None
    if row is None or row["box"] != box or row["transport"] != transport:
        raise RuntimeError(f"no snapshot {sid} for box {box}")
    return row


def box_remove(platform: Platform, st, sid: str, box: str, transport: str,
               log=lambda _m: None) -> str:
    """`snapshot-rm`: the box's own snapshot is removed now (an open one rejected first)."""
    box_row(st, sid, box, transport)
    return SN.remove(platform, st, sid, f"box {box}", log=log)
