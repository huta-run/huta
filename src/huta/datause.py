"""How full a data volume is, and what fills it (docs/PLAN-data-files.md, D1): the warning step
of `huta monitor tick`, the `huta status` data line, and `huta data du|ls` for a box and the
operator. The reads themselves run in datafs's children (deadline, confinement).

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
LOCK = "_data-{t}"             # Store.acquire(project, LOCK): one du/ls (later: rm, maint) at a time
LEVELS = (95, 99)              # besides the registry's warn
REARM = 5                      # a level fires again once use fell this many points below it
WARN_BUDGET = 40               # seconds the warning step may take in one tick
BAD_CATEGORIES = ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp")   # control, format/bidi, line breaks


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
    try:
        fd = st.acquire(project.name, LOCK.format(t=t.name), wait=0)
    except RuntimeError:
        raise _refused("busy", f"a data operation of {t.project}/{t.name} is running; "
                       "try again") from None
    t0 = time.monotonic()
    try:
        try:
            ans = F.walk(where, action, rel, depth=d, files=level == "files", uid=project.uid,
                         dev=dev)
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
    text = (_du_text if action == "du" else _ls_text)(t, rel, d, level, ans, s, namer)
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


def _du_text(t, rel, depth, level, ans, s, name) -> str:
    total = ans["total"]
    where = f"{name(rel.rstrip('/'))}/" if rel else "the volume"
    lines = [_head(t, s, level),
             f"{where}: {human(total[0])} allocated, {human(total[1])} apparent, "
             f"{total[2]} files · depth {depth}", *_cut_note(ans), "",
             f"{'allocated':>10}  {'apparent':>10}  {'files':>8}  directory"]
    prefix = rel.rstrip("/") + "/" if rel else ""
    for path, alloc, size, files in ans["dirs"]:
        lines.append(f"{human(alloc):>10}  {human(size):>10}  {files:>8}  {name(prefix + path)}/")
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


def _ls_text(t, rel, depth, level, ans, s, name) -> str:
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


# ------------------------------------------------------------------ the warning (monitor tick)

def _levels(t: Target) -> list[int]:
    return sorted({D.warn_at(t), *LEVELS})


def crossed(old: list[int], now: float, levels: list[int]) -> tuple[list[int], list[int]]:
    """(the levels that stay fired, the ones newly crossed). A fired level re-arms when use
    falls REARM points below it."""
    keep = [lv for lv in old if lv in levels and now >= lv - REARM]
    new = [lv for lv in levels if now >= lv and lv not in keep]
    return sorted(keep + new), new


def warn_text(platform: Platform, t: Target, s: dict) -> str:
    """💾 myapp/prod data 91% used (1.8 of 2 GiB, inodes 12%); the host disk can grow it to
    6 GiB. HTML-escaped (Telegram's parse_mode)."""
    b, i = F.use(s)
    grow = D.max_size(platform, t)
    if grow is None:
        room = ""
    elif grow > s["size"] + (64 << 20):
        room = f"; the host disk can grow it to {gib(grow)} GiB (data.size, huta data ensure)"
    else:
        room = "; the host disk has no room to grow it"
    text = (f"💾 {t.project}/{t.name} data {b:.0f}% used ({gib(s['used'])} of {gib(s['size'])} GiB, "
            f"inodes {i:.0f}%){room}")
    return html.escape(text, quote=False)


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
            if N.send(platform, st, warn_text(platform, t, s), timeout=min(15, max(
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
