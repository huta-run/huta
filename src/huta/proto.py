"""The request format dev sends to the host, the same for both transports (pull and push).

A request is one small JSON object. Everything in it is untrusted: the host validates it here,
then checks every claim itself (sha on main, manifest from git, image id and labels). Who sent
it is never taken from the request: pull knows its container, push learns the box from the
kernel (the socket peer's uid).

  {"v": 1, "id": "<16 hex>", "op": "submit", "project": "hello", "target": "prod",
   "sha": "<40 hex>", "image": "huta-build/hello:<sha12>"[, "digest": "sha256:<64 hex>"]
   [, "images": {"<name>": {"image": "huta-build/hello/<name>:<sha12>"[, "digest": "…"]}, …}]}
     (images: only from projects with more than one image; DESIGN-v2 §3. A request without it
      is exactly a v1 request.)
  {"v": 1, "id": "...", "op": "status", "project": "hello", "target": "prod"}
  {"v": 1, "id": "...", "op": "log", "release": "<8 hex>"}
  {"v": 1, "id": "...", "op": "jobs", "project": "hello", "target": "prod"}   (read-only)
  {"v": 1, "id": "...", "op": "logs", "project": "hello", "target": "prod"[, "since": "1h",
   "until": "...", "grep": "...", "tail": 500, "slot": "live", "release": "<8 hex>",
   "job": "<name>"]}                                                (read-only, redacted)
  {"v": 1, "id": "...", "op": "egress-log", "project": "hello", "target": "prod"[, "since", "until"]}
  {"v": 1, "id": "...", "op": "traffic", "project": "hello", "target": "prod"[, "since", "until"]}
  {"v": 1, "id": "...", "op": "crashes", "project": "hello", "target": "prod"[, "since"]}
  {"v": 1, "id": "...", "op": "diag", "project": "hello", "target": "prod", "diag": "<name>"}
  {"v": 1, "id": "...", "op": "credentials"}                       (push only)
  {"v": 1, "id": "...", "op": "client"}                            (the client bundle, for self-update)
  {"v": 1, "id": "...", "op": "secret", "project": "hello", "name": "API_TOKEN", "value": "..."}
                       (stages a new value; it goes live only with a release the owner approves)
  {"v": 1, "id": "...", "op": "env", "project": "hello", "target": "prod", "action": "set",
   "values": {"PAGE_PASSWORD": "..."}}       (action set: stage values for the target's own env;
                                              rm: "names": [...]; discard: optional "names";
                                              list, apply: nothing else; check: "batch":
                                              {NAME: value length, or null for a removal})
                       (docs/PLAN-box-env.md: staged, live only with a release the owner approves)
  {"v": 1, "id": "...", "op": "snapshot", "project": "hello", "target": "prod",
   "snapshot": "<name>"[, "reason": "<one line, 1..200 characters>"]}
                       (a data snapshot the live release declares; pull only until S4)
  {"v": 1, "id": "...", "op": "snapshot-list", "project": "hello", "target": "prod"}
  {"v": 1, "id": "...", "op": "snapshot-status", "project": "hello", "target": "prod",
   "snapshot_id": "<8 hex>"}
  {"v": 1, "id": "...", "op": "snapshot-rm", ...same as snapshot-status}
                       (docs/PLAN-snapshot.md; a box sees only its own snapshots, huta's facts)
  {"v": 1, "id": "...", "op": "data", "project": "hello", "target": "prod", "action": "du"
   [, "dir": "uploads/", "depth": 2]}     (action du: directory sizes and file counts; ls:
                                           one directory's entries, only with the registry's
                                           data.browse = "files"; dir relative to the data
                                           path, omitted = the top; depth: du only, 1..4)
                       (docs/PLAN-data-files.md, D1: read-only, walked as the project's user
                        and confined to the volume)
  {"v": 1, "id": "...", "op": "data", "project": "hello", "target": "prod", "action": "rm",
   "paths": ["cache/thumbs/", "tmp/x.part"] [, "dry_run": true]}
  {"v": 1, "id": "...", "op": "data", "project": "hello", "target": "prod", "action": "prune",
   "dir": "logs/", "older_than": "14d" [, "glob": "*.log", "dry_run": true]}
                       (D2: inside the live release's [state] cleanable directories, with the
                        registry's data.maint: removed at once. D3: when every path is outside
                        them, with the registry's data.rm: a plan the owner approves, answered
                        with its id ("plan"); a request mixing both is refused)
  {"v": 1, "id": "...", "op": "data", "project": "hello", "target": "prod", "action": "runs"}
                       (D3: the target's delete plans and their outcomes, newest first, and the
                        recent rm/prune events; D4: and its maint runs; and its grow plans)
  {"v": 1, "id": "...", "op": "data", "project": "hello", "target": "prod", "action": "grow",
   "size": "12g"}
                       (docs/PLAN-data-grow.md: a plan the owner approves to grow the volume to
                        that size, answered with its id ("plan"); grown online on approval)
  {"v": 1, "id": "...", "op": "maint", "project": "hello", "target": "prod"
   [, "maint": "<name>" | , "run": "<8 hex>"]}
                       (D4: without either, the live release's [[maint]] and recent runs; with
                        "maint", run that one: answered at once with its id ("run"), the work in
                        its own unit; with "run", that run's outcome (its output only with the
                        registry's data.output = true))

Every answer carries "huta": the host's installed revision, so a client can tell it is outdated.
"""

from __future__ import annotations

import json
import re

MAX_REQUEST = 16 * 1024
OPS = {"submit", "status", "log", "jobs", "logs", "egress-log", "traffic", "crashes", "diag",
       "credentials", "client", "secret", "snapshot", "snapshot-list", "snapshot-status",
       "snapshot-rm", "env", "data", "maint"}
MAX_SECRET = 8 * 1024    # characters; the client also checks the encoded request fits MAX_REQUEST
NAME = re.compile(r"[a-z][a-z0-9-]{0,30}")
FIELDS = {
    "submit": {"project", "target", "sha", "image"},
    "status": {"project", "target"},
    "log": {"release"},
    "jobs": {"project", "target"},   # the live release's jobs and recent run outcomes
    "logs": {"project", "target"},   # the target's container logs, redacted (logs.py)
    "egress-log": {"project", "target"},   # the egress daemon's refusals (observe.py)
    "traffic": {"project", "target"},      # edge summary: status classes per minute, 5xx
    "crashes": {"project", "target"},      # Bugsink issues of the target
    "diag": {"project", "target", "diag"},   # run a diagnostic app.toml declares (diag.py)
    "credentials": set(),          # push only: the box's own registry login
    "client": set(),               # the client this host would install (huta self-update)
    "secret": {"project", "name", "value"},   # stage a value for a secret the registry names
    "snapshot": {"project", "target", "snapshot"},   # ask for a data snapshot (snapdeliver.py)
    "snapshot-list": {"project", "target"},          # this box's snapshots of the target
    "snapshot-status": {"project", "target", "snapshot_id"},
    "snapshot-rm": {"project", "target", "snapshot_id"},
    "env": {"project", "target", "action"},          # a target's box env (docs/PLAN-box-env.md)
    "data": {"project", "target", "action"},         # du|ls of the data volume (datause.py)
    "maint": {"project", "target"},                  # [[maint]] of the live release (maint.py)
}
DATA_ACTIONS = {"du", "ls", "rm", "prune", "runs", "grow"}
DATA_ONLY = {"du": {"dir", "depth"}, "ls": {"dir"}, "rm": {"paths", "dry_run"},
             "prune": {"dir", "older_than", "glob", "dry_run"}, "runs": set(), "grow": {"size"}}
MAX_DATA_PATHS = 100
ENV_ACTIONS = {"set": {"values"}, "rm": {"names"}, "discard": set(), "list": set(),
               "apply": set(), "check": {"batch"}}
ENV_OPTIONAL = {"discard": {"names"}, "set": {"part"}}
ENV_MAX_NAMES = 64       # = runtime.BOX_MAX_NAMES
ENV_NAME = re.compile(r"[A-Z][A-Z0-9_]{0,63}")
OPTIONAL = {"submit": {"digest", "images"},  # push: the digest the box pushed; several images
            "logs": {"since", "until", "grep", "tail", "slot", "release", "job", "component"},
            "egress-log": {"since", "until"}, "traffic": {"since", "until"},
            "crashes": {"since"}, "snapshot": {"reason"}, "env": {"values", "names", "batch", "part"},
            "data": {"dir", "depth", "paths", "older_than", "glob", "dry_run", "size"},
            "maint": {"maint", "run"}}
WHEN = r"\d{1,6}[smhd]|\d{4}-\d\d-\d\d(?:[T ]\d\d:\d\d(?::\d\d)?)?Z?"   # = logs.WHEN_PATTERN
PUSH_ONLY = {"credentials"}
ID = re.compile(r"[0-9a-f]{16}")


class RequestError(Exception):
    pass


def _no_dupes(pairs):
    d = {}
    for k, v in pairs:
        if k in d:
            raise RequestError(f"duplicate key {k!r}")
        d[k] = v
    return d


def _str(d: dict, k: str, pattern: str) -> None:
    if k in d and not (isinstance(d[k], str) and re.fullmatch(pattern, d[k])):
        raise RequestError(f"bad {k}")


def parse(raw: bytes) -> dict:
    if len(raw) > MAX_REQUEST:
        raise RequestError("request too large")
    try:
        d = json.loads(raw, object_pairs_hook=_no_dupes)
    except RequestError:
        raise
    except (ValueError, RecursionError):
        raise RequestError("request is not JSON")
    if not isinstance(d, dict) or type(d.get("v")) is not int or d["v"] != 1:
        raise RequestError("request must be an object with v = 1")
    if not (isinstance(d.get("id"), str) and ID.fullmatch(d["id"])):
        raise RequestError("id must be 16 hex characters")
    op = d.get("op")
    if not isinstance(op, str) or op not in OPS:
        raise RequestError(f"op must be one of {sorted(OPS)}")
    want = FIELDS[op] | {"v", "id", "op"}
    extra = set(d) - want - OPTIONAL.get(op, set())
    missing = want - set(d)
    if extra or missing:
        raise RequestError(f"fields for {op}: missing {sorted(missing)}, unexpected {sorted(extra)}")
    _str(d, "project", NAME.pattern)
    _str(d, "target", NAME.pattern)
    _str(d, "sha", r"[0-9a-f]{40}")
    if "image" in d:
        _str(d, "image", rf"huta-build/{re.escape(d['project'])}:[0-9a-f]{{12}}")
    if "images" in d:
        imgs = d["images"]
        if not isinstance(imgs, dict) or not 1 <= len(imgs) <= 8:
            raise RequestError("images must map 1..8 image names to their refs")
        for name, v in imgs.items():
            if not (isinstance(name, str) and NAME.fullmatch(name)) or not isinstance(v, dict) \
                    or set(v) - {"image", "digest"} or "image" not in v:
                raise RequestError("bad images entry")
            _str(v, "image", rf"huta-build/{re.escape(d['project'])}(/{re.escape(name)})?:[0-9a-f]{{12}}")
            _str(v, "digest", r"sha256:[0-9a-f]{64}")
    _str(d, "release", r"[0-9a-f]{8}")
    _str(d, "digest", r"sha256:[0-9a-f]{64}")
    _str(d, "name", r"[A-Z][A-Z0-9_]{0,63}")
    _str(d, "since", WHEN)
    _str(d, "until", WHEN)
    _str(d, "slot", r"a|b|live|previous")
    _str(d, "job", NAME.pattern)
    _str(d, "component", NAME.pattern)
    _str(d, "diag", NAME.pattern)
    _str(d, "maint", NAME.pattern)       # = cfg's [[maint]] name rule (NAME_RE)
    _str(d, "run", r"[0-9a-f]{8}")
    if "maint" in d and "run" in d:
        raise RequestError("maint takes a name to run or a run id, not both")
    _str(d, "snapshot", NAME.pattern)   # = cfg's [[snapshot]] name rule (NAME_RE, ≤ 31)
    _str(d, "snapshot_id", r"[0-9a-f]{8}")
    # The box's note to the owner: the full check (format/bidi characters, redaction) is
    # snapdeliver.check_reason on the host; this only turns away obviously bad shapes.
    _str(d, "reason", r"[^\x00-\x1f\x7f]{1,200}")
    # A plain substring, matched after redaction: no pattern language to hang or probe with.
    _str(d, "grep", r"[^\x00-\x1f\x7f]{1,200}")
    if op == "env":
        _env(d)
    if op == "data":
        _data(d)
    if "tail" in d and not (type(d["tail"]) is int and 1 <= d["tail"] <= 5000):
        raise RequestError("tail must be 1..5000")
    if "value" in d:
        # Never quote the value in an error: errors are logged and answered.
        # One line, no control characters: job output is redacted line by line, so a
        # multi-line value could pass through in pieces (grok secrets #5). A multi-line secret
        # (a PEM key) is set by the operator on the host.
        v = d["value"]
        if (not isinstance(v, str) or not v.strip() or len(v) > MAX_SECRET
                or re.search(r"[\x00-\x1f\x7f]", v)):
            raise RequestError(f"value must be one line of at most {MAX_SECRET} characters, "
                               "without control characters (a multi-line secret is set by the "
                               "operator on the host)")
    return d


def _data(d: dict) -> None:
    """op data: the action, and the directory by datafs's rule (the host checks it again
    before it resolves anything, from the mount's fd)."""
    from .datafs import DataFsError, check_rel
    if not isinstance(d["action"], str) or d["action"] not in DATA_ACTIONS:
        raise RequestError(f"data action must be one of {sorted(DATA_ACTIONS)}")
    a = d["action"]
    extra = sorted(set(d) & (OPTIONAL["data"] - DATA_ONLY[a]))
    if extra:
        raise RequestError(f"data {a} takes no {', '.join(extra)}")
    if "dir" in d:
        try:
            check_rel(d["dir"])
        except DataFsError as e:
            raise RequestError(f"bad dir: {e}") from None
    if "depth" in d and (type(d["depth"]) is not int or not 1 <= d["depth"] <= 4):
        raise RequestError("depth is for du only, 1..4")
    if a == "rm":
        paths = d.get("paths")
        if not isinstance(paths, list) or not 1 <= len(paths) <= MAX_DATA_PATHS:
            raise RequestError(f"data rm needs paths: a list of 1..{MAX_DATA_PATHS}")
        for p in paths:
            try:
                if not check_rel(p):
                    raise DataFsError("the top of the volume can't be removed")
            except DataFsError as e:
                raise RequestError(f"bad path: {e}") from None
    if a == "prune":
        if "dir" not in d or "older_than" not in d:
            raise RequestError("data prune needs dir and older_than")
        _str(d, "older_than", r"\d{1,7}[mhd]")
        _str(d, "glob", r"[^/\x00-\x1f\x7f]{1,64}")
    if a == "grow":
        if "size" not in d:
            raise RequestError("data grow needs size")
        _str(d, "size", r"\d{1,5}[mgMG]")
    if "dry_run" in d and type(d["dry_run"]) is not bool:
        raise RequestError("dry_run is true or false")


ENV_VALUE = re.compile(r"[^\x00-\x1f\x7f]{1,%d}" % MAX_SECRET)


def _env(d: dict) -> None:
    """op env: which fields each action takes, and their shapes. Values are never quoted in
    an error (errors are logged and answered)."""
    action = d["action"]
    if not isinstance(action, str) or action not in ENV_ACTIONS:
        raise RequestError(f"env action must be one of {sorted(ENV_ACTIONS)}")
    have = set(d) & {"values", "names", "batch", "part"}
    if "part" in d and d["part"] is not True:
        raise RequestError("part must be true")
    want, may = ENV_ACTIONS[action], ENV_OPTIONAL.get(action, set())
    if want - have or have - want - may:
        raise RequestError(f"env {action} takes {sorted(want | may) or 'no fields'}")

    def names_ok(keys) -> bool:
        return all(isinstance(k, str) and ENV_NAME.fullmatch(k) for k in keys)
    if "values" in d:
        v = d["values"]
        if not isinstance(v, dict) or not 1 <= len(v) <= ENV_MAX_NAMES or not names_ok(v):
            raise RequestError(f"values must map 1..{ENV_MAX_NAMES} variable names to values")
        if not all(isinstance(x, str) and ENV_VALUE.fullmatch(x) for x in v.values()):
            raise RequestError(f"each value must be one line of 1..{MAX_SECRET} characters, "
                               "without control characters")
    if "names" in d:
        n = d["names"]
        if not isinstance(n, list) or not 1 <= len(n) <= ENV_MAX_NAMES or not names_ok(n) \
                or len(set(n)) != len(n):
            raise RequestError(f"names must be 1..{ENV_MAX_NAMES} distinct variable names")
    if "batch" in d:
        b = d["batch"]
        if not isinstance(b, dict) or not 1 <= len(b) <= 2 * ENV_MAX_NAMES or not names_ok(b) \
                or not all(x is None or (type(x) is int and 1 <= x <= 4 * MAX_SECRET)
                           for x in b.values()):
            raise RequestError("batch must map variable names to value lengths in bytes (null: removal)")
