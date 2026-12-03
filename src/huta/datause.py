"""How full a data volume is, and what fills it (docs/PLAN-data-files.md, D1): the warning step
of `huta monitor tick`, the `huta status` data line, and `huta data du|ls` for a box and the
operator. D2: `huta data rm|prune` in the live release's cleanable directories, without a tap
(the operator on the host: anywhere in the volume), with the owner's 🧹 notice. D3: a box's
rm/prune wholly outside them becomes a plan the owner approves (dataop.py). The reads and
deletes themselves run in datafs's children (deadline, confinement, the project's uid).

Names in answers are the app's (directory and file names on the volume): each passes the log
gate (the project's log_drop, cfg.redact, the target's own box needles), then control, format
and bidi characters are shown as \\u… escapes, so a name can't hide a secret, forge a line or
reorder what the reader sees.
"""

from __future__ import annotations

import fcntl
import html
import json
import os
import re
import time
import unicodedata
from pathlib import Path

from . import data as D
from . import datafs as F
from .cfg import ConfigError, Platform, Project, Target
from .runtime import data_paths

ANSWER_MAX = 64 << 10          # bytes of one du/ls answer's text
NAME_SHOWN = 300               # characters of one path in an answer
DEPTH_DEFAULT = 2
DEPTH_MAX = {"dirs": 3, "files": 4}
LOCK = "_data-{t}"             # Store.acquire(project, LOCK): one du/ls/rm/prune at a time
LEVELS = (95, 99)              # besides the registry's warn
REARM = 5                      # a level fires again once use fell this many points below it
WARN_BUDGET = 40               # seconds the warning step may take in one tick
BAD_CATEGORIES = ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp")   # control, format/bidi, line breaks
MAX_PATHS = 100                # paths in one huta data rm
AGE_RE = re.compile(r"(\d{1,7})(m|h|d)")
AGE_MIN, AGE_MAX = 3600, 3650 * 86400
GLOB_MAX = 64
NOTICE_EVERY = 600             # seconds: at most one 🧹 notice per target this often
OPEN_NOTE_BYTES = 64 << 20     # unlinked minus freed above this (and 2x) says "still open"
KNOWN_FOR = 86400              # a du's cleanable total is quoted in the warning this long


def human(n: int | float) -> str:
    """1023 B, 1.5 KiB, 12.0 MiB, 1.8 GiB."""
    n = float(n)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if n < 1024 or unit == "GiB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TiB"


def gib(n: int) -> str:
    """Bytes as GiB for the warning: one decimal, "2" rather than "2.0"."""
    s = f"{n / 2**30:.1f}"
    return s[:-2] if s.endswith(".0") else s


def escape(text: str) -> str:
    """Control, format (bidi), surrogate, private-use, unassigned and line-break characters
    as \\u… escapes (\\U… above the BMP)."""
    out = []
    for c in text:
        if unicodedata.category(c) in BAD_CATEGORIES:
            out.append(f"\\u{ord(c):04x}" if ord(c) < 0x10000 else f"\\U{ord(c):08x}")
        else:
            out.append(c)
    return "".join(out)


class Namer:
    """The gate every name in an answer passes (module docstring)."""

    def __init__(self, platform: Platform, project: Project, t: Target):
        from . import logs as L
        from . import runtime as R
        self.L = L
        self.drop = project.log_drop
        self.own = R.box_needles(platform, project.name, t.name)
        self.withheld = 0

    def __call__(self, name: str) -> str:
        g = self.L.gate(name, self.drop, self.own)
        if g is None:
            self.withheld += 1
            return "‹name withheld (log_drop)›"
        g = escape(g)
        return g if len(g) <= NAME_SHOWN else g[:NAME_SHOWN] + "…"


# ------------------------------------------------------------------ use now

def use_line(platform: Platform, t: Target) -> str:
    """The `huta status` data line: blocks and inodes, ⚠️ at or above the target's warn."""
    _img, where = data_paths(platform, t)
    if not D.mounted(where):
        return "data: not mounted"
    s = F.statvfs(where)
    if s is None:
        return f"data: no answer in {F.STATVFS_SECONDS} s (a backup may have the volume frozen)"
    if not s["size"]:
        return "data: empty volume"
    b, i = F.use(s)
    w = D.warn_at(t)
    flag = lambda p: " ⚠️" if p >= w else ""  # noqa: E731
    return (f"data: {human(s['used'])} used of {human(s['size'])} ({b:.0f} %){flag(b)}, "
            f"inodes {i:.0f} %{flag(i)}" + (f" · warning at {w} %" if max(b, i) >= w else ""))


# ------------------------------------------------------------------ du / ls

def check_request(t: Target, action: str, rel: str, depth: int | None, host: bool) -> int:
    """The refusals that need no look at the volume. Returns the depth to walk. On the host
    (the operator, root) browse doesn't apply: the operator may see names anyway."""
    who = f"{t.project}/{t.name}"
    if not t.data:
        raise ConfigError(f"{who} has no data volume (no data in the host registry)")
    level = "files" if host else D.browse(t)
    if level == "off":
        raise ConfigError(f"browse is off for {who} (the registry's data.browse); "
                          "ask the operator")
    if action == "ls" and level != "files":
        raise ConfigError(f"huta data ls needs browse = \"files\" for {who} (it is \"{level}\": "
                          "directory sizes only); huta data du shows them")
    if action == "ls" and depth is not None:
        raise ConfigError("--depth is for huta data du")
    d = DEPTH_DEFAULT if depth is None else depth
    if not 1 <= d <= DEPTH_MAX[level]:
        raise ConfigError(f"--depth must be 1..{DEPTH_MAX[level]} for {who} (browse = \"{level}\")")
    try:
        F.check_rel(rel)
    except F.DataFsError as e:
        raise ConfigError(str(e)) from None
    return d


def read(platform: Platform, st, project: Project, t: Target, action: str, rel: str = "",
         depth: int | None = None, who: str = "host", host: bool = False) -> dict:
    """huta data du|ls: {"text", "at_least"}. Takes the target's data lock (never waits: a
    busy volume answers "try again") and records an event with counts, never names. A refused
    or timed-out read is recorded too, with its outcome only."""
    t0 = time.monotonic()
    try:
        return _read(platform, st, project, t, action, rel, depth, who, host)
    except ConfigError as e:
        st.event(f"data-{action}", f"{who}: refused ({getattr(e, 'outcome', 'refused')}) after "
                 f"{time.monotonic() - t0:.1f} s", None, project.name, t.name)
        raise


def _refused(outcome: str, msg: str) -> ConfigError:
    """A refusal with a short outcome word for its event (the text can hold the box's path)."""
    e = ConfigError(msg)
    e.outcome = outcome
    return e


def _read(platform, st, project, t, action, rel, depth, who, host) -> dict:
    d = check_request(t, action, rel, depth, host)
    level = "files" if host else D.browse(t)
    _img, where = data_paths(platform, t)
    if not D.mounted(where):
        raise _refused("not mounted", f"the data volume of {t.project}/{t.name} is not mounted; "
                       f"ask the operator (huta data ensure {t.project} {t.name})")
    try:
        dev = D.volume_dev(where)
    except (D.DataError, OSError):
        raise _refused("not the volume", f"the data volume of {t.project}/{t.name} is not its "
                       "loop mount; ask the operator") from None
    _rid, roots = live_cleanable(st, t)
    asked = tuple(F.check_rel(rel))
    try:
        fd = st.acquire(project.name, LOCK.format(t=t.name), wait=0)
    except RuntimeError:
        raise _refused("busy", f"a data operation of {t.project}/{t.name} is running; "
                       "try again") from None
    t0 = time.monotonic()
    try:
        try:
            ans = F.walk(where, action, rel, depth=d, files=level == "files", uid=project.uid,
                         dev=dev, marks=_marks(asked, roots) if action == "du" else ())
        except F.DataFsError as e:
            if str(e) == "timeout":
                raise _refused("timeout", f"the data volume of {t.project}/{t.name} did not "
                               f"answer in {F.SECONDS + F.SLACK} s (a backup may have it "
                               "frozen); try again in a minute") from None
            raise _refused("walk refused", f"{escape(rel)}: {e}" if rel else str(e)) from None
    finally:
        os.close(fd)
    took = time.monotonic() - t0
    namer = Namer(platform, project, t)
    s = F.statvfs(where)
    text = (_du_text if action == "du" else _ls_text)(t, rel, d, level, ans, s, namer, roots)
    if action == "du" and not asked and not ans["cut"]:
        _remember_cleanable(platform, t, roots, ans.get("marked", [0, 0])[0])
    st.event(f"data-{action}", f"{who}: {ans['entries']} entries in {took:.1f} s"
             + (f", cut at the {ans['cut']} budget" if ans["cut"] else "")
             + (f", {namer.withheld} names withheld" if namer.withheld else ""),
             None, project.name, t.name)
    return {"text": _fit(text), "at_least": bool(ans["cut"])}


def _fit(text: str) -> str:
    """Within ANSWER_MAX bytes: whole lines, and the cut said."""
    if len(text.encode()) <= ANSWER_MAX:
        return text
    out, size = [], 0
    note = "‹answer cut at 64 KiB; narrow it with DIR or --depth›"
    for line in text.split("\n"):
        n = len(line.encode()) + 1
        if size + n > ANSWER_MAX - 200:
            break
        out.append(line)
        size += n
    return "\n".join(out + [note])


def _head(t: Target, s: dict | None, level: str) -> str:
    if s is None or not s["size"]:
        use = "use unknown"
    else:
        b, i = F.use(s)
        use = f"{human(s['used'])} of {human(s['size'])} used ({b:.0f} %), inodes {i:.0f} %"
    return f"{t.project}/{t.name} data: {use} · browse {level}"


def _cut_note(ans: dict) -> list[str]:
    if not ans["cut"]:
        return []
    why = (f"{F.ENTRIES:,} entries".replace(",", " ") if ans["cut"] == "entries"
           else f"{F.SECONDS} s")
    return [f"AT LEAST: the walk stopped after {why}; every number is a lower bound. "
            "Narrow it with DIR."]


def _du_text(t, rel, depth, level, ans, s, name, roots=()) -> str:
    total = ans["total"]
    where = f"{name(rel.rstrip('/'))}/" if rel else "the volume"
    lines = [_head(t, s, level),
             f"{where}: {human(total[0])} allocated, {human(total[1])} apparent, "
             f"{total[2]} files · depth {depth}", *_cut_note(ans)]
    marks = [tuple(r[:-1].split("/")) for r in roots]
    asked = tuple(F.check_rel(rel))
    if roots:
        alloc, files = ans.get("marked", [0, 0])
        here = [r for r, m in zip(roots, marks) if m[:len(asked)] == asked or asked[:len(m)] == m]
        lines.append(f"in cleanable dirs ({', '.join(name(r) for r in here)}): "
                     f"{human(alloc)} allocated, {files} files" if here else
                     f"cleanable dirs of the live release: {', '.join(name(r) for r in roots)} "
                     "(none below this directory)")
    lines += ["", f"{'allocated':>10}  {'apparent':>10}  {'files':>8}  directory"]
    prefix = rel.rstrip("/") + "/" if rel else ""
    for path, alloc, size, files in ans["dirs"]:
        full = tuple((prefix + path).split("/"))
        tag = "  [cleanable]" if any(full[:len(m)] == m for m in marks) else ""
        lines.append(f"{human(alloc):>10}  {human(size):>10}  {files:>8}  "
                     f"{name(prefix + path)}/{tag}")
    if not ans["dirs"]:
        lines.append("(no directories below)")
    elif ans["dir_count"] > len(ans["dirs"]):
        lines.append(f"(the {len(ans['dirs'])} largest of {ans['dir_count']} directories)")
    if level == "files":
        lines += ["", f"largest files:", f"{'allocated':>10}  {'apparent':>10}  type  file"]
        for path, alloc, size, kind in ans["files"]:
            lines.append(f"{human(alloc):>10}  {human(size):>10}  {kind:>4}  {name(prefix + path)}")
        if not ans["files"]:
            lines.append("(no files)")
    notes = []
    if ans["links"]:
        notes.append(f"{ans['links']} more hard links to files already counted were counted once")
    if ans["unreadable"]:
        notes.append(f"{ans['unreadable']} entries the app's user can't read were skipped")
    if ans["other_fs"]:
        notes.append(f"{ans['other_fs']} directories on another filesystem were skipped")
    if ans["deep"]:
        notes.append(f"{ans['deep']} directories nested deeper than {F.MAX_NEST} were skipped")
    if name.withheld:
        notes.append(f"{name.withheld} names withheld by the project's log_drop")
    if notes:
        lines += ["", *[f"note: {n}" for n in notes]]
    return "\n".join(lines)


def _ls_text(t, rel, depth, level, ans, s, name, roots=()) -> str:
    where = f"{name(rel.rstrip('/'))}/" if rel else "the volume's top"
    lines = [_head(t, s, level),
             f"{where}: {ans['entries']} entries" + (
                 f", the {len(ans['rows'])} largest shown" if ans["entries"] > len(ans["rows"]) else ""),
             *_cut_note(ans), "",
             f"type  {'allocated':>10}  {'modified':<16}  name"]
    for kind, alloc, mtime, nm, _size in ans["rows"]:
        when = time.strftime("%Y-%m-%d %H:%M", time.gmtime(mtime))
        lines.append(f"{kind:>4}  {human(alloc):>10}  {when:<16}  {name(nm)}{'/' if kind == 'd' else ''}")
    if not ans["rows"]:
        lines.append("(empty)")
    lines += ["", "types: f file, d directory (its own blocks only; du for its contents), "
              "l symlink, p fifo, s socket, c/b device · times UTC"]
    if ans["unreadable"]:
        lines.append(f"note: {ans['unreadable']} entries the app's user can't read were skipped")
    if name.withheld:
        lines.append(f"note: {name.withheld} names withheld by the project's log_drop")
    return "\n".join(lines)


# ------------------------------------------------------------------ cleanable (D2)

def cleanable(app: dict) -> list[str]:
    """A parsed app.toml's [state] cleanable directories ("cache/", …); [] without."""
    return list((app.get("state") or {}).get("cleanable", []))


def live_cleanable(st, t: Target) -> tuple[str | None, list[str]]:
    """(the live release's id, its cleanable directories); (None, []) with nothing live."""
    live = st.live(t.project, t.name)
    if not live:
        return None, []
    rel = st.release(live["release_id"])
    return rel["id"], cleanable(json.loads(rel["app_toml"]))


def _parts(root: str) -> tuple:
    return tuple(root[:-1].split("/"))


def _marks(asked: tuple, roots: list[str]) -> list[tuple]:
    """The cleanable roots as parts below the asked directory (() when it is inside one)."""
    out = []
    for r in map(_parts, roots):
        if r[:len(asked)] == asked:
            out.append(r[len(asked):])
        elif asked[:len(r)] == r:
            out.append(())
    return out


def root_of(parts: tuple, roots: list[str]) -> str | None:
    """The cleanable directory a path lies in (or is), by whole components; None outside."""
    return next((r for r in roots if parts[:len(_parts(r))] == _parts(r)), None)


def _state_file(platform: Platform, name: str) -> Path:
    d = platform.state_dir / "monitor"
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    return d / name


def _locked_json(platform: Platform, name: str, fn):
    """fn(state) → result, with the state file read, changed in place and written under its
    own flock (short: no I/O on a volume inside)."""
    from . import monitor as M
    path = _state_file(platform, name)
    fd = os.open(path.with_suffix(".lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            state = json.loads(path.read_text())
            if not isinstance(state, dict):
                state = {}
        except (OSError, ValueError):
            state = {}
        res = fn(state)
        M._write_json(path, state)
        return res
    finally:
        os.close(fd)


def _remember_cleanable(platform: Platform, t: Target, roots: list[str], alloc: int) -> None:
    """A whole-volume du's total in the cleanable dirs, for the warning (KNOWN_FOR)."""
    def put(state):
        state[f"{t.project}/{t.name}"] = {"bytes": int(alloc), "at": time.time(),
                                           "cleanable": sorted(roots)}
    if roots:
        _locked_json(platform, "data-cleanable.json", put)


def _forget_cleanable(platform: Platform, t: Target) -> None:
    _locked_json(platform, "data-cleanable.json",
                 lambda state: state.pop(f"{t.project}/{t.name}", None))


def known_cleanable(platform: Platform, st, t: Target) -> int | None:
    """Bytes in the cleanable dirs from the last whole-volume du, if it is at most a day old,
    no rm/prune ran since and the live release still declares the same dirs; else None."""
    try:
        rec = json.loads(_state_file(platform, "data-cleanable.json").read_text()) \
            .get(f"{t.project}/{t.name}")
        if not isinstance(rec, dict) or time.time() - float(rec["at"]) > KNOWN_FOR:
            return None
        if rec.get("cleanable") != sorted(live_cleanable(st, t)[1]):
            return None
        return int(rec["bytes"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def parse_age(v) -> int:
    """--older-than: 90m, 36h, 14d; 1h..3650d."""
    m = AGE_RE.fullmatch(v) if isinstance(v, str) else None
    if not m:
        raise ConfigError("--older-than is an age like 36h or 14d")
    n = int(m.group(1)) * {"m": 60, "h": 3600, "d": 86400}[m.group(2)]
    if not AGE_MIN <= n <= AGE_MAX:
        raise ConfigError("--older-than must be 1h..3650d")
    return n


def check_glob(g) -> str:
    """--name: one name's fnmatch pattern (fnmatchcase), at most 64 characters, no /."""
    if not isinstance(g, str) or not 1 <= len(g) <= GLOB_MAX or "/" in g \
            or any(unicodedata.category(c) in BAD_CATEGORIES for c in g):
        raise ConfigError(f"--name is a pattern for one name (like '*.log'): 1..{GLOB_MAX} "
                          "characters, no / and no control characters")
    return g


def _busy(project: Project, t: Target) -> ConfigError:
    return _refused("busy", f"busy: a release, backup or job of {project.name}/{t.name} is "
                    "running; try again")


def _plan_items(t: Target, paths: list[str], action: str, roots: list[str],
                host: bool) -> tuple[list[dict], list[str]]:
    """Each path as {"base", "rel"} (datafs._clean), and the cleanable dirs it touches. A box's
    paths must all lie in a cleanable dir: one outside refuses the whole request, before
    anything is removed. The operator's may lie anywhere in the volume."""
    items, used, out = [], [], []
    asked = []
    for p in paths:
        parts = tuple(F.check_rel(p))
        if action == "rm" and not parts:
            raise ConfigError("huta data rm needs a path below the top of the volume")
        if parts and parts[0] in F.SKIP_TOP:
            raise _refused("lost+found", f"{escape(p)}: lost+found is the filesystem's own; "
                           "huta data never touches it")
        asked.append((p, parts))
    # The same path twice, or one inside another, would be walked (and, dry, counted) twice.
    keep = [(p, q) for i, (p, q) in enumerate(asked)
            if not any(o[:len(o)] == q[:len(o)] and (len(o) < len(q) or j < i)
                       for j, (_x, o) in enumerate(asked) if j != i)]
    for p, parts in keep:
        r = root_of(parts, roots)
        if r is None:
            if not host:
                out.append(p)
                continue
            items.append({"base": [], "rel": list(parts)})
            continue
        n = len(_parts(r))
        items.append({"base": list(parts[:n]), "rel": list(parts[n:])})
        if r not in used:
            used.append(r)
    if out:
        more = f" (and {len(out) - 1} more)" if len(out) > 1 else ""
        have = (f"cleanable: {', '.join(roots)}" if roots else
                "the live release declares no [state] cleanable directories")
        if not items:
            # All outside: a delete the owner approves (D3, dataop.request).
            raise Outside(f"{escape(out[0])}{more} is not in a cleanable directory of the live "
                          f"release ({have})")
        raise _refused("mixed", f"{escape(out[0])}{more} is not in a cleanable directory of the "
                       f"live release ({have}) and the other paths are: a request can't mix "
                       "them (deletes outside cleanable need the owner's tap); send them apart. "
                       "Nothing was removed")
    return items, used


class Outside(ConfigError):
    """A box's rm/prune whose paths all lie outside the cleanable directories: not refused
    here, it becomes a plan (dataop.request)."""

    outcome = "not cleanable"


def clean(platform: Platform, st, project: Project, t: Target, action: str, paths: list[str],
          older_than: str | None = None, glob: str | None = None, dry_run: bool = False,
          who: str = "host", box: str | None = None, host: bool = False,
          transport: str | None = None) -> dict:
    """huta data rm|prune (docs/PLAN-data-files.md, D2): {"text", "cut"}. A box may remove
    only inside the LIVE release's cleanable dirs (checked again under the locks) and only
    with data.maint; the operator (host=True) anywhere in the volume. Locks: the target lock,
    then the data lock, both without waiting. A start event goes before anything is removed
    and an end event after, with counts and bytes, never paths. Box runs that free something
    send the owner a 🧹 notice, at most one per target per NOTICE_EVERY."""
    t0 = time.monotonic()
    try:
        return _clean(platform, st, project, t, action, paths, older_than, glob, dry_run, who,
                      box, host, transport)
    except ConfigError as e:
        if not getattr(e, "recorded", False):
            st.event(f"data-{action}", f"{who}: refused ({getattr(e, 'outcome', 'refused')}) "
                     f"after {time.monotonic() - t0:.1f} s", None, project.name, t.name)
        raise


def _clean(platform, st, project, t, action, paths, older_than, glob, dry_run, who, box,
           host, transport=None) -> dict:
    key = f"{project.name}/{t.name}"
    if action not in ("rm", "prune"):
        raise ConfigError(f"unknown data action {action!r}")
    if not t.data:
        raise ConfigError(f"{key} has no data volume (no data in the host registry)")
    if action == "rm":
        if not 1 <= len(paths) <= MAX_PATHS:
            raise ConfigError(f"huta data rm takes 1..{MAX_PATHS} paths")
        if older_than is not None or glob is not None:
            raise ConfigError("--older-than and --name are for huta data prune")
        age = None
    else:
        if len(paths) != 1:
            raise ConfigError("huta data prune takes one directory")
        if older_than is None:
            raise ConfigError("huta data prune needs --older-than (like 14d)")
        age = parse_age(older_than)
        if glob is not None:
            check_glob(glob)
    try:
        for p in paths:
            F.check_rel(p)
    except F.DataFsError as e:
        raise ConfigError(str(e)) from None
    rid, roots = live_cleanable(st, t)
    if not host and rid is None:
        raise _refused("nothing live", f"nothing is live for {key}: cleanable directories come "
                       "from the live release")
    try:
        _plan_items(t, paths, action, roots, host)   # refuse early, before any lock
    except Outside:
        # D3: every path is outside the cleanable dirs. The owner approves such a delete (a
        # plan with a manifest; data.rm decides, not data.maint).
        from . import dataop as DO
        return DO.request(platform, st, project, t, action, paths, age, glob, dry_run, who, box,
                          transport)
    if not host and not D.maint(t):
        raise _refused("maint off", f"maint is off for {key} (the registry's data.maint); "
                       "ask the operator")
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
        tfd = st.acquire(project.name, t.name, wait=0)
    except RuntimeError:
        raise _busy(project, t) from None
    try:
        try:
            dfd = st.acquire(project.name, LOCK.format(t=t.name), wait=0)
        except RuntimeError:
            raise _refused("busy", f"a data operation of {key} is running; try again") from None
        try:
            return _clean_locked(platform, st, project, t, action, paths, age, glob, dry_run,
                                 who, box, host, where, dev)
        finally:
            os.close(dfd)
    finally:
        os.close(tfd)


def _clean_locked(platform, st, project, t, action, paths, age, glob, dry_run, who, box, host,
                  where, dev) -> dict:
    from . import recipe as RC
    key = f"{project.name}/{t.name}"
    if RC._phase_file(platform, t).exists():
        raise _refused("phase", f"a release of {key} was interrupted; the operator runs huta "
                       f"reconcile {t.project} {t.name} first")
    if RC.import_marker(platform, t).exists():
        raise _refused("import", f"a data import of {key} was interrupted; the operator runs "
                       "huta data import again first")
    if platform.backup and D.backup_dir(platform, t).is_dir():
        try:
            with D.publish_lock(D.backup_dir(platform, t), wait=0):
                pass
        except D.DataError:
            raise _refused("publish", f"a backup copy of {key} is being rotated or pinned; try "
                           "again in a minute") from None
    # Again under the locks: a release that went live meanwhile decides (codex: TOCTOU).
    rid, roots = live_cleanable(st, t)
    if not host and rid is None:
        raise _refused("nothing live", f"nothing is live for {key}: cleanable directories come "
                       "from the live release")
    try:
        items, used = _plan_items(t, paths, action, roots, host)
    except Outside as e:
        raise _refused("not cleanable", f"{e}: the live release changed meanwhile; send the "
                       "request again") from None
    namer = Namer(platform, project, t)
    dirs = ", ".join([namer(r) for r in used]
                     + (["the volume"] if any(not it["base"] for it in items) else []))
    what = (f"{action} in {dirs}" + (f" ({len(paths)} paths)" if action == "rm" else
                                     f" older than {_age(age)}"
                                     + (", --name given" if glob else "")))
    seconds = F.CLEAN_SECONDS if host else F.BOX_CLEAN_SECONDS
    t0 = time.monotonic()
    if not dry_run:
        # The du figure for the warning is stale from here on, whatever happens next.
        _forget_cleanable(platform, t)
        st.event(f"data-{action}", f"{who}: start {what}", None, project.name, t.name)
    outcome, ans = "failed", None
    try:
        try:
            ans = F.clean(where, action, items, older_than=age, glob=glob, dry_run=dry_run,
                          uid=project.uid, dev=dev, seconds=seconds)
            outcome = "cut" if ans["cut"] else "done"
        except F.DataFsError as e:
            if str(e) == "timeout":
                outcome = "timeout"
                err = _refused("timeout", f"the data volume of {key} did not finish in "
                               f"{int(seconds) + F.SLACK} s (a backup may have it frozen); "
                               "part may be removed: run it again to go on")
            else:
                outcome = "refused"
                err = _refused("refused", str(e))
            err.recorded = not dry_run           # the end event below says it
            raise err from None
    finally:
        took = time.monotonic() - t0
        if ans is None:
            if not dry_run:
                told = ""
                if outcome == "timeout" and box is not None:
                    # Something may be gone and nobody knows how much: the owner hears of it.
                    notice(platform, st, project, t, box, [namer(r) for r in used], 0, 0, 0,
                           interrupted="timeout")
                    told = "; owner told"
                st.event(f"data-{action}", f"{who}: end ({outcome}) after {took:.1f} s"
                         + (", totals unknown" if outcome == "timeout" else "") + told,
                         None, project.name, t.name)
        else:
            errs = sum(ans["errors"].values())
            st.event(f"data-{action}", f"{who}: {'dry run ' if dry_run else 'end '}"
                     f"({outcome}) {what}: {ans['files']} files, {ans['dirs']} dirs, "
                     f"{ans['bytes']} bytes{' would go' if dry_run else ' unlinked'}"
                     + (f", {errs} errors" if errs else "") + f", {took:.1f} s",
                     None, project.name, t.name)
    if not dry_run and box is not None and ans["bytes"]:
        notice(platform, st, project, t, box, [namer(r) for r in used], ans["files"],
               ans["bytes"], ans["after"]["avail"] - ans["before"]["avail"])
    return {"text": _fit(_clean_text(t, action, paths, age, glob, dry_run, ans, namer, seconds)),
            "cut": bool(ans["cut"])}


def _n(n: int) -> str:
    return f"{n:,}".replace(",", " ")


ERROR_HINTS = {"permission": "the app's user can't remove them",
               "other filesystem": "a mount inside the volume; never crossed",
               "symlink": "a path passes through a symlink; never followed",
               "not a directory": "a file or a symlink where a directory was named",
               "changed": "replaced while it was removed",
               "not empty": "something was written into it meanwhile",
               "nested too deep": f"deeper than {F.MAX_NEST} levels",
               "moved": "a directory was renamed while it was emptied; left alone"}


def _clean_text(t, action, paths, age, glob, dry_run, ans, name, seconds) -> str:
    key = f"{t.project}/{t.name}"
    shown = ", ".join(name(p) for p in paths[:5]) + (f" and {len(paths) - 5} more"
                                                     if len(paths) > 5 else "")
    if action == "prune":
        shown += f", older than {_age(age)}" + (f", names {name(glob)!r}" if glob else "")
    lines = [f"{key} data {action}{' --dry-run' if dry_run else ''}: {shown}"]
    counts = f"{_n(ans['files'])} files and {_n(ans['dirs'])} directories, {human(ans['bytes'])}"
    if dry_run:
        lines += ["DRY RUN: nothing was removed", f"would remove: {counts} allocated"]
    else:
        lines.append(f"removed: {counts} unlinked")
        b, a = ans["before"]["avail"], ans["after"]["avail"]
        delta = a - b
        lines.append(f"free space: {human(b)} → {human(a)} "
                     f"({'+' if delta >= 0 else '−'}{human(abs(delta))})")
    if ans["cut"]:
        lines.append(f"stopped at the budget ({_n(F.CLEAN_ENTRIES)} removals or "
                     f"{int(seconds)} s); run it again to go on")
    notes = []
    if ans["missing"]:
        notes.append(f"{ans['missing']} of the paths were not there (nothing to do)")
    if ans["links"]:
        notes.append(f"{_n(ans['links'])} files have other hard links: their room comes back "
                     "only when the last link goes")
    if not dry_run:
        delta = ans["after"]["avail"] - ans["before"]["avail"]
        gap = ans["bytes"] - max(delta, 0)
        if ans["bytes"] > 2 * max(delta, 0) and gap > OPEN_NOTE_BYTES:
            notes.append("some deleted files are still open by a running process; their room "
                         "comes back when it restarts (the next release, or the operator's "
                         "huta restart)")
    if ans["errors"]:
        lines.append("errors: " + ", ".join(
            f"{n} {k}" + (f" ({ERROR_HINTS[k]})" if k in ERROR_HINTS else "")
            for k, n in sorted(ans["errors"].items())))
    if dry_run and (ans["files"] or ans["dirs"]):
        notes.append("run it again without --dry-run to remove them")
    lines += [f"note: {n}" for n in notes]
    return "\n".join(lines)


def _age(n: int) -> str:
    return f"{n // 86400}d" if n % 86400 == 0 else f"{n // 3600}h" if n % 3600 == 0 \
        else f"{n // 60}m"


# ------------------------------------------------------------------ the 🧹 notice

def _notice_text(key: str, pend: dict) -> str:
    """🧹 box dev unlinked 3.1 GiB in shop/prod cache/ (1 240 files, free space +3.0 GiB).
    Unlinked and the free-space change are both said: a file still open keeps its blocks."""
    boxes = pend["boxes"]
    who = f"box {boxes[0]}" if len(boxes) == 1 else f"boxes {', '.join(boxes)}"
    where = f"in {key} {', '.join(pend['dirs'])}"
    cut = int(pend.get("interrupted", 0))
    if not pend["runs"] - cut:
        return html.escape(f"🧹 {who} cleaned {where}: interrupted (timeout), totals unknown",
                           quote=False)
    runs = f", {pend['runs']} runs" if pend["runs"] > 1 else ""
    free = int(pend.get("free", 0))
    extra = (f"; {cut} interrupted (timeout), {'its' if cut == 1 else 'their'} totals unknown"
             if cut else "")
    return html.escape(f"🧹 {who} unlinked {human(pend['bytes'])} {where} "
                       f"({_n(pend['files'])} files, free space {'+' if free >= 0 else '−'}"
                       f"{human(abs(free))}{runs}{extra})", quote=False)


def notice(platform: Platform, st, project: Project, t: Target, box: str, dirs: list[str],
           files: int, nbytes: int, free: int = 0, interrupted: str | None = None,
           now: float | None = None) -> bool:
    """The owner's 🧹 notice for a box's rm/prune that freed something: at most one per target
    per NOTICE_EVERY. A run inside that window is added to the pending sums, and the next
    notice (a later run, or the monitor tick's flush) says them all. The state is written
    before the send: at most once, never twice. True when one was sent."""
    key = f"{project.name}/{t.name}"
    now = time.time() if now is None else now

    def fold(state):
        rec = state.get(key) if isinstance(state.get(key), dict) else {}
        pend = rec.get("pending") or {"bytes": 0, "files": 0, "runs": 0, "boxes": [], "dirs": []}
        pend["bytes"] += int(nbytes)
        pend["files"] += int(files)
        pend["runs"] += 1
        pend["free"] = int(pend.get("free", 0)) + int(free)
        if interrupted:
            pend["interrupted"] = int(pend.get("interrupted", 0)) + 1
        pend["boxes"] = pend["boxes"] + ([box] if box not in pend["boxes"] else [])
        pend["dirs"] = pend["dirs"] + [d for d in dirs if d not in pend["dirs"]]
        if now - float(rec.get("last", 0)) >= NOTICE_EVERY:
            state[key] = {"last": now}
            return pend
        state[key] = {"last": rec.get("last", 0), "pending": pend}
        return None
    try:
        pend = _locked_json(platform, "data-clean.json", fold)
    except (OSError, ValueError, TypeError):
        return False
    if pend is None:
        return False
    from . import notify as N
    return N.send(platform, st, _notice_text(key, pend))


def flush_notices(platform: Platform, st, now: float | None = None) -> int:
    """Pending 🧹 sums whose window is over (the monitor tick): sent now, so a last run within
    the window is still told. Returns the number sent."""
    now = time.time() if now is None else now
    due = []

    def take(state):
        for key, rec in list(state.items()):
            if isinstance(rec, dict) and rec.get("pending") \
                    and now - float(rec.get("last", 0)) >= NOTICE_EVERY:
                due.append((key, rec["pending"]))
                state[key] = {"last": now}
            elif isinstance(rec, dict) and not rec.get("pending") \
                    and now - float(rec.get("last", 0)) >= NOTICE_EVERY:
                del state[key]                  # nothing pending and the window is over
    path = _state_file(platform, "data-clean.json")
    if not path.exists():
        return 0
    try:
        _locked_json(platform, "data-clean.json", take)
    except (OSError, ValueError, TypeError):
        return 0
    from . import notify as N
    return sum(bool(N.send(platform, st, _notice_text(k, p))) for k, p in due)


# ------------------------------------------------------------------ the warning (monitor tick)

def _levels(t: Target) -> list[int]:
    return sorted({D.warn_at(t), *LEVELS})


def crossed(old: list[int], now: float, levels: list[int]) -> tuple[list[int], list[int]]:
    """(the levels that stay fired, the ones newly crossed). A fired level re-arms when use
    falls REARM points below it."""
    keep = [lv for lv in old if lv in levels and now >= lv - REARM]
    new = [lv for lv in levels if now >= lv and lv not in keep]
    return sorted(keep + new), new


def warn_text(platform: Platform, t: Target, s: dict, cleanable_bytes: int | None = None) -> str:
    """💾 myapp/prod data 91% used (1.8 of 2 GiB, inodes 12%); in cleanable dirs: 0.6 GiB; the
    host disk can grow it to 6 GiB. HTML-escaped (Telegram's parse_mode). cleanable_bytes:
    known_cleanable's figure, or None to leave that clause out."""
    b, i = F.use(s)
    grow = D.max_size(platform, t)
    # The same basis as the request (datagrow.request): the image or the committed size, not
    # the filesystem's capacity, so the figure is never one huta data grow would refuse.
    step = D.committed_size(platform, t) + D.GROW_MIN_STEP
    if grow is None:
        room = ""
    elif grow < step:
        room = "; the host disk has no room to grow it"
    elif not D.grow_on(t):
        room = (f"; the host disk has room to grow it to {gib(grow)} GiB (huta data grow is "
                "off for it: ask the operator)")
    elif (top := min(grow, D.grow_limit(t))) >= step:
        room = f"; the host disk can grow it to {gib(top)} GiB (huta data grow)"
    else:
        room = (f"; the host disk has room to grow it to {gib(grow)} GiB, above data.grow_max "
                f"({gib(D.grow_limit(t))} GiB): ask the operator")
    clean = (f"; in cleanable dirs: {gib(cleanable_bytes)} GiB (huta data rm|prune)"
             if cleanable_bytes else "")
    text = (f"💾 {t.project}/{t.name} data {b:.0f}% used ({gib(s['used'])} of {gib(s['size'])} GiB, "
            f"inodes {i:.0f}%){clean}{room}")
    return html.escape(text, quote=False)


DISK_SLACK = 1 << 30           # a host-disk condition re-arms once it cleared by this much


def _host_disk(platform: Platform, st, state: dict, path: Path, log) -> int:
    """The host-disk warning (docs/PLAN-data-grow.md, R1): the state dir's filesystem, and the
    backup dir's when it is another one. One message per filesystem per condition (free under
    the reserve; free under what the images may still allocate plus the reserve), re-armed when
    it clears with DISK_SLACK to spare. Recorded before the send (at most once). Never deletes
    or stops anything. Returns the number of messages sent."""
    from . import monitor as M
    from . import notify as N
    old = state.get("host-disk") if isinstance(state.get("host-disk"), dict) else {}
    now: dict = {}
    sent = 0
    for r in D.disks(platform):
        key = str(r.path)
        rec = old.get(key) if isinstance(old.get(key), dict) else {}
        fired = {c for c in ("low", "over") if rec.get(c) is True}
        # Still fired until it cleared with slack; fires when it holds and wasn't fired.
        if "low" in fired and r.free >= r.reserve + DISK_SLACK:
            fired.discard("low")
        if "over" in fired and r.free >= r.outstanding + r.reserve + DISK_SLACK:
            fired.discard("over")
        cond = "low" if r.low() else "over" if r.over() else None
        new = cond if cond and cond not in fired else None
        if cond:
            fired.add(cond)
        now[key] = {c: True for c in sorted(fired)}
        if new is None:
            continue
        state["host-disk"] = {**old, **now}
        M._write_json(path, state)
        st.event("host-disk", f"{r.path}: {new}: {r.free} bytes free, images may still "
                 f"allocate {r.outstanding}, reserve {r.reserve}")
        if N.send(platform, st, html.escape(D.disk_text(r) or "", quote=False)):
            sent += 1
        log(f"host disk {r.path}: {new}")
    state["host-disk"] = now
    return sent


def warn_tick(platform: Platform, registry: dict, st, log=lambda _m: None) -> int:
    """The data step of `huta monitor tick`, with or without [monitoring]: each mounted data
    volume's blocks and inodes against warn, 95 and 99 %. The state is written before the
    notice is sent, so a crash can't repeat one (at most once, never twice). Returns the number
    of notices. Never raises for a target."""
    path = platform.state_dir / "monitor" / "data.json"
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path.parent / "data.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0                         # the previous tick's step still runs
        return _warn_tick(platform, registry, st, path, log)
    finally:
        os.close(fd)


def _warn_tick(platform, registry, st, path: Path, log) -> int:
    from . import monitor as M
    from . import notify as N
    try:
        state = json.loads(path.read_text())
        if not isinstance(state, dict):
            state = {}
    except (OSError, ValueError):
        state = {}
    end = time.monotonic() + WARN_BUDGET
    sent = 0
    try:
        sent += flush_notices(platform, st)      # 🧹 sums whose 10 minutes are over (D2)
    except Exception as e:  # noqa: BLE001
        log(f"data notices: {type(e).__name__}")
    todo = [(p, t) for p in sorted(registry.values(), key=lambda p: p.name)
            for t in sorted(p.targets.values(), key=lambda t: t.name)
            if t.data and t.kind != "gateway"]
    names = {f"{p.name}/{t.name}" for p, t in todo}
    # Volumes in turn, from where the last tick stopped (as monitor.tick does), so slow ones
    # early in the list can't starve the rest of the shared budget.
    cursor = state.get("cursor") if type(state.get("cursor")) is int else 0
    if todo:
        k = cursor % len(todo)
        todo = todo[k:] + todo[:k]
    try:
        sent += _host_disk(platform, st, state, path, log)
    except Exception as e:  # noqa: BLE001
        log(f"host disk warning: {type(e).__name__}")
    names.add("host-disk")
    done = 0
    for project, t in todo:
        key = f"{project.name}/{t.name}"
        if time.monotonic() > end:
            log(f"data warning: out of time, {len(todo) - done} volume(s) wait for the next tick")
            break
        done += 1
        try:
            _img, where = data_paths(platform, t)
            if not D.mounted(where):
                continue
            s = F.statvfs(where)
            if s is None:
                log(f"{key}: data volume did not answer statvfs in {F.STATVFS_SECONDS} s")
                continue
            b, i = F.use(s)
            old = state.get(key) if isinstance(state.get(key), dict) else {}
            levels = _levels(t)
            kb, nb = crossed([x for x in old.get("blocks", []) if isinstance(x, int)], b, levels)
            ki, ni = crossed([x for x in old.get("inodes", []) if isinstance(x, int)], i, levels)
            state[key] = {"blocks": kb, "inodes": ki}
            if not (nb or ni):
                continue
            # Recorded first: whatever happens to the send, this level never fires twice.
            M._write_json(path, state)
            what = ", ".join(([f"blocks {b:.0f} % (level {max(nb)})"] if nb else [])
                             + ([f"inodes {i:.0f} % (level {max(ni)})"] if ni else []))
            st.event("data-warn", f"data volume {what}", None, project.name, t.name)
            if N.send(platform, st, warn_text(platform, t, s, known_cleanable(platform, st, t)),
                      timeout=min(15, max(
                    1.0, end - time.monotonic()))):
                sent += 1
        except Exception as e:  # noqa: BLE001 — one target never stops the others
            log(f"{key}: data warning failed: {type(e).__name__}")
    state["cursor"] = cursor + max(done, 1)
    names.add("cursor")
    for k in [k for k in state if k not in names]:
        del state[k]                         # a target that is gone, or lost its data
    M._write_json(path, state)
    return sent
