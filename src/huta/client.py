"""huta on a dev box: build and ask. It never acts on the host; the host checks every claim.

  huta pack   [--app deploy/app.toml]          build the image(s) for HEAD of a clean checkout
  huta submit <target> [--app …] [--no-wait | --follow]   ask the host to plan this commit
                                               (--follow: report approval, deploy, outcome)
  huta status <project> <target>
  huta log    <release>
  huta jobs   <project> <target>
  huta logs   <project> <target> [--since 1h] [--until …] [--grep text] [--tail N]
              [--slot a|b|live|previous] [--release id] [--job name]   redacted by the host
  huta egress-log|traffic <project> <target> [--since 1h] [--until …]
  huta crashes <project> <target> [--since 1d]
  huta diag   <project> <target> <name>
  huta data du <project> <target> [DIR] [--depth N]   what fills the data volume (sizes,
  huta data ls <project> <target> [DIR]        file counts); ls: one directory's files, where
                                               the operator allows names
  huta data rm <project> <target> PATH… [--dry-run]   free room: in the live release's
  huta data prune <project> <target> DIR --older-than 14d [--name GLOB] [--dry-run]
                                               cleanable directories at once, without a
                                               tap; elsewhere a plan the owner approves
                                               (the files are copied aside first)
  huta data runs <project> <target>            those plans, the maint runs and grow plans
  huta data grow <project> <target> <size>     ask the owner to grow the volume (e.g. 12g;
                                               one tap, grown online, never shrunk)
  huta maint <project> <target>                the live release's [[maint]] and recent runs
  huta maint <project> <target> <name> [--wait]   run one on the live data: no tap (the owner
                                               approved it with the release); the site stops
                                               meanwhile and a copy is pinned first
  huta maint <project> <target> --result <id>  a run's outcome (its output only where the
                                               operator allows it: data.output)
  huta secret set <project> <NAME>              send a secret's value from stdin (or
  huta secret import <project> NAME… --from .env   from an env file); the host stages it and
                                               it goes live with the next approved release
  huta snapshot request <project> <target> <name> [--reason TEXT] [--wait]
  huta snapshot list   <project> <target>      a sanitized copy of the target's data, sent
  huta snapshot status|rm <project> <target> <id>   after the owner approves it (pull only
  huta snapshot get    <project> <target> <id> [--out FILE]   for now); get copies it out of
                                               the outbox, checking its size and sha256

  huta login                                    push only: docker login to the host's registry
  huta self-update                              replace this client with the host's version

The client keeps itself at the host's version: every answer names the host's revision, and when
it differs the client fetches the host's client and swaps it in after the command. Set
auto_update = false in client.toml to get only a notice.

Transport (~/.config/huta/client.toml), one of:
  transport = "pull"                     # the host fetches the image (same-host dev box)
  [pull]
  inbox = "/huta/inbox"
  outbox = "/huta/outbox"

  transport = "push"                     # this box sends the image and the request
  [push]
  registry = "host.tailnet.example:4882" # the host's registry (TLS); 4882 = HUTA on a keypad
  ssh = "huta@100.64.0.1"                # the host's forced-command user
  port = 22
  key = "~/.ssh/id_huta_push"
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import stat
import subprocess
import sys
import tempfile
import time
import tomllib
from pathlib import Path

CONFIG = Path.home() / ".config" / "huta" / "client.toml"
LIB = Path(__file__).resolve().parent.parent      # ~/.local/lib/huta-client when installed
SEEN = {"server": None}                           # the host's revision, from its last answer


class ClientError(Exception):
    pass


def _git(*args: str, cwd=None) -> str:
    r = subprocess.run(["git", *args], capture_output=True, text=True, cwd=cwd)
    if r.returncode != 0:
        raise ClientError(f"git {' '.join(args)}: {r.stderr.strip()}")
    return r.stdout.strip()


def _repo():
    root = Path(_git("rev-parse", "--show-toplevel"))
    sha = _git("rev-parse", "HEAD", cwd=root)
    return root, sha


def _app(root: Path, rel: str) -> dict:
    p = root / rel
    if not p.is_file():
        raise ClientError(f"no {rel} in this checkout (use --app)")
    return tomllib.loads(p.read_text())


def _config() -> dict:
    if not CONFIG.exists():
        raise ClientError(f"no {CONFIG}; see `huta --help`")
    return tomllib.loads(CONFIG.read_text())


def build_ref(project: str, sha: str) -> str:
    return f"huta-build/{project}:{sha[:12]}"


def image_refs(project: str, sha: str, app: dict) -> dict[str, str]:
    """name -> local ref of every image the project builds. One image keeps the v1 name; with
    several, the public component's image keeps it and the others get huta-build/<p>/<name>."""
    imgs = app.get("images", {})
    if len(imgs) <= 1:
        return {n: build_ref(project, sha) for n in imgs}
    from .spec import public
    main = public(app)["image"]
    return {n: build_ref(project, sha) if n == main else f"huta-build/{project}/{n}:{sha[:12]}"
            for n in imgs}


def cmd_pack(a) -> int:
    root, sha = _repo()
    if _git("status", "--porcelain", "--untracked-files=no", cwd=root):
        raise ClientError("the checkout has uncommitted changes; commit first (releases are commits)")
    app = _app(root, a.app)
    project = app.get("project")
    imgs = app.get("images", {})
    if not imgs:
        raise ClientError("app.toml has no [images.<name>]")
    refs = image_refs(project, sha, app)
    # Build from `git archive` of the commit, never from the working tree: untracked or
    # git-ignored files (a .env, a key) can't end up in an image labelled as this commit
    # (transport review #13).
    with tempfile.TemporaryDirectory(prefix="huta-pack-") as tmp:
        arch = subprocess.run(["git", "archive", "--format=tar", sha], cwd=root,
                              capture_output=True)
        if arch.returncode != 0:
            raise ClientError(f"git archive failed: {arch.stderr.decode(errors='replace')[-500:]}")
        x = subprocess.run(["tar", "-x", "-C", tmp], input=arch.stdout, capture_output=True)
        if x.returncode != 0:
            raise ClientError("could not unpack the commit")
        export = Path(tmp)
        for name, img in imgs.items():
            ref = refs[name]
            print(f"building {ref} from {sha[:12]} (a clean export of the commit)", flush=True)
            dockerfile = (export / img["dockerfile"]).resolve()
            context = (export / img.get("context", ".")).resolve()
            for p in (dockerfile, context):
                if export.resolve() not in p.parents and p != export.resolve():
                    raise ClientError(f"{p} is outside the checkout")
            # Each image of a project with several says which it is, so the host can't be
            # handed one in place of another (DESIGN-v2 §3).
            named = ["--label", f"run.huta.image={name}"] if len(imgs) > 1 else []
            # Always linux/amd64 (the host's platform), also on arm64 Macs (emulated); no
            # provenance attestation, so the pushed digest is a plain image manifest.
            r = _run_with_heartbeat(["docker", "build", "-q", "-f", str(dockerfile),
                                "--platform", "linux/amd64", "--provenance=false",
                                "--build-arg", f"RELEASE_SHA={sha}",
                                "--label", f"org.opencontainers.image.revision={sha}",
                                "--label", f"run.huta.project={project}", *named,
                                "-t", ref, str(context)], None, 3600, "still building")
            if r.returncode != 0:
                raise ClientError(f"docker build failed:\n{r.stderr.strip()[-2000:]}")
            print(f"built {ref} ({r.stdout.strip()[:19]})")
    print(f"next: push {sha[:12]} to main if it isn't there, then `huta submit <target>`")
    return 0


def _progress(msg: str) -> None:
    print(f"… {msg}", flush=True)


def _ssh(cfg: dict, req: dict) -> dict:
    p = cfg["push"]
    cmd = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
           "-i", os.path.expanduser(p["key"]), "-p", str(p.get("port", 22))]
    if p.get("known_hosts"):
        # The host's key is pinned at install time: never trust-on-first-use.
        cmd += ["-o", f"UserKnownHostsFile={os.path.expanduser(p['known_hosts'])}",
                "-o", "StrictHostKeyChecking=yes"]
    cmd.append(p["ssh"])
    if req["op"] == "submit":
        _progress("the host is checking the commit and pulling the image (can take a minute)")
    try:
        r = _run_with_heartbeat(cmd, json.dumps(req), 1200, "still working")
    except subprocess.TimeoutExpired:
        raise ClientError("no answer over ssh within 20 minutes")
    out = r.stdout.strip()
    if not out:
        raise ClientError(f"no answer over ssh: {r.stderr.strip()[-500:]}")
    return _check(json.loads(out), req)


def _run_with_heartbeat(cmd, input_: str | None, timeout: float, what: str):
    """subprocess.run with a progress line every 30 s."""
    import threading
    done = threading.Event()
    t0 = time.monotonic()

    def beat():
        while not done.wait(30):
            _progress(f"{what} ({int(time.monotonic() - t0)} s)")

    threading.Thread(target=beat, daemon=True).start()
    try:
        return subprocess.run(cmd, input=input_, capture_output=True, text=True, timeout=timeout)
    finally:
        done.set()


def _check(ans, req: dict) -> dict:
    """An answer must be for this request (transport review #11)."""
    if not isinstance(ans, dict) or ans.get("v") != 1:
        raise ClientError("the host's answer is not a huta answer")
    if ans.get("id") not in (req["id"], None):
        raise ClientError(f"the host answered request {ans.get('id')}, not {req['id']}")
    if ans.get("id") is None and ans.get("ok"):
        raise ClientError("the host's answer has no request id")
    if isinstance(ans.get("huta"), str):
        SEEN["server"] = ans["huta"]
    return ans


def local_rev() -> str:
    try:
        return (LIB / "REVISION").read_text().strip()
    except OSError:
        return "unknown"


def _updatable() -> bool:
    """Only a per-user install updates itself (never the host's own copy in /opt/huta)."""
    return Path.home().resolve() in LIB.parents and (LIB / "huta" / "client.py").is_file()


BUNDLE_MEMBER = re.compile(r"huta-client/(src/huta/[a-z_]+\.py|install-client\.sh|REVISION)")


def self_update() -> str:
    """Fetch the client the host would install (op "client") and swap it in. Returns the new
    revision. The host is already trusted (pinned ssh key, or a root-owned outbox)."""
    import base64
    import hashlib
    import io
    import shutil
    import tarfile
    if not _updatable():
        raise ClientError(f"this client ({LIB}) isn't a per-user install; update it where it was installed")
    ans = _send(_req("client"), True)
    if not ans.get("ok"):
        raise ClientError(ans.get("error", "refused"))
    blob = base64.b64decode(ans["bundle"], validate=True)
    if hashlib.sha256(blob).hexdigest() != ans["sha256"]:
        raise ClientError("the client bundle is damaged (sha256 mismatch)")
    new = LIB.with_name(f".huta-client.new-{os.getpid()}")
    old = LIB.with_name(f".huta-client.old-{os.getpid()}")
    new.mkdir(mode=0o755)
    try:
        with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tar:
            for m in tar.getmembers():
                if not (m.isfile() and BUNDLE_MEMBER.fullmatch(m.name)):
                    raise ClientError(f"unexpected entry in the client bundle: {m.name[:80]!r}")
                rel = m.name.removeprefix("huta-client/").removeprefix("src/")
                dest = new / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(tar.extractfile(m).read())
                dest.chmod(0o755 if rel.endswith(".sh") else 0o644)
        if not (new / "huta" / "client.py").is_file():
            raise ClientError("the client bundle has no client")
        os.rename(LIB, old)
        os.rename(new, LIB)
    except BaseException:
        shutil.rmtree(new, ignore_errors=True)
        raise
    shutil.rmtree(old, ignore_errors=True)
    return local_rev()


def _after_command() -> None:
    """Keep the client at the host's version: update by default, or only say so when the box
    set `auto_update = false`."""
    server = SEEN["server"]
    if not server or server == "unknown" or server == local_rev() or not _updatable():
        return
    try:
        auto = _config().get("auto_update", True) is not False
    except (ClientError, OSError, tomllib.TOMLDecodeError):
        auto = False
    if not auto:
        print(f"huta: the server runs {server[:12]}, this client {local_rev()[:12]}; "
              "update with `huta self-update`", file=sys.stderr)
        return
    try:
        print(f"huta: client updated to the server's version {self_update()[:12]}", file=sys.stderr)
    except (ClientError, OSError, ValueError, KeyError, subprocess.SubprocessError) as e:
        print(f"huta: couldn't update the client to the server's {server[:12]}: {e}; "
              "try `huta self-update`", file=sys.stderr)


def cmd_self_update(a) -> int:
    before = local_rev()
    after = self_update()
    print(f"client {before[:12]} → {after[:12]}" if before != after else f"client already at {after[:12]}")
    return 0


def _push_image(cfg: dict, ref: str) -> str:
    """Push the local build to the host's registry; return the manifest digest it reports."""
    remote = f"{cfg['push']['registry']}/{ref}"
    subprocess.run(["docker", "tag", ref, remote], check=True)
    r = subprocess.run(["docker", "push", remote], capture_output=True, text=True)
    if r.returncode != 0:
        raise ClientError(f"docker push failed (did you run `huta login`?):\n{r.stderr.strip()[-1000:]}")
    digests = re.findall(r"digest: (sha256:[0-9a-f]{64})", r.stdout)
    if not digests:
        raise ClientError("docker push did not report a digest")
    return digests[-1]


def _send(req: dict, wait: bool) -> dict | None:
    cfg = _config()
    mode = cfg.get("transport", "pull")
    if mode == "push":
        return _ssh(cfg, req)
    if mode != "pull":
        raise ClientError(f"unknown transport {mode!r}")
    inbox = Path(cfg["pull"]["inbox"])
    outbox = Path(cfg["pull"]["outbox"])
    tmp = inbox / f".{req['id']}.json.tmp"
    # 0600: a request can carry a secret's value (op secret), and only this user and the host
    # may read it (codex secrets #3).
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(json.dumps(req))
    os.replace(tmp, inbox / f"{req['id']}.json")   # appears whole or not at all
    if not wait:
        print(f"sent request {req['id']}; the answer will be in {outbox}/{req['id']}.json")
        return None
    ans = outbox / f"{req['id']}.json"
    placed = inbox / f"{req['id']}.json"
    t0 = time.monotonic()
    deadline = t0 + 600
    nudge = t0 + 15
    said_claimed, beat = False, t0 + 30
    while time.monotonic() < deadline:
        if ans.exists():
            return _check(json.loads(ans.read_text()), req)
        if req["op"] == "submit":
            # Say where the request is, so a slow step never looks like a hang.
            if not said_claimed and not placed.exists():
                said_claimed = True
                _progress("the host picked up the request: checking the commit and importing "
                          "the image (can take a minute)")
            if time.monotonic() > beat:
                beat = time.monotonic() + 30
                _progress(f"still {'working' if said_claimed else 'waiting for the host to pick it up'}"
                          f" ({int(time.monotonic() - t0)} s)")
        if time.monotonic() > nudge and placed.exists():
            # Still unclaimed: it may have landed while the host was finishing a run and
            # missed the watch. Renaming it out and back in fires the watch again.
            nudge = time.monotonic() + 15
            try:
                os.replace(placed, tmp)
                os.replace(tmp, placed)
            except FileNotFoundError:
                pass                               # the host claimed it meanwhile
        time.sleep(1)
    if req["op"] in ("secret", "env"):
        # Claimed but not answered yet: the host may still stage it, so wait for its answer.
        if not placed.exists():
            for _ in range(120):
                if ans.exists():
                    return _check(json.loads(ans.read_text()), req)
                time.sleep(1)
            raise ClientError(f"the host took the request but hasn't answered; check {ans} later "
                              "(the value may be staged)")
        # Don't leave a value lying in the inbox if the host never picked it up.
        for p in (placed, tmp):
            try:
                p.unlink()
            except FileNotFoundError:
                pass
        if not ans.exists():
            raise ClientError("the host didn't pick up the request in 10 minutes; it was removed, "
                              "send it again later")
        return _check(json.loads(ans.read_text()), req)
    raise ClientError(f"no answer after 10 minutes; check {ans} later")


def _show(ans: dict) -> int:
    if not ans.get("ok"):
        print(f"refused: {ans.get('error')}", file=sys.stderr)
        return 1
    if ans.get("text"):
        print(ans["text"])
    if isinstance(ans.get("warning"), str):
        print(f"\n{ans['warning'][:300]}\n  If that isn't what you meant, ask the owner to "
              "reject this plan.", file=sys.stderr)
    if ans.get("next"):
        print(f"\n{ans['next']}")
    return 0


def _req(op: str, **fields) -> dict:
    return {"v": 1, "id": secrets.token_hex(8), "op": op, **fields}


def cmd_submit(a) -> int:
    root, sha = _repo()
    app = _app(root, a.app)
    project = app.get("project")
    refs = image_refs(project, sha, app)
    for ref in refs.values():
        if subprocess.run(["docker", "image", "inspect", ref], capture_output=True).returncode != 0:
            raise ClientError(f"{ref} not built; run `huta pack` first")
    ref = build_ref(project, sha)
    fields = {"project": project, "target": a.target, "sha": sha, "image": ref}
    cfg = _config()
    push = cfg.get("transport") == "push"
    if len(refs) > 1:
        # Several images (DESIGN-v2 §3): all of them, each with its digest when pushed. A
        # one-image project sends exactly the v1 request, so older hosts keep working.
        fields["images"] = {}
        for name, r in refs.items():
            entry = {"image": r}
            if push:
                entry["digest"] = _push_image(cfg, r)
                print(f"pushed {r} ({entry['digest'][:19]})", flush=True)
            fields["images"][name] = entry
        if push:
            fields["digest"] = fields["images"][next(n for n, r in refs.items() if r == ref)]["digest"]
    elif push:
        fields["digest"] = _push_image(cfg, ref)
        print(f"pushed {ref} ({fields['digest'][:19]})", flush=True)
    ans = _send(_req("submit", **fields), not a.no_wait)
    if not ans:
        return 0
    rc = _show(ans)
    if rc or not getattr(a, "follow", False) or not ans.get("release"):
        return rc
    return _follow(ans["release"])


TERMINAL = {"live", "nothing-activated", "rolled-back", "needs-human", "rejected", "superseded"}


def _follow(rid: str) -> int:
    """--follow: report the release's events as they happen, until it ends (approval included:
    up to the 30-minute plan expiry, then the release itself)."""
    _progress(f"following {rid}: waiting for the owner's approval (Telegram button or "
              f"sudo huta approve {rid}); Ctrl-C stops following, not the release")
    seen = 0
    deadline = time.monotonic() + 50 * 60
    while time.monotonic() < deadline:
        ans = _send(_req("log", release=rid), True)
        if not ans.get("ok"):
            print(f"refused: {ans.get('error')}", file=sys.stderr)
            return 1
        lines = (ans.get("text") or "").splitlines()
        for line in lines[seen:]:
            print(f"  {line}", flush=True)
        seen = max(seen, len(lines))
        if ans.get("state") in TERMINAL:
            print(f"outcome: {ans['state']}")
            return 0 if ans["state"] == "live" else 1
        time.sleep(5)
    print(f"still not finished after 50 minutes; check with huta log {rid}", file=sys.stderr)
    return 1


def cmd_login(a) -> int:
    """Push transport: get this box's registry login from the host over ssh and hand it to
    `docker login` on stdin. The password is never printed or stored by huta."""
    cfg = _config()
    if cfg.get("transport") != "push":
        raise ClientError("`huta login` is only for the push transport")
    ans = _ssh(cfg, _req("credentials"))
    if not ans.get("ok"):
        raise ClientError(ans.get("error", "refused"))
    r = subprocess.run(["docker", "login", ans["registry"], "-u", ans["username"],
                        "--password-stdin"], input=ans["password"], capture_output=True, text=True)
    if r.returncode != 0:
        raise ClientError(f"docker login failed: {r.stderr.strip()[-300:]}")
    print(f"logged in to {ans['registry']} as {ans['username']}")
    return 0


def cmd_status(a) -> int:
    return _show(_send(_req("status", project=a.project, target=a.target), True))


def cmd_log(a) -> int:
    return _show(_send(_req("log", release=a.release), True))


def cmd_jobs(a) -> int:
    return _show(_send(_req("jobs", project=a.project, target=a.target), True))


LOG_OPTS = ("since", "until", "grep", "tail", "slot", "release", "job", "component")


def cmd_observe(a) -> int:
    fields = {k: getattr(a, k) for k in ("since", "until") if getattr(a, k, None) is not None}
    return _show(_send(_req(a.cmd, project=a.project, target=a.target, **fields), True))


def cmd_diag(a) -> int:
    ans = _send(_req("diag", project=a.project, target=a.target, diag=a.name), True)
    rc = _show(ans)
    return rc if rc or ans.get("exit") in (0, None) else 1


def cmd_data(a) -> int:
    fields = {"action": a.action}
    if a.action == "runs":
        if a.paths or a.older_than or a.name or a.dry_run or a.depth is not None:
            raise ClientError("huta data runs <project> <target>")
    elif a.action == "grow":
        if len(a.paths) != 1 or a.older_than or a.name or a.dry_run or a.depth is not None:
            raise ClientError("huta data grow <project> <target> <size>   (e.g. 12g)")
        fields["size"] = a.paths[0]
    elif a.action in ("du", "ls"):
        if len(a.paths) > 1:
            raise ClientError(f"huta data {a.action} <project> <target> [DIR]")
        if a.older_than or a.name or a.dry_run:
            raise ClientError("--older-than, --name and --dry-run are for huta data rm|prune")
        if a.paths:
            fields["dir"] = a.paths[0]
        if a.depth is not None:
            fields["depth"] = a.depth
    else:
        if a.depth is not None:
            raise ClientError("--depth is for huta data du")
        if a.action == "rm":
            if not a.paths:
                raise ClientError("huta data rm <project> <target> PATH… [--dry-run]")
            if a.older_than or a.name:
                raise ClientError("--older-than and --name are for huta data prune")
            fields["paths"] = a.paths
        else:
            if len(a.paths) != 1 or not a.older_than:
                raise ClientError("huta data prune <project> <target> DIR --older-than 14d "
                                  "[--name GLOB] [--dry-run]")
            fields["dir"] = a.paths[0]
            fields["older_than"] = a.older_than
            if a.name:
                fields["glob"] = a.name
        if a.dry_run:
            fields["dry_run"] = True
    ans = _send(_req("data", project=a.project, target=a.target, **fields), True)
    rc = _show(ans)
    if ans.get("ok") and ans.get("at_least"):
        print("(at least: the host stopped the walk at its budget; narrow it with DIR)",
              file=sys.stderr)
    if ans.get("ok") and ans.get("cut"):
        print("(stopped at the host's budget: run the same command again to go on)",
              file=sys.stderr)
    if ans.get("ok") and ans.get("plan"):
        what = "the volume grows only when" if a.action == "grow" else \
            "nothing is deleted until"
        print(f"(plan {ans['plan']}: {what} the owner approves it; "
              f"huta data runs {a.project} {a.target} shows its outcome)", file=sys.stderr)
    return rc


MAINT_DONE = ("applied", "failed", "needs-human")


def cmd_maint(a) -> int:
    fields = {}
    if a.result and a.name:
        raise ClientError("huta maint <project> <target> <name>, or --result <id>")
    if a.wait and not a.name:
        raise ClientError("--wait is for running a maint: huta maint <project> <target> <name>")
    if a.result:
        fields["run"] = a.result
    elif a.name:
        fields["maint"] = a.name
    ans = _send(_req("maint", project=a.project, target=a.target, **fields), True)
    rc = _show(ans)
    if rc or not (a.wait and ans.get("run")):
        return rc if rc or not a.result else (0 if ans.get("state") == "applied" else 1)
    # Poll the run's outcome: the copy and the command take their time (at most 30 minutes
    # for the command, plus the copy).
    end = time.monotonic() + 3 * 3600
    while time.monotonic() < end:
        time.sleep(10)
        got = _send(_req("maint", project=a.project, target=a.target, run=ans["run"]), True)
        if not got.get("ok"):
            return _show(got)
        if got.get("state") in MAINT_DONE:
            print()
            _show(got)
            return 0 if got["state"] == "applied" else 1
    print(f"(still running; huta maint {a.project} {a.target} --result {ans['run']})",
          file=sys.stderr)
    return 1


def cmd_logs(a) -> int:
    fields = {k: getattr(a, k) for k in LOG_OPTS if getattr(a, k) is not None}
    ans = _send(_req("logs", project=a.project, target=a.target, **fields), True)
    rc = _show(ans)
    if ans.get("ok") and ans.get("truncated"):
        print("(truncated: the host says how above)", file=sys.stderr)
    return rc


def _read_env_file(path: str) -> dict[str, str]:
    """KEY=VALUE lines (comments, blank lines, `export `, simple quotes), as the host reads them."""
    from .runtime import parse_env_file
    return parse_env_file(Path(path).read_text())


def _strict_env(path: str) -> dict[str, str]:
    """KEY=VALUE lines, refused whole on anything unclear (a line without =, a bad name, a key
    twice): a box env import must not drop or replace a variable silently. Comments, blank
    lines, `export ` and one pair of matching quotes are allowed, as the host reads env files."""
    import re as _re
    out: dict[str, str] = {}
    for i, line in enumerate(Path(path).read_text().splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        k, sep, v = line.partition("=")
        k, v = k.strip(), v.strip()
        if not sep or not _re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", k):
            raise ClientError(f"{path}:{i}: not a KEY=VALUE line with an UPPER_CASE name")
        if k in out:
            raise ClientError(f"{path}:{i}: {k} appears twice")
        if v[:1] in ("'", '"'):
            q = v[0]
            if len(v) < 2 or v[-1] != q or q in v[1:-1]:
                raise ClientError(f"{path}:{i}: {k}: quotes that don't close at the end of the "
                                  "line (no comment after a quoted value)")
            v = v[1:-1]
        elif " #" in v:
            raise ClientError(f"{path}:{i}: {k}: ' #' in an unquoted value (a comment? quote "
                              "the value, or move the comment to its own line)")
        out[k] = v
    return out


def _env_values_ok(values: dict[str, str]) -> None:
    import re as _re
    from .proto import ENV_MAX_NAMES, MAX_SECRET
    if len(values) > ENV_MAX_NAMES:
        raise ClientError(f"{len(values)} variables; a target's box env holds at most {ENV_MAX_NAMES}")
    for name, value in values.items():
        if not value or len(value) > MAX_SECRET or _re.search(r"[\x00-\x1f\x7f]", value):
            raise ClientError(f"{name}: one line of 1..{MAX_SECRET} characters, no control "
                              "characters (a multi-line value is set by the operator)")


def _env_send(project: str, target: str, action: str, **fields) -> dict:
    ans = _send(_req("env", project=project, target=target, action=action, **fields), True)
    if not ans.get("ok"):
        raise ClientError(f"refused: {ans.get('error')}")
    return ans


def _env_chunks(values: dict[str, str]) -> list[dict[str, str]]:
    """Split values into requests that each fit MAX_REQUEST (each is staged whole)."""
    from .proto import MAX_REQUEST
    out, cur = [], {}
    base = len(json.dumps(_req("env", project="p" * 31, target="t" * 31, action="set",
                               values={}, part=True)).encode())

    def size(d):
        return base + len(json.dumps(d).encode())
    for n, v in sorted(values.items()):
        if size({n: v}) > MAX_REQUEST:
            raise ClientError(f"{n}: too large to send in one request (as JSON it is over "
                              f"{MAX_REQUEST} bytes); the operator sets it on the host")
        trial = {**cur, n: v}
        if cur and size(trial) > MAX_REQUEST:
            out.append(cur)
            trial = {n: v}
        cur = trial
    if cur:
        out.append(cur)
    return out


def cmd_env(a) -> int:
    """A target's own env, set from this box (docs/PLAN-box-env.md). Values come from stdin
    (not echoed on a terminal) or an env file, never the command line; the host stages them
    and they go live with a release the owner approves. No command reads a value back."""
    p, t = a.project, a.target
    if a.action in ("list", "apply") and (a.names or a.file):
        raise ClientError(f"huta env {a.action} <project> <target>")
    if a.action == "list":
        return _show(_env_send(p, t, "list"))
    if a.action == "apply":
        return _show(_env_send(p, t, "apply"))
    if a.action == "discard":
        return _show(_env_send(p, t, "discard", **({"names": a.names} if a.names else {})))
    if a.action == "rm":
        if not a.names or a.file:
            raise ClientError("huta env rm <project> <target> NAME…")
        _show(_env_send(p, t, "rm", names=a.names))
        return _show(_env_send(p, t, "apply")) if a.apply else 0
    if a.action == "set":
        if not a.names or a.file:
            raise ClientError("huta env set <project> <target> NAME…; values come from stdin, "
                              "one line each in the same order")
        if sys.stdin.isatty():
            import getpass
            values = {n: getpass.getpass(f"{n} (not echoed): ") for n in a.names}
        else:
            lines = sys.stdin.read().split("\n")
            if lines and lines[-1] == "":
                lines.pop()
            if len(lines) != len(a.names):
                raise ClientError(f"{len(a.names)} names but {len(lines)} lines on stdin")
            values = dict(zip(a.names, lines))
        if len(set(a.names)) != len(a.names):
            raise ClientError("a name is given twice")
        apply = a.apply
    else:   # import
        if not a.file:
            raise ClientError("huta env import <project> <target> --from <env file> [NAME…]")
        env = _strict_env(a.file)
        missing = [n for n in a.names if n not in env]
        if missing:
            raise ClientError(f"not in {a.file}: {', '.join(missing)}")
        values = {n: env[n] for n in (a.names or env)}
        if not values:
            raise ClientError(f"no variables in {a.file}")
        apply = not a.no_apply
    _env_values_ok(values)
    chunks = _env_chunks(values)
    if len(chunks) > 1:
        # The whole batch is checked first (names, caps), so a refusal can't come halfway.
        _env_send(p, t, "check", batch={n: len(v.encode()) for n, v in values.items()})
    for c in chunks:
        # A part of a checked batch: the host checks the caps on the whole batch (done), not
        # on what a part leaves in between.
        _show(_env_send(p, t, "set", values=c, **({"part": True} if len(chunks) > 1 else {})))
    return _show(_env_send(p, t, "apply")) if apply else 0


def cmd_secret(a) -> int:
    """Send a value for a secret the host registry already names. The host stages it; it goes
    live only with a release the owner approves (the plan lists it). Values never go on the
    command line: they come from stdin (not echoed on a terminal) or from an env file."""
    if a.action == "set":
        if len(a.names) != 1 or a.file:
            raise ClientError("huta secret set <project> <NAME>; the value comes from stdin")
        if sys.stdin.isatty():
            import getpass
            value = getpass.getpass(f"{a.names[0]} (not echoed): ")
        else:
            value = sys.stdin.read()
        values = {a.names[0]: value.rstrip("\n")}
    else:
        if not a.file or not a.names:
            raise ClientError("huta secret import <project> NAME… --from <env file>")
        env = _read_env_file(a.file)
        missing = [n for n in a.names if n not in env]
        if missing:
            raise ClientError(f"not in {a.file}: {', '.join(missing)}")
        values = {n: env[n] for n in a.names}
    import re as _re
    from .proto import MAX_REQUEST, MAX_SECRET
    for name, value in values.items():
        if not value.strip():
            raise ClientError(f"{name}: empty value")
        if len(value) > MAX_SECRET or _re.search(r"[\x00-\x1f\x7f]", value):
            raise ClientError(f"{name}: a box can send one line of at most {MAX_SECRET} "
                              "characters; a multi-line secret is set by the operator on the host")
    rc = 0
    for name, value in values.items():
        req = _req("secret", project=a.project, name=name, value=value)
        if len(json.dumps(req).encode()) > MAX_REQUEST:
            raise ClientError(f"{name}: the value is too large to send")
        ans = _send(req, True)
        rc |= _show(ans)
    return rc


SNAP_FINAL = {"delivered", "deleted", "failed", "rejected", "expired", "needs-human"}
SNAP_POLL = 10                 # seconds between status polls (--wait)
SNAP_WAIT = 45 * 60            # how long --wait polls at most
SNAP_FILE = re.compile(r"[a-z0-9][a-z0-9-]{0,120}\.tar\.gz")
SNAP_ID = re.compile(r"[0-9a-f]{8}")


def _ago(ts) -> str:
    if not isinstance(ts, (int, float)) or isinstance(ts, bool):
        return "-"
    s = max(0, time.time() - ts)
    if s < 3600:
        return f"{int(s // 60)} min ago"
    if s < 2 * 86400:
        return f"{s / 3600:.1f} h ago"
    return f"{s / 86400:.1f} d ago"


def _when(ts) -> str:
    if not isinstance(ts, (int, float)) or isinstance(ts, bool):
        return "-"
    return time.strftime("%m-%d %H:%M", time.localtime(ts))


def _bytes(n) -> str:
    if type(n) is not int:
        return "-"
    for unit, shift in (("GiB", 30), ("MiB", 20), ("KiB", 10)):
        if n >= 1 << shift:
            return f"{n / (1 << shift):.1f} {unit}"
    return f"{n} B"


def _snap_text(v) -> str:
    """A snapshot as the host's answer has it (huta's own facts only), for people."""
    if not isinstance(v, dict):
        return "(no snapshot in the answer)"
    out = [f"{v.get('id')}  {v.get('name')}  {v.get('state')}"
           + (f" ({v['refusal']})" if v.get("refusal") else ""),
           f"  asked for {_ago(v.get('created'))}"]
    if v.get("size") is not None:
        out.append(f"  {_bytes(v.get('size'))} packed, sha256 {v.get('sha256')}")
    if v.get("path"):
        out.append(f"  in the outbox: {v['path']}")
    if v.get("deleted"):
        out.append(f"  deleted at {_when(v['deleted'])}")
    elif v.get("delete_after"):
        out.append(f"  the host deletes it at {_when(v['delete_after'])}")
    return "\n".join(out)


def _snap_table(views) -> str:
    if not isinstance(views, list) or not views:
        return "no snapshots of this target for this box"
    rows = [("ID", "NAME", "STATE", "ASKED", "SIZE", "DELETED AT", "REFUSAL")]
    for v in views:
        if not isinstance(v, dict):
            continue
        rows.append((str(v.get("id")), str(v.get("name")), str(v.get("state")),
                     _ago(v.get("created")), _bytes(v.get("size")),
                     _when(v.get("deleted") or v.get("delete_after")),
                     str(v.get("refusal") or "")))
    w = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    return "\n".join("  ".join(c.ljust(w[i]) for i, c in enumerate(r)).rstrip() for r in rows)


def _snap_status(a, sid: str) -> dict:
    ans = _send(_req("snapshot-status", project=a.project, target=a.target, snapshot_id=sid),
                True)
    if not ans.get("ok"):
        raise ClientError(f"refused: {ans.get('error')}")
    if not isinstance(ans.get("snapshot"), dict):
        raise ClientError("the host's answer has no snapshot")
    return ans["snapshot"]


def _snap_wait(a, sid: str, state: str | None) -> int:
    """--wait: poll status until delivered or another final state."""
    deadline = time.monotonic() + SNAP_WAIT
    _progress(f"waiting for {sid}: the host prepares it, then the owner approves it "
              "(Ctrl-C stops waiting, not the snapshot)")
    while True:
        v = _snap_status(a, sid)
        if v.get("state") != state:
            state = v.get("state")
            _progress(f"{sid}: {state}" + (f" ({v['refusal']})" if v.get("refusal") else ""))
        if state in SNAP_FINAL:
            break
        if time.monotonic() + SNAP_POLL > deadline:
            print(f"still {state} after {SNAP_WAIT // 60} minutes; check with "
                  f"huta snapshot status {a.project} {a.target} {sid}", file=sys.stderr)
            return 1
        time.sleep(SNAP_POLL)
    print(_snap_text(v))
    if state != "delivered":
        return 1
    if _config().get("transport", "pull") == "pull":
        print(f"\ncopy it out: huta snapshot get {a.project} {a.target} {sid}")
    return 0


def _snap_get(a) -> int:
    """Pull: copy a delivered snapshot out of this box's outbox mount, checking the size and
    sha256 the host answers, into a new 0600 file (never over an existing one)."""
    import hashlib
    cfg = _config()
    if cfg.get("transport", "pull") != "pull":
        raise ClientError("`huta snapshot get` over push comes with push delivery of snapshots "
                          "(milestone S4)")
    if not SNAP_ID.fullmatch(a.id):
        raise ClientError("a snapshot id is 8 hex characters")
    v = _snap_status(a, a.id)
    if v.get("state") != "delivered":
        raise ClientError(f"snapshot {a.id} is {v.get('state')}, not delivered"
                          + (f" ({v['refusal']})" if v.get("refusal") else ""))
    name, path, size, digest = v.get("file"), v.get("path"), v.get("size"), v.get("sha256")
    if not (isinstance(name, str) and SNAP_FILE.fullmatch(name)
            and path == f"snapshots/{a.id}/{name}" and type(size) is int and size >= 0
            and isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest)):
        raise ClientError("the host's answer doesn't name a file in the outbox")
    dest = Path(a.out) if a.out else Path(name)
    if not dest.name or dest.name in (".", ".."):
        raise ClientError(f"{dest}: name a file")
    if os.path.lexists(dest):
        raise ClientError(f"{dest} exists; huta never writes over a file")
    dirflags = os.O_RDONLY | os.O_DIRECTORY
    fds: list[int] = []
    try:
        try:
            # Every step without following a link: the box's files are this user's to change.
            fds.append(os.open(cfg["pull"]["outbox"], dirflags))
            for part in ("snapshots", a.id):
                fds.append(os.open(part, dirflags | os.O_NOFOLLOW, dir_fd=fds[-1]))
            src = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fds[-1])
        except OSError as e:
            raise ClientError(f"{path} in the outbox: {e.strerror} (a plain file, no symlink "
                              "on the way)") from None
        fds.append(src)
        if not _is_reg(src):
            raise ClientError(f"{path} in the outbox is not a plain file")
        dfd = os.open(str(dest.parent), dirflags)
        fds.append(dfd)
        # Staged in a private 0700 directory held by its fd: another user of a shared
        # directory can't swap the checked file before it is linked into place.
        tdir = tempfile.mkdtemp(prefix=f".{dest.name}.", suffix=".partial", dir=dest.parent)
        tdfd = os.open(tdir, dirflags | os.O_NOFOLLOW)
        fds.append(tdfd)
        if os.fstat(tdfd).st_uid != os.geteuid():
            raise ClientError(f"{tdir}: not this user's")
        tmp = "data"
        out = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600,
                      dir_fd=tdfd)
        try:
            h, n = hashlib.sha256(), 0
            with os.fdopen(out, "wb", closefd=False) as f:
                for chunk in iter(lambda: os.read(src, 1 << 20), b""):
                    n += len(chunk)
                    if n > size:
                        break
                    h.update(chunk)
                    f.write(chunk)
                f.flush()
                os.fsync(out)
            if n != size:
                raise ClientError(f"{path}: {'more' if n > size else n} bytes, the host says "
                                  f"{size}; not copied")
            if h.hexdigest() != digest:
                raise ClientError(f"{path}: sha256 doesn't match the host's; not copied")
            try:
                os.link(tmp, dest.name, src_dir_fd=tdfd, dst_dir_fd=dfd)
            except FileExistsError:
                raise ClientError(f"{dest} exists; huta never writes over a file") from None
            os.fsync(dfd)
        finally:
            os.close(out)
            try:
                os.unlink(tmp, dir_fd=tdfd)
            except FileNotFoundError:
                pass
            try:
                os.rmdir(os.path.basename(tdir), dir_fd=dfd)
            except OSError:
                pass
    finally:
        for fd in reversed(fds):
            os.close(fd)
    print(f"{dest}: {_bytes(size)}, sha256 {digest} (checked)")
    print(f"delete it when you are done; the host deletes its copy at "
          f"{_when(v.get('delete_after'))}")
    return 0


def _is_reg(fd: int) -> bool:
    return stat.S_ISREG(os.fstat(fd).st_mode)


def cmd_snapshot(a) -> int:
    """A sanitized copy of a target's data (docs: commands.md, `huta snapshot`)."""
    if a.action != "list" and not a.arg:
        raise ClientError(f"huta snapshot {a.action} <project> <target> "
                          + ("<name>" if a.action == "request" else "<id>"))
    if a.action == "list" and a.arg:
        raise ClientError("huta snapshot list <project> <target>")
    if a.action != "request" and (a.reason is not None or a.wait):
        raise ClientError("--reason and --wait go with `huta snapshot request`")
    if a.action != "get" and a.out:
        raise ClientError("--out goes with `huta snapshot get`")
    if a.action == "request":
        fields = {"project": a.project, "target": a.target, "snapshot": a.arg}
        if a.reason:
            reason = a.reason.strip()
            if len(reason) > 200 or re.search(r"[\x00-\x1f\x7f]", reason):
                raise ClientError("--reason: one line of at most 200 printable characters")
            if reason:
                fields["reason"] = reason
        ans = _send(_req("snapshot", **fields), True)
        rc = _show(ans)
        if rc or not a.wait:
            return rc
        if not (isinstance(ans.get("snapshot_id"), str) and SNAP_ID.fullmatch(ans["snapshot_id"])):
            raise ClientError("the host's answer has no snapshot id")
        if ans.get("state") in SNAP_FINAL:
            return 0 if ans["state"] == "delivered" else 1
        return _snap_wait(a, ans["snapshot_id"], ans.get("state"))
    if a.action == "list":
        ans = _send(_req("snapshot-list", project=a.project, target=a.target), True)
        if not ans.get("ok"):
            return _show(ans)
        print(_snap_table(ans.get("snapshots")))
        return 0
    a.id = a.arg
    if a.action == "status":
        print(_snap_text(_snap_status(a, a.id)))
        return 0
    if a.action == "rm":
        return _show(_send(_req("snapshot-rm", project=a.project, target=a.target,
                                snapshot_id=a.id), True))
    return _snap_get(a)


def _overview() -> str:
    """What bare `huta` prints: where this box ships to, and the next thing to type."""
    where = "not set up yet: see https://huta.run/install.md"
    try:
        c = tomllib.loads(CONFIG.read_text())
        t = c.get("transport")
        if t == "push":
            where = f"push to {c['push']['ssh'].split('@', 1)[-1]} (registry {c['push']['registry']})"
        elif t == "pull":
            where = f"pull (inbox {c['pull']['inbox']})"
    except (OSError, KeyError, tomllib.TOMLDecodeError):
        pass
    return f"""huta: ship this project to your server; prod waits for the owner's approval.
this box: {where}

  huta pack                     build the image for HEAD (clean checkout, deploy/app.toml)
  huta submit <target>          ask the server to plan it, e.g. huta submit prod
  huta status <project> <target>  releases and what's live
  huta log <release>            one release's events
  huta jobs <project> <target>  the live release's jobs, next runs, last outcomes
  huta logs <project> <target>  container logs, redacted (--since 1h --grep … --slot live)
  huta egress-log|traffic|crashes <project> <target>   refusals, edge summary, crash reports
  huta diag <project> <target> <name>   a [[diag]] of the live release (no network, no secrets)
  huta data du <project> <target> [DIR]   what fills the data volume (ls DIR: its files)
  huta data rm|prune <project> <target> …   free room (--dry-run first): cleanable dirs at
                                once, elsewhere a plan the owner approves (huta data runs)
  huta data grow <project> <target> <size>   ask the owner to grow the volume (one tap)
  huta maint <project> <target> [name]   the live release's [[maint]]: list, or run one on
                                the live data (no tap; the site stops while it runs)
  huta secret set <project> <NAME>   send a secret's value (stdin); live after an approved release
  huta snapshot request <project> <target> <name>   a sanitized data copy, after the owner's OK
                                (then: huta snapshot status|get|rm <project> <target> <id>)
  huta login                    docker login to the server's registry (push boxes)
  huta self-update              get the server's client now (it also updates itself on use)

Docs for agents and people: https://huta.run/llms.md   ·   huta <command> -h for options"""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="huta", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", metavar="<command>")
    s = sub.add_parser("pack"); s.add_argument("--app", default="deploy/app.toml"); s.set_defaults(f=cmd_pack)
    s = sub.add_parser("submit"); s.add_argument("target"); s.add_argument("--app", default="deploy/app.toml")
    s.add_argument("--no-wait", action="store_true")
    s.add_argument("--follow", action="store_true",
                   help="after the plan, report approval, deploy steps and the outcome")
    s.set_defaults(f=cmd_submit)
    s = sub.add_parser("status"); s.add_argument("project"); s.add_argument("target"); s.set_defaults(f=cmd_status)
    s = sub.add_parser("log"); s.add_argument("release"); s.set_defaults(f=cmd_log)
    s = sub.add_parser("jobs"); s.add_argument("project"); s.add_argument("target"); s.set_defaults(f=cmd_jobs)
    s = sub.add_parser("logs", help="the target's container logs, redacted by the host")
    s.add_argument("project"); s.add_argument("target")
    s.add_argument("--since", help="90s, 15m, 1h (default), 2d, or a UTC time 2026-11-25T10:00")
    s.add_argument("--until", help="same forms as --since")
    s.add_argument("--grep", help="plain substring, case-insensitive (no regex)")
    s.add_argument("--tail", type=int, help="the last N matching lines (default 500, max 5000)")
    s.add_argument("--slot", choices=["a", "b", "live", "previous"])
    s.add_argument("--release", help="a release id (8 hex)")
    s.add_argument("--job", help="a job's output instead of the slots' (if the host allows it)")
    s.add_argument("--component", help="one component's lines (targets with several)")
    s.set_defaults(f=cmd_logs)
    for name, what in (("egress-log", "what the egress proxy refused for the target, per minute"),
                       ("traffic", "edge summary: requests per minute by status class, and 5xx"),
                       ("crashes", "Bugsink issues of the target (or a legacy service)")):
        s = sub.add_parser(name, help=what); s.add_argument("project"); s.add_argument("target")
        s.add_argument("--since", help="90s, 15m, 1h, 2d, or a UTC time")
        if name != "crashes":
            s.add_argument("--until")
        s.set_defaults(f=cmd_observe)
    s = sub.add_parser("diag", help="run a diagnostic the live release's app.toml declares")
    s.add_argument("project"); s.add_argument("target"); s.add_argument("name")
    s.set_defaults(f=cmd_diag)
    s = sub.add_parser("data", help="the target's data volume: du (sizes, file counts), ls (one "
                                    "directory, where the host allows names), rm and prune "
                                    "(in the live release's cleanable directories at once; "
                                    "elsewhere a plan the owner approves), runs (those plans), "
                                    "grow (ask the owner to grow the volume)")
    s.add_argument("action", choices=["du", "ls", "rm", "prune", "runs", "grow"])
    s.add_argument("project")
    s.add_argument("target")
    s.add_argument("paths", nargs="*", help="du/ls/prune: a directory relative to the data path "
                                            "(du/ls default: the top); rm: the paths to remove; "
                                            "grow: the new size (12g)")
    s.add_argument("--depth", type=int, help="du: directory levels (default 2; max 3, or 4 "
                                             "where names are allowed)")
    s.add_argument("--older-than", dest="older_than",
                   help="prune: remove files and symlinks older than this (36h, 14d)")
    s.add_argument("--name", help="prune: only names matching this pattern ('*.log')")
    s.add_argument("--dry-run", dest="dry_run", action="store_true",
                   help="rm/prune: say what would go, remove nothing")
    s.set_defaults(f=cmd_data)
    s = sub.add_parser("maint", help="the live release's [[maint]]: list them, run one on the "
                                     "live data (no tap; the site stops meanwhile), or a run's "
                                     "outcome")
    s.add_argument("project"); s.add_argument("target")
    s.add_argument("name", nargs="?", help="the [[maint]] to run")
    s.add_argument("--result", metavar="ID", help="one run's outcome")
    s.add_argument("--wait", action="store_true",
                   help="after starting it, poll until the run ends and show its outcome")
    s.set_defaults(f=cmd_maint)
    s = sub.add_parser("secret", help="send a secret's value (stdin or --from); the owner approves it with a release")
    s.add_argument("action", choices=["set", "import"]); s.add_argument("project")
    s.add_argument("names", nargs="+"); s.add_argument("--from", dest="file")
    s.set_defaults(f=cmd_secret)
    s = sub.add_parser("env", help="a target's own env: set|import|rm|discard|list|apply; "
                                   "values go live with a release the owner approves")
    s.add_argument("action", choices=["set", "import", "rm", "discard", "list", "apply"])
    s.add_argument("project"); s.add_argument("target"); s.add_argument("names", nargs="*")
    s.add_argument("--from", dest="file")
    s.add_argument("--apply", action="store_true", help="set, rm: plan the live release now")
    s.add_argument("--no-apply", action="store_true", help="import: stage only")
    s.set_defaults(f=cmd_env)
    s = sub.add_parser("snapshot", help="a sanitized copy of a target's data, sent after the owner approves it")
    s.add_argument("action", choices=["request", "list", "status", "get", "rm"])
    s.add_argument("project"); s.add_argument("target")
    s.add_argument("arg", nargs="?", metavar="name|id",
                   help="request: the snapshot's name; status, get, rm: its id")
    s.add_argument("--reason", help="request: one line for the owner (at most 200 characters)")
    s.add_argument("--wait", action="store_true",
                   help="request: poll until it is delivered or ends (up to 45 minutes)")
    s.add_argument("--out", help="get: where to write it (default: ./<file>; never over a file)")
    s.set_defaults(f=cmd_snapshot)
    s = sub.add_parser("login"); s.set_defaults(f=cmd_login)
    s = sub.add_parser("self-update"); s.set_defaults(f=cmd_self_update)
    a = ap.parse_args(argv)
    if not a.cmd:
        print(_overview())
        return 0
    try:
        rc = a.f(a)
        if a.cmd != "self-update":
            _after_command()
        return rc
    except (ClientError, OSError, KeyError, ValueError, subprocess.SubprocessError,
            tomllib.TOMLDecodeError) as e:
        print(f"huta: {e}", file=sys.stderr)
        return 1
