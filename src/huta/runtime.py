"""What a container of a target gets: environment, secrets, egress wiring, the data mount and the
hardening. One place, so slots and jobs can't drift apart (DESIGN-v1 §1–4).
"""

from __future__ import annotations

import os
import re
import secrets
import stat
import time
from pathlib import Path

from .cfg import ENV_NAME_RE, ConfigError, Platform, Project, Target, read_secret, size_bytes
from . import spec as SP

EGRESS_HOST = "huta-egress"     # /etc/hosts name of the egress daemon inside containers
# Docker's embedded resolver forwards external names from the host's namespace, a side channel
# around "no egress" (a name like <secret>.attacker.example). A loopback resolver nobody listens
# on makes every external lookup fail; the egress daemon resolves names itself.
NO_DNS = "127.0.0.254"
SECRET_PLACEHOLDER = "‹secret›"


# ------------------------------------------------------------------ secrets

def secret_dir(platform: Platform, project: str) -> Path:
    return platform.secrets_dir / project


def secret_value(platform: Platform, project: str, name: str) -> str:
    p = secret_dir(platform, project) / name
    if not p.exists():
        raise ConfigError(f"secret {name} is not set: sudo huta secret set {project} {name}")
    return read_secret(p)


def _root_dir(d: Path) -> None:
    d.mkdir(mode=0o700, exist_ok=True)
    st = os.lstat(d)
    if stat.S_ISLNK(st.st_mode) or st.st_uid != 0:
        raise ConfigError(f"{d} must be a root-owned directory")
    os.chmod(d, 0o700)


def secret_set(platform: Platform, project: str, name: str, value: str) -> None:
    """Set a secret's live value (the operator, on the host). A value a box staged for the
    same name is dropped: the operator's is newer. A name a target's box env holds is refused:
    the two stores never share a name (docs/PLAN-box-env.md)."""
    d = secret_dir(platform, project)
    users = box_users(platform, project, name)
    if users:
        raise ConfigError(f"{name} is in the box env of {', '.join(users)}; remove it there first")
    _write_secret(d, name, value)
    staged_drop(platform, project, name)


def _write_secret(d: Path, name: str, value: str) -> None:
    if not ENV_NAME_RE.match(name):
        raise ConfigError("secret names are UPPER_CASE")
    if not value or "\0" in value or len(value) > 60000:
        raise ConfigError("empty or invalid value")
    if d.name == STAGED:
        _root_dir(d.parent)
    _root_dir(d)
    if d.name != STAGED:
        retire(d / name, d, name)
    # A unique temp name: two writers (two boxes, or a box and the operator) never share one.
    tmp = d / f".{name}.{os.getpid()}.{secrets.token_hex(6)}.new"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        os.write(fd, value.encode())
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, d / name)
    _fsync_dir(d)


def retire(p: Path, live: Path, name: str) -> None:
    """Keep a value that was live and is about to be replaced or removed in secrets/.retired/
    (a hard link: no copy, no read), so logs kept for days are still redacted against it
    (cfg.redact, RETIRED_DAYS). p holds the value (the live file or its journal copy), live is
    secrets/<project>; nothing happens if p doesn't exist."""
    import time
    from .cfg import RETIRED, RETIRED_DAYS
    try:
        st = os.lstat(p)
    except FileNotFoundError:
        return
    if not stat.S_ISREG(st.st_mode):
        return
    r = live.parent / RETIRED
    _root_dir(r)
    os.link(p, r / f"{live.name}.{name}.{int(time.time())}.{secrets.token_hex(4)}")
    for f in r.iterdir():
        try:
            if time.time() - int(f.name.split(".")[2]) > RETIRED_DAYS * 86400:
                f.unlink()
        except (IndexError, ValueError):
            pass
    _fsync_dir(r)


def _fsync_dir(d: Path) -> None:
    fd = os.open(d, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


# A dev box may send a new value for a secret the registry already names. It waits here, staged,
# and goes live only with a release the owner approves (the plan lists it): a box must not be
# able to swap a key under a running app (point mail at its own account, say) unseen.
STAGED = ".staged"


def staged_dir(platform: Platform, project: str) -> Path:
    return secret_dir(platform, project) / STAGED


def secret_stage(platform: Platform, project: str, name: str, value: str) -> None:
    _write_secret(staged_dir(platform, project), name, value)


def _fingerprint(p: Path) -> str | None:
    try:
        st = os.lstat(p)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(st.st_mode) or st.st_uid != 0:
        return None
    return f"{st.st_ino}:{st.st_mtime_ns}:{st.st_size}"


def staged(platform: Platform, project: str, names) -> dict[str, str]:
    """{name: fingerprint} of the staged values among names. The fingerprint (inode, mtime,
    size) lets approval prove it applies exactly the value the plan listed."""
    d = staged_dir(platform, project)
    if not d.is_dir():
        return {}
    out = {}
    for n in names:
        if ENV_NAME_RE.match(n) and (f := _fingerprint(d / n)):
            out[n] = f
    return out


def staged_list(platform: Platform, project: str) -> list[tuple[str, float]]:
    d = staged_dir(platform, project)
    if not d.is_dir():
        return []
    return sorted((p.name, p.stat().st_mtime) for p in d.iterdir()
                  if p.is_file() and not p.is_symlink() and ENV_NAME_RE.match(p.name))


def live_versions(platform: Platform, project: str, names) -> dict[str, str]:
    """{name: fingerprint or ""} of the live values: a plan records them, and approval refuses
    when one changed since (another target's release applied a staged value, or the operator
    set one), so no plan goes live with a value it didn't list."""
    d = secret_dir(platform, project)
    return {n: (_fingerprint(d / n) or "") for n in names if ENV_NAME_RE.match(n)}


# Applying staged values is journaled by release id in the staged directory, so a crash at any
# point can be settled once that release's outcome is known (settle_secrets, from reconcile):
#   .claim-<rid>-<NAME>   the planned file, taken out of reach of a box that sends again
#   .prev-<rid>-<NAME>    the live value it replaced (a hard link)
#   .none-<rid>-<NAME>    there was no live value
# Values go live with the release or not at all: on nothing-activated or rolled-back the old
# values come back and the new ones are staged again. Every step holds the project's secrets
# lock (secrets_lock).
CLAIM, PREV, NONE = ".claim-", ".prev-", ".none-"
SECRETS_LOCK = "_secrets"         # Store.lock(project, SECRETS_LOCK): stage, set, apply, settle


def _journal(d: Path, kind: str, rid: str, name: str) -> Path:
    return d / f"{kind}{rid}-{name}"


def _parse_journal(fname: str):
    for kind in (CLAIM, PREV, NONE):
        if fname.startswith(kind):
            rid, sep, name = fname[len(kind):].partition("-")
            if sep and re.fullmatch(r"[0-9a-f]{8}", rid) and ENV_NAME_RE.match(name):
                return kind, rid, name
    return None


def claim_staged(platform: Platform, project: str, rid: str, planned: dict[str, str]) -> None:
    """Take every planned staged file (rename to .claim-<rid>-NAME) and check its fingerprint
    on the claimed file: a value a box sends meanwhile lands beside it and stays staged, so it
    can't slip in between check and rename. On any mismatch every claim goes back and
    ConfigError is raised; nothing changed."""
    _claim(staged_dir(platform, project), rid, planned,
           lambda c: read_secret(c, remember=False))   # same checks as a live secret; not a needle yet


def _claim(d: Path, rid: str, planned: dict[str, str], check, fingerprint=None) -> None:
    fingerprint = fingerprint or _fingerprint
    done: list[str] = []
    try:
        for n, fp in sorted(planned.items()):
            if not ENV_NAME_RE.fullmatch(n):
                raise ConfigError(f"bad secret name {n!r} in the plan")
            c = _journal(d, CLAIM, rid, n)
            try:
                os.rename(d / n, c)
            except FileNotFoundError:
                raise ConfigError(f"the staged value of {n} is gone since planning") from None
            done.append(n)
            if fingerprint(c) != fp:
                raise ConfigError(f"the staged value of {n} changed since planning")
            check(c)
    except BaseException:
        for n in done:
            _restage(d, n, _journal(d, CLAIM, rid, n))
        raise
    _fsync_dir(d)


def promote_claimed(platform: Platform, project: str, rid: str, applied: list[str]) -> None:
    """Make the claimed values live, keeping each old value aside first. `applied` grows as each
    one goes live, so a caller sees what changed even if this raises."""
    _promote(staged_dir(platform, project), secret_dir(platform, project), rid, applied)


def _promote(d: Path, live: Path, rid: str, applied: list[str]) -> None:
    for c in sorted(d.iterdir()):
        j = _parse_journal(c.name)
        if not j or j[0] != CLAIM or j[1] != rid:
            continue
        n = j[2]
        if os.lstat(c).st_size == 0:
            # A removal (box env only: an empty staged file; values are never empty). The live
            # file moves to .prev in one rename, so it is either live or kept aside, never lost.
            if (live / n).exists():
                os.rename(live / n, _journal(d, PREV, rid, n))
                _fsync_dir(live)
            _fsync_dir(d)
            c.unlink()
            _fsync_dir(d)
            applied.append(n)
            continue
        if (live / n).exists():
            os.link(live / n, _journal(d, PREV, rid, n))
        else:
            os.close(os.open(_journal(d, NONE, rid, n), os.O_WRONLY | os.O_CREAT | os.O_EXCL
                             | os.O_NOFOLLOW, 0o600))
        _fsync_dir(d)
        os.replace(c, live / n)
        _fsync_dir(live)
        applied.append(n)


def settle_secrets(platform: Platform, project: str, rid: str, keep: bool) -> list[str]:
    """After the release's outcome: keep the new values (drop the old copies) or put the old
    values back and stage the new ones again (unless a newer value was sent meanwhile).
    Returns the names it reverted."""
    return _settle_dir(staged_dir(platform, project), secret_dir(platform, project), rid, keep)


def _settle_dir(d: Path, live: Path, rid: str, keep: bool) -> list[str]:
    if not d.is_dir():
        return []
    reverted = []
    for p in sorted(d.iterdir()):
        j = _parse_journal(p.name)
        if not j or j[1] != rid:
            continue
        kind, _, n = j
        if kind == CLAIM:                 # claimed, never promoted (or a removal's leftover)
            _restage(d, n, p)
            continue
        if kind == PREV and not os.path.lexists(live / n):
            # A removal that went through (a replacement keeps the live file throughout).
            if keep:
                retire(p, live, n)        # the old value, removed for good
            else:
                try:                      # the removal is staged again…
                    os.close(os.open(d / n, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                                     | os.O_NOFOLLOW, 0o600))
                except FileExistsError:
                    pass                  # …unless a newer edit was sent meanwhile
                os.replace(p, live / n)   # the old value is live again
                reverted.append(n)
            p.unlink(missing_ok=True)
            continue
        promoted = (live / n).exists() and not (
            kind == PREV and os.lstat(live / n).st_ino == os.lstat(p).st_ino)
        if not keep and promoted:
            try:
                os.link(live / n, d / n)  # the new value is staged again…
            except FileExistsError:
                pass                      # …unless a box sent a newer one meanwhile
            retire(live / n, live, n)     # containers had it while it was live
            if kind == PREV:
                os.replace(p, live / n)   # the old value is live again
            else:
                (live / n).unlink()
            reverted.append(n)
        elif keep and kind == PREV and promoted:
            retire(p, live, n)            # the old value, replaced for good
        p.unlink(missing_ok=True)
    _fsync_dir(live)
    _fsync_dir(d)
    return reverted


def pending_journal(platform: Platform, project: str) -> set[str]:
    """Release ids with an apply that hasn't been settled."""
    return _pending(staged_dir(platform, project))


def _pending(d: Path) -> set[str]:
    if not d.is_dir():
        return set()
    return {j[1] for p in d.iterdir() if (j := _parse_journal(p.name))}


def _restage(d: Path, name: str, claim: Path) -> None:
    """Put a claimed value back as staged, unless a newer one was sent meanwhile."""
    try:
        os.link(claim, d / name)
    except FileExistsError:
        pass
    claim.unlink(missing_ok=True)


def staged_drop(platform: Platform, project: str, name: str) -> bool:
    p = staged_dir(platform, project) / name
    if ENV_NAME_RE.match(name) and p.is_file() and not p.is_symlink():
        p.unlink()
        return True
    return False


def secret_list(platform: Platform, project: str) -> list[tuple[str, float]]:
    d = secret_dir(platform, project)
    if not d.is_dir():
        return []
    return sorted((p.name, p.stat().st_mtime) for p in d.iterdir()
                  if p.is_file() and not p.is_symlink() and ENV_NAME_RE.match(p.name))


def parse_env_file(text: str) -> dict[str, str]:
    """KEY=VALUE lines of a .env file (comments, blank lines, `export `, simple quotes)."""
    out = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        k, sep, v = line.partition("=")
        if not sep:
            continue
        k, v = k.strip(), v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
            v = v[1:-1]
        out[k] = v
    return out


# ------------------------------------------------------------------ box env

# A target's own env, set by the project's dev boxes and approved per batch with a release
# (docs/PLAN-box-env.md): secrets/<p>/.box/<target>/<NAME>. A separate store, so a box value
# never aliases, shadows or falls back to an operator secret; under a dot name, so the global
# redactor (cfg.redact) and the snapshot needle scan of the project never read it: a box chose
# these values, and as needles they could blank out text the owner must read. Only the target's
# public component gets them; never jobs, [migrate], diag, sanitize or other components.
BOX = ".box"
BOX_MAX_NAMES = 64
BOX_MAX_BYTES = 128 * 1024     # all values of a target together
BOX_VALUE_MAX = 8192           # one line, like a box's value for an operator secret
_BOX_VALUE_RE = re.compile(r"[^\x00-\x1f\x7f]{1,%d}" % BOX_VALUE_MAX)
_ROOT_UID = 0                  # tests run as an ordinary user and set their own


def _box_name(n: str) -> bool:
    return bool(ENV_NAME_RE.fullmatch(n))    # fullmatch: "NAME\n" is not a name


def _box_dir_ok(d: Path, where: str) -> bool:
    """False when d doesn't exist; True for a real root-only directory; anything else (a
    file, a symlink, other owners or modes) raises: a broken store is never read as empty."""
    try:
        st_ = os.lstat(d)
    except FileNotFoundError:
        return False
    if not stat.S_ISDIR(st_.st_mode) or st_.st_uid != _ROOT_UID or st_.st_mode & 0o077:
        raise ConfigError(f"{where}: {d} must be a root-owned directory with mode 0700")
    return True


def _read_box(p: Path, where: str) -> str:
    """A box value exactly as stored: no strip (a password keeps its spaces; a newline is
    refused by box_value_ok, not removed)."""
    try:
        fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError as e:
        raise ConfigError(f"{where}: {p.name} is not a regular file ({type(e).__name__})") from None
    try:
        st_ = os.fstat(fd)
        if not stat.S_ISREG(st_.st_mode) or st_.st_uid != _ROOT_UID or st_.st_mode & 0o077:
            raise ConfigError(f"{where}: {p.name} must be a root-owned file with mode 0600")
        raw = os.read(fd, BOX_VALUE_MAX * 4 + 1)
    finally:
        os.close(fd)
    try:
        return raw.decode()
    except UnicodeDecodeError:
        raise ConfigError(f"{where}: {p.name} is not UTF-8") from None


def box_dir(platform: Platform, project: str, target: str) -> Path:
    return secret_dir(platform, project) / BOX / target


def box_users(platform: Platform, project: str, name: str) -> list[str]:
    """The targets whose box env holds this name (live or staged)."""
    b = secret_dir(platform, project) / BOX
    if not b.is_dir() or not ENV_NAME_RE.match(name):
        return []
    return sorted(d.name for d in b.iterdir() if not d.name.startswith(".")
                  and ((d / name).exists() or (d / STAGED / name).exists()))


def box_enabled(t: Target) -> bool:
    return t.box_env and t.kind != "gateway"


def box_refusal(platform: Platform, project: Project, name: str) -> str | None:
    """Why the project's boxes may not use this name for a target's env (None: they may).
    Conflicts are refused, never settled by precedence: no name the registry, huta itself or
    an operator secret file of the project already uses, and no canary."""
    from .cfg import RESERVED_ENV, registry_names
    from .monitor import MONITOR_VARS
    if not _box_name(name):
        return "not an allowed variable name (A-Z, 0-9, _; 64 at most)"
    if name in RESERVED_ENV or name.startswith("HUTA_"):
        return "reserved"
    if name == "DATABASE_URL" or name in MONITOR_VARS:
        return "huta sets it"
    if name in registry_names(project.targets):
        return "the host registry already uses it"
    if any(name in x.snapshot.get("canaries", []) for x in project.targets.values()):
        return "the host registry already uses it"     # a canary: never say which
    if (secret_dir(platform, project.name) / name).exists():
        return "the host already has a secret of that name"
    return None


def box_value_ok(value: str) -> bool:
    return isinstance(value, str) and bool(_BOX_VALUE_RE.fullmatch(value))


def box_env(platform: Platform, project: Project, t: Target,
            with_values: bool = True) -> dict[str, str]:
    """The target's live box env, name -> value (or the placeholder, for plans). A store that
    breaks a rule now (the registry took a name since, box env was turned off, over a cap) is
    refused with ConfigError, so a plan or a start fails closed instead of choosing. Values are
    read without entering the redaction cache (box_needles redacts them where they belong)."""
    where = f"box env of {project.name}/{t.name}"
    d = box_dir(platform, project.name, t.name)
    if not os.path.lexists(d.parent):
        return {}                    # no box env in this project (the common case)
    # Every directory from the project's down is checked, so no link can swap in another tree.
    for x in (d.parent.parent, d.parent, d):
        if not _box_dir_ok(x, where):
            return {}
    names = sorted(p.name for p in d.iterdir() if not p.name.startswith("."))
    if not names:
        return {}
    if not box_enabled(t):
        raise ConfigError(f"{where}: box_env is off for this target but {d} holds "
                          f"{', '.join(names)}; remove them")
    if len(names) > BOX_MAX_NAMES:
        raise ConfigError(f"{where}: {len(names)} names, at most {BOX_MAX_NAMES}")
    out, total = {}, 0
    for n in names:
        why = box_refusal(platform, project, n)
        if why:
            raise ConfigError(f"{where}: {n}: {why}; remove it from {d}")
        v = _read_box(d / n, where)
        if not box_value_ok(v):
            raise ConfigError(f"{where}: {n}: one line of 1..{BOX_VALUE_MAX} characters, "
                              "no control characters")
        total += len(v.encode())
        out[n] = v if with_values else SECRET_PLACEHOLDER
    if total > BOX_MAX_BYTES:
        raise ConfigError(f"{where}: {total} bytes of values, at most {BOX_MAX_BYTES}")
    return out


# Edits wait in .box/<target>/.staged/<NAME> until a release of that target the owner approves
# applies them: a value is a file with it, a removal an empty file (values are never empty).
# Applying uses the same journal as operator secrets (claim, .prev/.none, settle by outcome),
# per target, under the project's secrets lock.

def box_staged_dir(platform: Platform, project: str, target: str) -> Path:
    return box_dir(platform, project, target) / STAGED


def _box_root_dirs(platform: Platform, project: str, target: str) -> Path:
    """Create (root 0700) and return the target's staged directory."""
    d = box_dir(platform, project, target)
    for x in (secret_dir(platform, project), d.parent, d, d / STAGED):
        _root_dir(x)
    return d / STAGED


def box_live(platform: Platform, project: str, target: str) -> dict[str, str]:
    """{name: fingerprint} of the live box values (what a plan records and approval checks)."""
    d = box_dir(platform, project, target)
    if not d.is_dir():
        return {}
    return {p.name: _box_fp(p) for p in sorted(d.iterdir())
            if not p.name.startswith(".") and _box_name(p.name)}


def box_staged(platform: Platform, project: str, target: str) -> dict[str, str]:
    """{name: fingerprint} of the staged edits (values and removals)."""
    d = box_staged_dir(platform, project, target)
    if not d.is_dir():
        return {}
    return {p.name: _box_fp(p) for p in sorted(d.iterdir())
            if _box_name(p.name) and stat.S_ISREG(os.lstat(p).st_mode)}


def _box_fp(p: Path) -> str | None:
    """Like _fingerprint (inode, mtime, size), for the store's owner (_ROOT_UID)."""
    try:
        st_ = os.lstat(p)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(st_.st_mode) or st_.st_uid != _ROOT_UID:
        return None
    return f"{st_.st_ino}:{st_.st_mtime_ns}:{st_.st_size}"


def box_edits(platform: Platform, project: Project, t: Target) -> dict[str, str | None]:
    """The staged edits as they would apply: name -> new value, or None for a removal. Checked
    together with what is live (names, values, caps), so a plan never lists a batch that would
    then refuse to start. Raises ConfigError."""
    out = _box_pending(platform, project, t)
    if out:
        _box_caps({**box_env(platform, project, t), **out}, f"box env of {project.name}/{t.name}")
    return out


def _box_pending(platform: Platform, project: Project, t: Target) -> dict[str, str | None]:
    """box_edits without the caps: staging checks those on what the new batch would leave, so
    a batch a crash cut in half (more names for a moment than its whole) can be sent again."""
    where = f"box env of {project.name}/{t.name}"
    staged = box_staged(platform, project.name, t.name)
    if not staged:
        return {}
    if not box_enabled(t):
        raise ConfigError(f"{where}: box_env is off for this target but edits are staged "
                          f"({', '.join(staged)}); discard them")
    box_env(platform, project, t)        # the live store must be sound as well
    d = box_staged_dir(platform, project.name, t.name)
    out: dict[str, str | None] = {}
    for n in staged:
        why = box_refusal(platform, project, n)
        if why:
            raise ConfigError(f"{where}: staged {n}: {why}; discard it")
        v = _read_box(d / n, where)
        if v == "":
            out[n] = None
        elif not box_value_ok(v):
            raise ConfigError(f"{where}: staged {n}: not a one-line value")
        else:
            out[n] = v
    return out


BOX_FULL_HINT = ("; `huta env list` shows what each name takes; `huta env rm` stages removals "
                 "(they free room at once and go live with the same release), `huta env "
                 "discard` drops staged edits")


def _box_caps(env: dict[str, str | None], where: str) -> None:
    env = {k: v for k, v in env.items() if v is not None}
    if len(env) > BOX_MAX_NAMES:
        raise ConfigError(f"{where}: {len(env)} names, at most {BOX_MAX_NAMES}{BOX_FULL_HINT}")
    total = sum(len(v.encode()) for v in env.values())
    if total > BOX_MAX_BYTES:
        raise ConfigError(f"{where}: {total} bytes of values, at most {BOX_MAX_BYTES}"
                          f"{BOX_FULL_HINT}")


def box_stage(platform: Platform, project: Project, t: Target,
              edits: dict[str, str | None], part: bool = False) -> list[str]:
    """Stage a batch: name -> value, or None to remove a live name. The whole batch is checked
    first (names, values, the caps of what would result with everything already staged) and
    refused whole; then each edit is written (unique temp file, rename, directory fsync). The
    caller holds the project's secrets lock. Sending the same value again changes nothing.
    Returns the names whose staged edit changed."""
    where = f"box env of {project.name}/{t.name}"
    if not box_enabled(t):
        raise ConfigError(f"{where}: box_env is off for this target")
    if not edits:
        raise ConfigError(f"{where}: nothing to stage")
    live = box_env(platform, project, t)
    pending = _box_pending(platform, project, t)
    for n, v in edits.items():
        why = box_refusal(platform, project, n)
        if why:
            raise ConfigError(f"{where}: {n}: {why}")
        if v is None:
            if n not in live:
                raise ConfigError(f"{where}: {n} is not set (discard drops a staged edit)")
        elif not box_value_ok(v):
            raise ConfigError(f"{where}: {n}: one line of 1..{BOX_VALUE_MAX} characters, no "
                              "control characters")
    if part:
        # One part of a batch `box_check` passed whole: what a part leaves in between may be
        # over the caps (a value grows before another shrinks). The staged edits alone must
        # still fit, and the plan checks the result (box_edits).
        _box_caps({**pending, **edits}, where)
    else:
        _box_caps({**live, **pending, **edits}, where)
    d = _box_root_dirs(platform, project.name, t.name)
    changed = []
    # Removals first: a batch cut short by a crash then holds no more names than its whole.
    for n, v in sorted(edits.items(), key=lambda kv: (kv[1] is not None, kv[0])):
        if n in pending and pending[n] == v:
            continue                       # this exact edit is already staged
        if n not in pending and v is not None and live.get(n) == v:
            continue                       # already the live value, nothing to apply
        want = "" if v is None else v
        tmp = d / f".{n}.{os.getpid()}.{secrets.token_hex(6)}.new"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            os.write(fd, want.encode())
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, d / n)
        changed.append(n)
    _fsync_dir(d)
    return changed


def box_check(platform: Platform, project: Project, t: Target,
              batch: dict[str, int | None]) -> None:
    """Check a whole batch before a client sends it in several requests: names, removals of
    live names only, and the caps of what it would leave (value lengths only, no values).
    Raises ConfigError naming the first problem; nothing is staged."""
    where = f"box env of {project.name}/{t.name}"
    if not box_enabled(t):
        raise ConfigError(f"{where}: box_env is off for this target")
    live = box_env(platform, project, t)
    pending = _box_pending(platform, project, t)
    sizes: dict[str, int | None] = {n: len(v.encode()) for n, v in live.items()}
    sizes.update({n: (None if v is None else len(v.encode())) for n, v in pending.items()})
    for n, size in batch.items():
        why = box_refusal(platform, project, n)
        if why:
            raise ConfigError(f"{where}: {n}: {why}")
        if size is None and n not in live:
            raise ConfigError(f"{where}: {n} is not set (discard drops a staged edit)")
        sizes[n] = size
    _box_caps({n: "x" * s for n, s in sizes.items() if s is not None}, where)


def box_discard(platform: Platform, project: str, target: str, names=None) -> list[str]:
    """Drop staged edits (all, or the named ones); live values stay. The caller holds the
    project's secrets lock."""
    d = box_staged_dir(platform, project, target)
    if not d.is_dir():
        return []
    out = []
    for n in sorted(box_staged(platform, project, target)):
        if names is None or n in names:
            (d / n).unlink()
            out.append(n)
    if out:
        _fsync_dir(d)
    return out


def box_remove_now(platform: Platform, project: str, target: str, names) -> list[str]:
    """Remove live box values at once (the operator, when box_env is off), each retired first
    so logs are still redacted against it; staged edits of those names go too."""
    live, d = box_dir(platform, project, target), box_staged_dir(platform, project, target)
    out = []
    for n in names:
        p = live / n
        if _box_name(n) and p.is_file() and not p.is_symlink():
            retire(p, live, n)
            p.unlink()
            out.append(n)
        if _box_name(n) and (d / n).is_file():
            (d / n).unlink()
    _fsync_dir(live)
    return out


def box_list(platform: Platform, project: str, target: str
             ) -> list[tuple[str, str, float, int | None]]:
    """(name, state, mtime, bytes): state "live", "live, new value staged", "live, removal
    staged" or "new, staged"; bytes is what the name takes once the staged edits apply (None
    for a staged removal), the length the box sent, never a value."""
    live, d = box_dir(platform, project, target), box_staged_dir(platform, project, target)
    rows = {}
    for n in box_live(platform, project, target):
        st = os.lstat(live / n)
        rows[n] = ("live", st.st_mtime, st.st_size)
    for n in box_staged(platform, project, target):
        st = os.lstat(d / n)
        removal = st.st_size == 0
        state = ("live, removal staged" if removal else "live, new value staged") \
            if n in rows else "new, staged"
        rows[n] = (state, st.st_mtime, None if removal else st.st_size)
    return [(n, *row) for n, row in sorted(rows.items())]


def box_list_text(platform: Platform, project: str, target: str) -> str:
    """box_list for a person: a row per name and what the target uses of its caps once the
    staged edits apply."""
    rows = box_list(platform, project, target)
    if not rows:
        return "(no box env)"
    out = [f"{n:<32} {s}, {time.strftime('%m-%d %H:%M', time.localtime(m))}"
           + ("" if b is None else f", {b} B") for n, s, m, b in rows]
    kept = [b for *_, b in rows if b is not None]
    out.append(f"uses {len(kept)} of {BOX_MAX_NAMES} names, {sum(kept)} of {BOX_MAX_BYTES} "
               "bytes (staged edits counted); retired values don't count")
    return "\n".join(out)


def box_claim(platform: Platform, project: str, target: str, rid: str,
              planned: dict[str, str]) -> None:
    where = f"box env of {project}/{target}"
    if any(fp is None for fp in planned.values()):
        raise ConfigError(f"{where}: a planned edit has no fingerprint")
    _claim(box_staged_dir(platform, project, target), rid, planned,
           lambda c: os.lstat(c).st_size == 0 or _read_box(c, where), _box_fp)


def box_promote(platform: Platform, project: str, target: str, rid: str,
                applied: list[str]) -> None:
    _promote(box_staged_dir(platform, project, target), box_dir(platform, project, target),
             rid, applied)


def _box_targets(platform: Platform, project: str) -> list[str]:
    b = secret_dir(platform, project) / BOX
    if not b.is_dir():
        return []
    return sorted(x.name for x in b.iterdir() if not x.name.startswith(".") and x.is_dir()
                  and not x.is_symlink())


def box_settle(platform: Platform, project: str, rid: str, keep: bool) -> list[str]:
    """Settle the release's box journal (whichever target holds it). Returns reverted names."""
    out = []
    for tn in _box_targets(platform, project):
        out += _settle_dir(box_staged_dir(platform, project, tn), box_dir(platform, project, tn),
                           rid, keep)
    return out


def box_pending_journal(platform: Platform, project: str) -> set[str]:
    out: set[str] = set()
    for tn in _box_targets(platform, project):
        out |= _pending(box_staged_dir(platform, project, tn))
    return out


def box_needles(platform: Platform, project: str, target: str) -> list[str]:
    """What redacts the target's own output (its slots' logs, its crashes, its snapshots): its
    live box values and the ones retired in the last RETIRED_DAYS, with the forms cfg.needles
    derives, longest first. Best effort: an unreadable file is skipped, never a reason for a
    log line to be lost."""
    from .cfg import MIN_NEEDLE, RETIRED, RETIRED_DAYS, needles
    import time
    base = secret_dir(platform, project) / BOX
    files = []
    d = base / target
    if d.is_dir():
        files += [p for p in d.iterdir() if not p.name.startswith(".")]
    r = base / RETIRED
    if r.is_dir():
        for p in r.iterdir():
            parts = p.name.split(".")
            try:
                fresh = time.time() - int(parts[2]) < RETIRED_DAYS * 86400
            except (IndexError, ValueError):
                continue
            if parts[0] == target and fresh:
                files.append(p)
    out: set[str] = set()
    for p in files:
        try:
            v = _read_box(p, "box needles")
        except ConfigError:
            continue
        v = v.strip()
        if len(v) >= MIN_NEEDLE:
            out |= needles(v)
    return sorted(out, key=len, reverse=True)


# ------------------------------------------------------------------ environment

def upstream_var(name: str) -> str:
    return "HUTA_UPSTREAM_" + name.upper().replace("-", "_")


def environment(platform: Platform, project: Project, t: Target, sha: str, slot: str,
                with_secrets: bool, app: dict | None = None, pg_role: str = "app") -> dict[str, str]:
    """The container's environment. with_secrets=False puts a placeholder where each secret
    goes (for plans: names only, never values). With a release that asks for the target's
    Postgres: DATABASE_URL for the given role (DESIGN-v2 §4)."""
    env = dict(t.env)
    if app is not None and t.postgres and (app.get("state") or {}).get("kind") == "postgres":
        from .pg import database_url
        env["DATABASE_URL"] = database_url(platform, project, t, pg_role, with_secrets)
    for name in t.secrets:
        env[name] = secret_value(platform, project.name, name) if with_secrets else SECRET_PLACEHOLDER
    if t.monitor and app is not None and app.get("monitor"):
        from . import monitor as M        # docs/PLAN-monitoring.md §3
        env.update(M.env_for(platform, project, t, app, sha, with_secrets)[0])
    if egress_for(platform, project, t, app):
        proxy = f"http://{EGRESS_HOST}:{platform.egress_port}"
        # Both cases, and ALL_PROXY cleared, so a variable baked into the image can't pick
        # another route. Plain-HTTP requests reach the daemon too, which refuses them clearly.
        # The egress host itself is dialed directly: its upstream ports (HUTA_UPSTREAM_*) are
        # plain TCP forwards, and the proxy refuses the host's own addresses anyway.
        direct = f"localhost,127.0.0.1,{EGRESS_HOST}"
        env.update({"HTTPS_PROXY": proxy, "https_proxy": proxy, "HTTP_PROXY": proxy,
                    "http_proxy": proxy, "ALL_PROXY": "", "all_proxy": "",
                    "NO_PROXY": direct, "no_proxy": direct,
                    "NODE_USE_ENV_PROXY": "1"})
    for u in t.upstreams:
        env[upstream_var(u)] = f"{EGRESS_HOST}:{platform.upstreams[u]['port']}"
    env.update({"RELEASE_SHA": sha, "HUTA_PROJECT": project.name, "HUTA_TARGET": t.name,
                "HUTA_SLOT": slot})
    return env


def component_environment(platform: Platform, project: Project, t: Target, sha: str, slot: str,
                          cname: str, public: bool, with_secrets: bool,
                          app: dict | None = None) -> dict[str, str]:
    """A component's environment when a slot has several (DESIGN-v2 §3): the target's env and
    egress for all; the target's secrets only for the public component; the registry's
    per-component env and secrets on top."""
    env = environment(platform, project, t, sha, slot, with_secrets, app)
    c = t.components.get(cname, {})
    if not public:
        for n in t.secrets:
            env.pop(n, None)
        if not c.get("monitor_env"):
            from .monitor import MONITOR_VARS
            for n in MONITOR_VARS:
                if n not in t.env:
                    env.pop(n, None)
    env.update(c.get("env", {}))
    for n in c.get("secrets", []):
        env[n] = secret_value(platform, project.name, n) if with_secrets else SECRET_PLACEHOLDER
    env["HUTA_COMPONENT"] = cname
    if app is not None and "NO_PROXY" in env:
        # The slot's other components are reached directly, never through the egress proxy.
        direct = ",".join([env["NO_PROXY"], *app["order"], *(["postgres"] if "DATABASE_URL" in env else [])])
        env["NO_PROXY"] = env["no_proxy"] = direct
    return env


def compose_escape(env: dict[str, str]) -> dict[str, str]:
    """Compose interpolates $ in its file; a value is data, so every $ is doubled."""
    return {k: v.replace("$", "$$") for k, v in env.items()}


# ------------------------------------------------------------------ data

def data_paths(platform: Platform, t: Target) -> tuple[Path, Path]:
    """(image file, mount point)."""
    base = platform.state_dir / "data" / t.project
    return base / f"{t.name}.img", base / t.name


def data_mount(app: dict) -> str | None:
    """Where the public component mounts the data volume (v1: the only component)."""
    return SP.public(app).get("data")


def concurrent_safe(app: dict, t: Target | None = None) -> bool:
    """Two releases may run at once: no data, or both the repo (concurrent_safe) and the host
    (data.concurrent) say so."""
    writers = [c for c in app["components"].values() if c.get("data")]
    if not writers:
        return True
    return all(bool(c.get("concurrent_safe", False)) for c in writers) \
        and bool(t and t.data and t.data.get("concurrent"))


# ------------------------------------------------------------------ hardening (shared)

def hardening(project: Project, t: Target, limits: dict | None = None) -> dict:
    lim = t.limits if limits is None else limits
    tmp = size_bytes(lim["tmp"], "limits.tmp", 1 << 20, 4 << 30) if "tmp" in lim else 16 << 20
    return {
        "user": f"{project.uid}:{project.uid}",
        "read_only": True,
        "tmpfs": [f"/tmp:size={tmp},mode=1777"],
        "cap_drop": ["ALL"],
        "security_opt": ["no-new-privileges:true"],
        "mem_limit": str(lim.get("memory", "256m")),
        "cpus": float(lim.get("cpus", 1)),
        "pids_limit": int(lim.get("pids", 128)),
        "dns": [NO_DNS],
    }


def egress_for(platform: Platform, project: Project, t: Target, app: dict | None) -> list[str]:
    """Where a release's containers may connect out: the registry's allowlist, plus the Bugsink
    DSN host when this release gets SENTRY_DSN (the repo asks, the registry grants, the DSN
    exists; docs/PLAN-monitoring.md §3)."""
    own = t.egress_allow
    if t.monitor_egress and app is not None and app.get("monitor"):
        from . import monitor as M
        if "SENTRY_DSN" in M.env_for(platform, project, t, app, "", with_secrets=False)[0]:
            own = own + [e for e in t.monitor_egress if e not in own]
    return own


def needs_gateway(t: Target, platform: Platform | None = None, project: Project | None = None,
                  app: dict | None = None) -> bool:
    if t.upstreams or t.egress_allow:
        return True
    return bool(platform and project and egress_for(platform, project, t, app))


def docker_run_args(platform: Platform, project: Project, t: Target, app: dict, network: str,
                    env: dict[str, str], name: str, labels: dict[str, str],
                    component: str | None = None) -> list[str]:
    """`docker run` flags matching the compose slots, for jobs. component: which component's
    limits and data mount apply (default: the public one)."""
    comp = app["components"][component] if component else SP.public(app)
    h = hardening(project, t, (t.components.get(component, {}).get("limits") or None)
                  if component else None)
    args = ["--name", name, "--network", network, "--user", h["user"], "--read-only",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true",
            "--memory", h["mem_limit"], "--cpus", str(h["cpus"]),
            "--pids-limit", str(h["pids_limit"]), "--tmpfs", h["tmpfs"][0], "--pull", "never",
            "--dns", NO_DNS,
            # Output reaches the journal only through huta's redactor, not Docker's log store
            # (job secrets review, codex #2).
            "--log-driver", "none"]
    for k, v in labels.items():
        args += ["--label", f"{k}={v}"]
    if needs_gateway(t, platform, project, app):
        args += ["--add-host", f"{EGRESS_HOST}:host-gateway"]
    mnt = comp.get("data")
    if mnt:
        _img, where = data_paths(platform, t)
        args += ["--mount", f"type=bind,source={where},target={mnt}"]
    # --env NAME only: the values come from huta's own environment for this call, so they
    # never appear on a command line (ps).
    for k in env:
        args += ["--env", k]
    return args

