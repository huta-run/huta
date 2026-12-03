# huta architecture

## Roles

| Role | Where | Trusted with |
|---|---|---|
| **dev** | a build box or container, often with coding agents | building images, running tests, asking for a release |
| **host** | the production server, `huta` as root | everything: it verifies, plans and acts |
| **owner** | a person | approving production releases |

dev is trusted to *ask*, never to act. The host trusts only what it checks itself.

## A release

1. **pack** (dev): refuse a dirty tree (tracked changes), export the commit with `git archive`
   (untracked and git-ignored files never reach the build), build `linux/amd64` with
   `RELEASE_SHA` and labels `org.opencontainers.image.revision=<sha>` and
   `run.huta.project=<project>`, tag `huta-build/<project>:<sha12>`.
2. **import** (host): pull transport: `docker save` from the dev box, the archive is checked and
   every name stripped; push transport: pulled from the host's registry **by digest**. Either
   way the image is loaded by id and named `huta/<project>:<sha12>-<id12>`.
3. **submit** (host): check the sha is on `origin/main` (and, if required, that the newest
   GitHub Actions run of the workflow named `ci` for that sha on a push to `main` is completed
   with success), read
   `deploy/app.toml` from git at that sha, check the image (id, labels, non-root, linux/amd64),
   compute the effective config, compare the sha with the live one (GitHub compare: ahead,
   behind, diverged, identical; or unrelated, when the live commit isn't in the repo or shares
   no history with it), record a plan with a hash. A plan that goes back or isn't based
   on live carries a warning (plan text, Telegram, the submit answer's `warning`); it never
   refuses: going back on purpose is the owner's call. A refused submit untags its image.
4. **approve** (owner): with the ✅ Deploy button on the release's message in the Telegram topic, or
   `huta approve <release>` on the host (both end up in `cmd_approve`). Re-check everything
   under the target lock (state, 30-minute expiry, what is live, effective config, main, CI),
   then run the recipe. Expiry is applied here: an old plan stays `planned` until an approve
   attempt (CLI, or a late button press) marks it `superseded`.
5. **run** (`web` recipe): start the idle slot, verify `/healthz` reports `{"ok": true,
   "sha": "<sha>"}` on its own loopback port (the app must listen on `0.0.0.0` at the
   `app.toml` port inside the container), switch the vhost to it (journaled edge
   transaction, one graceful reload), keep the old slot running for the target's `drain`
   seconds, stop it, check the public URL. Long requests, streams and websockets on the old slot
   can be cut.

Every **approved** release ends in an outcome: `live`, `rolled-back` (it went live, its public
checks failed, traffic went back), `nothing-activated` (traffic never moved
to it: the previous release keeps serving, or on a first deploy the vhost still answers 503
`not released yet`), `needs-human`. A refusal before approval leaves no release; an unapproved
plan stays `planned` or becomes `superseded` / `rejected`.

## The contract

**Repo side** (`deploy/app.toml`, data only). Strict where it matters: unknown top-level keys,
unknown keys in `[components.*]`, `[images.*]` (`dockerfile`, `context`), `[state]` (`kind`:
`none` or `data`; `cleanable`, below), `[build]` (`test`), `[[smoke]]` and `[[jobs]]` are errors; `preflight` and
`external` must be empty; `components.*.image` must name the one `[images.*]` table.
`[[snapshot]]` (docs/PLAN-snapshot.md) names the repo's sanitize commands: 1..5, `name`, `cmd`
and `check` (argv), `timeout` (≤ 30m), `component` (default: the one that mounts the data);
only with data or a database, and the data path may not overlap `/snapshot`. It is part of
`recipe.effective` only when declared on a target whose registry entry allows snapshots
(elsewhere nothing can run it), and `plan_release` shows each added, changed or removed
one as a `📦` line with its commands (Telegram shows it too), which makes the release `infra`.
`[state] cleanable` (docs/PLAN-data-files.md, D2): with `kind = "data"` only, up to 20
directories relative to the data path, each ending in `/`, components `[A-Za-z0-9._-]{1,64}`
(never `.`, `..` or empty), unique, none inside another by whole components; `[]` or absent
leaves no key in the parsed app (plans and goldens unchanged). It is not in `effective`:
`plan_release` compares the live release's list with the new one and adds a `🧹 cleanable:
+cache/ −old/` line when they differ, which makes the release `infra` (so never one-tap-clean
for `watch.one_tap_clean`). `[[maint]]` (docs/PLAN-data-files.md, D4): with `kind = "data"`
only, at most 10 entries: `name` (`NAME_RE`, unique), `cmd` (1..64 strings ≤ 1024, no NUL;
`cmd[0]` a bare command name, or an absolute path whose `normpath` is not the component's data
path or under it; a relative path with `/` is refused), `timeout` (seconds; default 10m, ≤ 30m),
`room` (bytes, only when given; `"0"` is 0; absent means 5 % of the volume at run time),
`component` (only when given; default the public one, which must mount data). Absent or `[]`
leaves no key in the parsed app. It is not in `effective` either: `plan_release` adds a `🛠
maint <name> (new|changed, <digest12>): …` line per added or changed entry with the whole argv
(`shlex.quote`d, then `datause.escape`) and `🛠 maint <name> removed`, from the live release's
`app_toml` against the new one (`maint.plan_lines`), which makes the release `infra`;
`notify.render` shows 🛠 lines like 📦 ones (whole when they fit). v1 keys
(data mount, `concurrent_safe`, smoke checks, jobs) are specified in `DESIGN-v1.md` and the
agent docs (`site/public/docs/contract.md`, `runtime.md`).

```toml
schema = 1
project = "hello"
order = ["web"]            # top-level keys come before the first [table]

[images.web]
dockerfile = "examples/hello/Dockerfile"
context = "examples/hello"

[components.web]
image = "web"
kind = "http"
port = 8080
health = "/healthz"

[state]
kind = "none"
```

**Host side** (`/etc/huta/projects.d/<project>.toml`, root-owned; unknown target keys are
errors, uids unique across projects, ports and hosts unique across targets):

```toml
schema = 1
project = "hello"
repo = "example/hello"
app_toml = "deploy/app.toml"
uid = 20001
boxes = ["devbox"]             # dev boxes that may submit it and read status/log/jobs/logs (none: CLI only)
log_drop = ["enter setup code"]   # log lines holding one (case-insensitive) are never stored
[legacy.hello-old]             # a service of the project huta doesn't run: huta logs/crashes read it
unit = "hello.service"
env_file = "/opt/hello/.env"   # its values are redacted too; unreadable: nothing is shown
crashes = 12                   # optional Bugsink project id

[targets.prod]
hosts = ["hello.example.org"]
cloudflare = "orange"          # v0: orange only (Origin CA cert + Cloudflare-only filter)
slots = [18300, 18301]         # two loopback ports
egress = "none"                # or ["api.example.com:443", "*.cdn.example.net:443"]
limits = { memory = "64m", cpus = 0.5, pids = 64 }   # also tmp = "64m"
approve = "always"             # v0: always only
require_ci = true
keep_releases = 5
drain = 10                     # seconds the old slot keeps running after the switch (0..300)
# v1, optional (DESIGN-v1.md):
env = { PUBLIC_ORIGIN = "https://hello.example.org" }
secrets = ["API_TOKEN"]        # /etc/huta/secrets/<project>/<NAME>, set with `huta secret set`
upstreams = ["vpn-exit"]       # names from huta.toml [upstreams.*]
data = { size = "2g", backup = "hourly", concurrent = false }
# also browse = "dirs" ("off" | "dirs" | "files"), warn = 85 (50..99), maint = true, rm = true,
# maint_per_day = 12 (1..100) and output = false: huta data du|ls, the data warning, a box's
# rm/prune in cleanable dirs and [[maint]] runs, delete plans elsewhere, the day's maint cap and
# whether a maint's output reaches the box (docs/PLAN-data-files.md); grow = true and
# grow_max = "64g" (64m..512g): huta data grow, a plan the owner approves
# (docs/PLAN-data-grow.md); kept in the plan only when not at their default
access_log = true
logs = { days = 7, max = "200m", boxes = true, jobs = false }   # huta logs (the defaults)
crashes = 11                   # Bugsink project id (huta crashes)
adopt = "hello.example.org.caddy"   # moving a live site: its vhost file, replaced at the first release
edge = { body = "1g", timeout = "10m" }   # v2: request body limit, upstream timeouts (unset: unchanged)
# Monitoring hooks (docs/PLAN-monitoring.md; built: remote resources and the variables):
monitor = { uptime = true, errors = true, analytics = true }   # jobs = true: planned
matomo = 7                     # optional: adopt this Matomo site instead of creating one
watch = { window = "15m", new_issues = 1, events = 10, factor = 3.0 }   # after each release
# [targets.prod.components.api] monitor_env = true   also gives that component the variables
# Data snapshots for dev boxes (docs/PLAN-snapshot.md; built: data volumes, pull delivery;
# push delivery and Postgres planned):
snapshot = { max = "200m", keep = "24h", per_day = 4, scratch = "2g", canaries = ["CANARY_EMAIL"] }

# v2: a gateway, a hostname for a service huta doesn't run (DESIGN-v2 §1). No slots, uid or repo.
[targets.media]
kind = "gateway"
hosts = ["media.example.org"]
gateway = { to = "100.64.0.5:8080", secret = "GATEWAY_KEY", header = "X-Gateway-Key" }
```

A gateway's upstream is an IP in loopback, private, CGNAT or ULA space. Its secret header
lives in `<platform.caddy_secrets>/<p>--<t>.caddy` (default `/etc/caddy/huta-secrets`,
root:`caddy_group` 0640, directory 0750), imported by the vhost, so the vhost stays
world-readable without the value. `reconcile`, release, job and log commands skip or refuse
gateways; `huta edge` and `huta traffic` work.

**Platform** (`/etc/huta/huta.toml`):

```toml
schema = 1
[platform]
host = "myhost"
notify = ["/usr/local/bin/notify-owner"]   # optional fallback, used only without [telegram]
caddy_secrets = "/etc/caddy/huta-secrets"  # v2 gateways' header files (the default)
caddy_group = "caddy"                       # the group Caddy runs as (the default)
[postgres.images]              # v2: the only Postgres images targets may run, pinned by digest
"17" = "postgres@sha256:<64 hex>"
[external]                     # v2: the image huta publishes to Cloudflare with (pinned)
wrangler = "<repo>@sha256:<64 hex>"
[cloudflare]
zones = ["example.org"]        # huta refuses any Cloudflare call outside this list
[transport.pull]               # optional
inbox = "/srv/huta-dev/inbox"
outbox = "/srv/huta-dev/outbox"
container = "devbox"
owner_uid = 1001000
owner_gid = 1001000            # the dev user's group; required for snapshots over pull
[transport.push]               # optional
registry_local = "127.0.0.1:5000"
registry_public = "registry.example.org:4882"
ssh_host = "host.example.org"  # what `huta enroll` tells boxes to ssh to
ssh_port = 22
registry_project = "huta-registry"   # compose project restarted on enroll/revoke
# boxes = ["mybox"]            # optional, older configs; enrolled boxes need no entry here
                               # (which projects a box may use: each project's own `boxes`)
[telegram]                     # optional: history messages and one-tap approval
history_chat = -1001234567890
history_thread = 12
token_json = "/path/to/bot-config.json"
token_keys = ["bot", "token"]
owner_id = 123456789           # the owner's Telegram user id; the only one who can press
relay_user = "chatgw"          # the only user allowed on the press socket
buttons = true                 # only once the relay plugin is installed
[backup]                       # needed by targets with data (unless their backup = "off")
dir = "/var/backups/huta"
ship = ["/usr/local/sbin/huta-ship"]   # sends <dir>/<p>/<t>/current off the server; 75 = skipped
[disk]                         # optional (docs/PLAN-data-grow.md)
reserve = "10g"                # 1g..500g: free space kept beyond every huta image full
[logs]                         # optional
max_total = "2g"               # all targets' stored logs together; oldest hours go first
syslog = false                 # true: also send each stored (redacted) line to syslog
[crashes]                      # optional: Bugsink on this host, for huta crashes
url = "http://127.0.0.1:8000"  # loopback only; token: secrets/_platform/BUGSINK_TOKEN
host = "bugs.example.org"      # the Host header its ALLOWED_HOSTS accepts
[monitoring]                   # optional: wire targets into services the operator runs
prefix = "huta"                # remote names <prefix>_<project>_<target>[_<job>]
[monitoring.healthchecks]      # token: secrets/_platform/HEALTHCHECKS_API_KEY
url = "http://127.0.0.1:8000"  # management API: loopback http or https://<host>
ping = "https://hc.example.org/ping"   # ping base; huta builds ping URLs from it
host = ""                      # Host header for a loopback url (optional)
channels = "*"                 # sent only when a check is created
[monitoring.bugsink]           # API from [crashes]; token: BUGSINK_TOKEN (global, can create)
dsn_host = "bugs.example.org"  # the host in DSNs; must resolve to public addresses
team = "<team uuid>"           # the Bugsink team new projects belong to
[monitoring.matomo]            # token: MATOMO_TOKEN (superuser, to create sites)
url = "http://127.0.0.1:8081"
host = "stats.example.org"
[monitoring.watch]
window = "15m"                 # default watch window for targets, 5m..2h
[upstreams.vpn-exit]           # a host service containers may reach (opt-in per target)
to = "127.0.0.1:1080"
port = 4881                    # 4881..4899
```

Secrets live in `/etc/huta/secrets/` (root 0700), one file each. A value a dev box sent (op
`secret`) waits in `secrets/<project>/.staged/<NAME>` until a release that uses it is approved
(see "Secrets from a box" below). The platform ones are
`_platform/GITHUB_TOKEN` (read-only) and `_platform/CLOUDFLARE_API_TOKEN` (Zone Read, DNS Edit,
SSL and Certificates Edit, Zone Settings Edit, Config Rules Edit), and with `[monitoring]`
`HEALTHCHECKS_API_KEY`, `BUGSINK_TOKEN`, `MATOMO_TOKEN`; set them with `huta secret set
_platform <NAME>`. Push boxes' registry passwords are `registry/<box>`. huta writes two kinds
itself: `<project>/HUTA_SENTRY_DSN_<TARGET>` (a target's Bugsink DSN) and
`_monitor/CAPABILITIES` (healthchecks check ids, which work as ping capabilities; kept there so
the redactor hides them in every process).

**Setting up a host.** What a host needs besides huta itself (an amd64 KVM-class server with
cgroup v2 and loop devices; Docker with the compose plugin; Caddy importing
`<caddy_sites>/*.caddy`; nftables with the egress guard; Tailscale for boxes and the registry;
the registry compose project; the push socket and sshd drop-in; the two platform tokens) and the
order to do it in: `site/public/host.md` (https://huta.run/host.md), written for an agent on
that server.

## What huta generates

- **compose** per target (`/var/lib/huta/compose/<p>/<t>/compose.yaml`): services `slot-a` and
  `slot-b` running the image **by id**, as the project uid, read-only root filesystem, `/tmp`
  tmpfs, `cap_drop: ALL`, `no-new-privileges`, memory/cpu/pids limits, ports on 127.0.0.1 only,
  env from the registry (`env`, `secrets`) plus `RELEASE_SHA`, `HUTA_PROJECT`, `HUTA_TARGET`,
  `HUTA_SLOT`, `dns: 127.0.0.254` (no name resolution: Docker's resolver would be a way out), a
  bridge named `dp-<hash>`; with egress or upstreams the proxy variables and
  `huta-egress:host-gateway`; with data the volume bind-mounted at the manifest's path;
  `logging` pinned to `json-file` 10m×3, uncompressed (the collector reads those files).
  The host firewall gives `dp-*` bridges nothing but the egress daemon's ports
  (`systemd/nftables-huta-egress.nft.example`).
  With several components (DESIGN-v2 §3) the services are `slot-<s>-<component>`, each slot on
  its own network `huta_<p>_<t>_<s>2` (bridge `dp-<hash of the slot>`, ICC on, component names
  as aliases), labels `run.huta.component` (and `run.huta.public` on the public one), only the
  public component published, per-component limits, env and secrets, data only where named,
  workers with restart `no` until they have held for `worker_liveness` after the switch. The
  guard's `huta_intra` set lets exactly each slot bridge talk to itself; `huta egress sync`
  keeps it filled. Releases carry an image map (`releases.images`); every image is checked,
  with `run.huta.image` naming which it is.
- **egress policy** (`/run/huta-egress/policy.json`, root-written, world-readable): subnet →
  target, allowlist, upstreams, plus the host's own addresses and Docker subnets to refuse.
  `huta-egress.service` (DynamicUser) reads it.
- **data volume** per target: `/var/lib/huta/data/<p>/<t>.img` (ext4, sparse), a generated
  mount unit (`Before=docker.service`) at `/var/lib/huta/data/<p>/<t>/`; backups in
  `[backup] dir`/`<p>/<t>/{current,previous}`. Its size (`data.size_bytes`) is the larger of
  the registry's `data.size` and `<p>/<t>.grow.json` beside the image (`{"bytes", "plan",
  "at"}`, root 0600, written atomically by an approved `huta data grow`; huta never rewrites
  the registry, and `ensure` removes the file once `data.size` is at or above it). `ensure`
  creates, mounts and grows to that size; the grow steps (`data.grow_steps`: truncate the
  image, `losetup -c`, `resize2fs`, each checked against what is there, never shrinking) are
  shared with the approved growth. **Room** (`data.room(platform, path)`): free bytes
  (`f_bavail`), the host's `[disk] reserve` (default 10 GiB) and what every huta image (data
  volumes, snapshot scratch) **on the same filesystem** (by `st_dev`, each (dev, inode) once)
  may still allocate. A volume is created or grown (`_check_room`), and a snapshot's scratch
  made (`snapprep.room_check`), only if free ≥ the new bytes + that + the reserve, under the
  host-wide admission lock ("Growing a volume" below); `max_size` is the same rule solved for
  the size. resize2fs runs when the loop device is at least 1 MiB larger than ext4.
- **timers** per target: `huta-job_<p>_<t>_<job>.{timer,service}` and
  `huta-backup_<p>_<t>.{timer,service}` in `/etc/systemd/system` (marker line; only huta's own
  names are touched).
- **vhost** per target (`<caddy sites dir>/<first host>.caddy`): TLS with the target's Origin
  CA certificate, the Cloudflare-only filter, and `reverse_proxy` to the **one** live slot (or a
  503 `not released yet` before the first release). Its first line names the project and
  target; when the registry changes the first host, huta still finds the file under the old
  name by that line (two such files, or one beside the new name: refused, never guessed), and
  the next vhost change (a
  release, `huta edge --apply`) writes the new name and removes the old file in the same
  transaction.
- **Cloudflare**: one Origin CA certificate per target covering all its hosts; a per-host
  Configuration Rule `ssl = strict` (zone-wide settings are never changed, foreign rules are
  never rewritten and are re-read to prove it).

## Logs (`logs.py`) and status now (`runstate.py`)

- **Capture.** Slots log to `json-file` (pinned in compose). `huta logs-collect`
  (`huta-logs.timer`, every minute) reads each slot container's files from a cursor (container
  id → inode and offset, `<state_dir>/logs/<p>/<t>/.cursor.json`), follows Docker's rotation,
  joins Docker's 16 KiB partial entries into lines (cut at 64 KiB without a newline), and
  appends records to `<state_dir>/logs/<p>/<t>/<YYYY-MM-DDTHH>.jsonl` (UTC hour files, root
  0600). The cursor only moves past complete lines. `recipe.compose("up", …)` collects the
  target first, because `up` may recreate a slot container and its log; a failed start is
  collected right after its slot stops, and its container state goes into the release's events
  (`slot-state`). Jobs (`--log-driver none`) write their relayed output there too.
  One collector per target at a time (`flock` on `.lock`), separate from the target lock.
- **Gate at ingest, again at read.** A line holding a project `log_drop` string (raw text,
  lowercase) is dropped; otherwise `cfg.redact`, then cut at 8192 characters. Nothing
  unredacted is stored. A read redacts again (values learned since) and re-applies `log_drop`,
  then `--grep` (substring, lowercase, after redaction), then `--tail`, then the answer budget
  (900 000 bytes of JSON-encoded text; newest lines win; every cut is said in a `‹…›` line). A
  read scans at most 20 s.
- **Retention.** Per target `logs.days` (hour files older go) and `logs.max` (oldest hours go,
  never the current one); then `[logs] max_total` over all targets.
- **Access.** Op `logs` has the same `boxes` check as `status`; then `logs.boxes` for slot
  output and `logs.jobs` for `--job`. Each read is an event `logs-read` with the box, the
  filters and the line count. The operator's `huta logs` collects first.
- **syslog** (`[logs] syslog = true`): each stored line, after the gate, also goes to syslog
  (ident `huta/<p>/<t>`, facility daemon; stderr at notice). Off by default: the journal is
  readable by more users than huta's store.
- **Status now** (op `status`, and `huta status <p> <t>`): per slot container `docker inspect`
  (state, started, restarts, exit code, OOMKilled), its cgroup v2 files (found from its pid and
  checked by name: `memory.current/peak/max/events`, `pids.current/peak/max/events`,
  `cpu.stat` over 1 s, `cpu.max`), one health request to the live slot (`recipe._get_json`:
  no proxy, no redirect, capped, 3 s), `statvfs` of the data mount (in a child with a 5 s
  deadline: blocks and inodes, ⚠️ at the registry's `data.warn`), `last.json` of the backup,
  and established connections from the target's subnet to ports 4880..4899 (`ss`). Failure to
  read any of it never fails the status.

## Other reads for boxes (`observe.py`, `diag.py`)

All take the same `boxes` check, are bounded (20 s of scanning, 64 MiB read, the logs answer
budget), redacted, and recorded as events (`<op>-read`, `diag-start`/`diag`), never with their
content.

- **egress-log** (op `egress-log`): `journalctl -u huta-egress.service` in the window (at most
  8 days), lines `refused <p>/<t> …: <why>` and `<p>/<t> → upstream <u> unreachable`, counted
  per minute and reason. The peer address is dropped; names off the allowlist are already
  masked by the daemon.
- **traffic** (op `traffic`): the target's Caddy access logs (`<caddy_log_dir>/<host>.log` and
  rolled `<host>-*.log[.gz]` newer than the window). Only `ts`, `status`, `duration` and the
  method (from a fixed list) are read out: per-minute status classes and the 5xx list.
- **crashes** (op `crashes`): Bugsink's API (`[crashes] url`, loopback only, `Host` from
  `[crashes] host`, no proxy, no redirect, 8 MiB per answer) with the platform token
  `BUGSINK_TOKEN`. Bugsink tokens are global, which is why boxes never get one: the host reads
  only the target's (or legacy entry's) project id. Issues by `last_seen` since the window, at
  most 20; for each, the newest event's release, environment and `stacktrace_md` (4000
  characters, 80 lines). Every line passes the log gate.
- **legacy** (`[legacy.<name>]`): `huta logs <p> <name>` reads `journalctl -u <unit>`; first every
  value in `env_file` becomes a redaction needle (opened `O_NOFOLLOW`, regular, ≤ 1 MiB); if it
  can't be read nothing is shown. Nothing writes to the unit, its files or its database.
- **diag** (op `diag`): one per target at a time (`Store.acquire(<p>, "_diag-<t>")`).
  `docker run --rm --name huta-diag_<p>_<t> --network none`, the slot hardening, `--log-driver
  none`, env = registry `env` + `RELEASE_SHA`, `HUTA_PROJECT`, `HUTA_TARGET`, `HUTA_DIAG`
  (no secrets). With data, `cp -al` of `<backup dir>/<p>/<t>/current` to `.diag-<random>` in the
  same directory (hard links: a backup rotating `current` can't pull files from under the
  run), bind-mounted read-only at the data path, removed afterwards. `timeout` from
  `[[diag]]` (≤ 5 min), output ≤ 256 KiB, then the log gate. `[[diag]]` is part of
  `recipe.effective`, so adding or changing one shows in the plan.
- **Crash:** a dead huta leaves the container and the snapshot; the next diag of the target
  removes both (`docker rm -f` by name, `rm -rf` of `.diag-*`).

## A data volume's use (`datause.py`, `datafs.py`, `dataop.py`, `maint.py`; docs/PLAN-data-files.md D1–D4)

Built: the warning, the status line and the read-only `du`/`ls` (D1); `cleanable` and `huta
data rm|prune` without a tap (D2); deletes elsewhere as an approved plan with an undo copy
(D3, below); `[[maint]]`, the repo's own code on the live volume (D4, below). A one-off command
(D5) is deferred.

- **Registry.** `data.browse` (`"off"`, `"dirs"` default, `"files"`), `data.warn` (50..99,
  default 85), `data.maint` (default true: boxes may rm/prune in cleanable directories and run
  the live release's `[[maint]]`; stored only as `false`), `data.rm` (default true: boxes may
  ask for deletes outside them, each a plan; stored only as `false`), `data.maint_per_day`
  (1..100, default 12; stored only when not 12) and `data.output` (default false; stored only
  as `true`). `cfg` keeps a key in `t.data` only when it is not at its default, because
  `recipe.effective` spreads `t.data` into the plan: targets that don't set them plan exactly
  as before (goldens unchanged).
- **Warning.** A step of `huta monitor tick` (`DU.warn_tick`), with or without `[monitoring]`,
  after `M.tick` and outside its probe lock, under its own `flock` (`<state>/monitor/
  data.lock`, non-blocking: a tick still running is skipped). For each mounted data volume,
  `statvfs` in a forked child with a 5 s deadline (a frozen volume blocks it; the child is
  killed and reaped by a daemon thread). Blocks and inodes are tracked separately against
  `warn`, 95 and 99 %; a fired level re-arms when use falls 5 points below it. The fired levels
  are in `<state>/monitor/data.json`, written **before** the event `data-warn` and the send, so
  a crash can't repeat a notice. The notice is one plain Telegram message to the history chat
  and topic (`notify.send`: no buttons, sendMessage tried again only when the connection never
  opened), HTML-escaped, with the room the host disk has to grow the volume (`data.max_size`:
  `_check_room`'s rule solved for the size, capped by `data.grow_max`; "(huta data grow)", or
  "ask the operator" when the cap or `data.grow = false` is what stops it). Without Telegram,
  only the event.
- **Host-disk warning** (docs/PLAN-data-grow.md, R1). In the same step, before the volumes
  (`DU._host_disk`): `data.disks` is the state dir's filesystem and the backup dir's when it is
  another (its nearest existing parent). Per filesystem, two conditions: free < the reserve
  (`🟥 host disk <path>: … under the … reserve …; huta grows no volume until then`) and free <
  what the images may still allocate + the reserve (`⚠️ host disk <path>: … may still grow
  into …`). One message per filesystem per condition, the fired conditions in `data.json`
  under `host-disk` written before the event `host-disk` and the send; a condition re-arms when
  it cleared by 1 GiB. Never deletes or stops anything. `huta status` (host, no project) prints
  a `disk` line for each filesystem in either condition.
- **du/ls** (op `data`, actions `du` and `ls`; the host CLI's `huta data du|ls`). The project
  grant as for every op, then `browse` (the host CLI ignores it), `--depth` (default 2, at most
  3 with `"dirs"`, 4 with `"files"`), mounted, then the data lock `Store.acquire(<p>,
  "_data-<t>", wait=0)` ("a data operation of p/t is running; try again"). Mutations (rm,
  prune; D3–D4 later) take the target lock first, then this one. du passes the live release's
  cleanable directories to the walker as marks: their subtrees are summed apart at any depth
  ("in cleanable dirs (cache/, logs/): …"), and rows inside one get `[cleanable]`. A
  whole-volume du that wasn't cut stores that sum, with the list, in `<state>/monitor/
  data-cleanable.json` (own flock); the warning adds "in cleanable dirs: N GiB" from it when it
  is at most a day old, the live release still declares the same list and no rm/prune ran
  since (each removes the record). Without such a du the clause is left out: the warning never
  walks a volume itself.
- **Every datafs child** (`in_child`: the walker, the D2 deleter, the D3 manifest, copy,
  delete and undo children) sets `PR_SET_PDEATHSIG` to SIGKILL after its uid drop (a
  credential change clears it) and exits at once if its parent is already gone, so no child
  works on the volume outside the locks its parent held. A child killed at its deadline stays
  in `datafs._KILLED` until reaped.
- **The walker** (`datafs.walk`), in a forked child: closes every fd but its answer pipe
  (stdin/out/err to /dev/null), opens the mount point (`O_DIRECTORY|O_NOFOLLOW`, as root: its
  parent is root-only) and checks the fd's `st_dev` against the loop device's `st_rdev`
  (`data.volume_dev`), sets `PR_SET_DUMPABLE` 0 and `PR_SET_NO_NEW_PRIVS`, rlimits (fds,
  1 GiB of memory, cpu, no file writes, no core), then `setgroups([])`, `setresgid`,
  `setresuid` to the project uid (only when root: the tests run as a user), and
  `PR_SET_DUMPABLE` 0 again (a uid change resets it to `fs.suid_dumpable`). The asked directory
  and every directory below are opened with `openat2` (ctypes, syscall 437; `RESOLVE_BENEATH |
  RESOLVE_NO_SYMLINKS | RESOLVE_NO_MAGICLINKS | RESOLVE_NO_XDEV`; `ENOSYS` is a refusal). The
  walk is depth first with `os.scandir` on fds and `lstat` only, each directory opened when its
  turn comes (fds about the depth of the tree): fifos and devices are counted, never opened;
  symlinks are counted as themselves; `lost+found` at the top is skipped; another device is
  skipped; hard links counted once by `(dev, ino)`. Budgets: 200 000 entries and 20 s in the
  child (the answer says "AT LEAST"), 25 s in the parent (kill). The child answers JSON over
  the pipe (≤ 4 MiB). Paths from a box: ≤ 1024 bytes, components 1..255 bytes, no NUL, `.`,
  `..`, empty component or leading `/` (`datafs.check_rel`, also in `proto`).
- **Answers.** du: the 40 largest directories to the depth (allocated `st_blocks * 512`,
  apparent, file count, for the whole subtree), with `"files"` the 20 largest files; ls: up to
  500 entries of one directory, largest first (type, allocated, mtime, name). Every name passes
  `logs.gate` (the project's `log_drop`, `cfg.redact`, the target's box needles), then control,
  format and bidi characters become `\u…`. The text is at most 64 KiB. Events `data-du` /
  `data-ls`: who, entries, duration, whether cut; a refused or timed-out read gets one too, with
  only its outcome (`refused (busy)`, `(timeout)`, `(not mounted)`, …); never names.
- **No lookup on the volume outside a deadline.** `data.mounted` reads /proc/self/mountinfo
  (not `ismount`, which stats the mount), and every statvfs child closes all fds but its pipe
  first, so a child stuck on a frozen volume holds no lock of the parent (the warning's flock,
  the data lock). The warning goes through the volumes from a cursor kept in `data.json`, as
  the probe does, so slow volumes early in the list can't starve the rest of its 40 s.
- **rm/prune** (D2; op `data`, actions `rm` with `paths` (1..100) and `prune` with `dir`,
  `older_than` (`\d{1,7}[mhd]`, 1h..3650d on the host) and optional `glob` (≤ 64 characters, no
  `/`; `fnmatch.fnmatchcase` on one name), both with `dry_run`; the host CLI's `huta data
  rm|prune`). `datause.clean`: a box needs the project grant and `data.maint`; something live
  (the list comes from the **live** release's parsed `app_toml`); and every path inside a
  cleanable directory by whole components (`root_of`). A request mixing paths in and out
  refuses whole before any lock or removal ("… and the other paths are: a request can't mix
  them …"); one wholly outside raises `datause.Outside` and goes to `dataop.request` (D3,
  below; `data.rm` decides there, not `data.maint`). The operator (host CLI) may
  name any path in the volume; a path in a cleanable dir is handled the same as a box's. Then:
  mounted and the loop device; the target lock (`wait=0`: "busy: a release, backup or job of
  p/t is running; try again"), then `_data-<t>` (`wait=0`). Under both: refused while a phase
  file (`recipe._phase_file`), an import marker or a held `data.publish_lock` of the target's
  backup directory exists; the live release's list is read and every path checked **again**.
  Then a start event, the child, an end event.
- **The deleter** (`datafs.clean`), the walker's child and confinement (`_confine`, CPU limit
  from its budget; `RLIMIT_FSIZE` 0 is kept: it writes nothing). Each item is `{base, rel}`:
  `base` is a cleanable directory (or `[]`, the volume's top, for the operator), opened once
  with `openat2` from the mount fd and kept; `rel` is resolved beneath that fd, never by a path
  string from the top. rm with an empty `rel` empties the base and keeps it; otherwise the
  entry `rel` names goes (a directory recursively). prune empties below `base/rel` what is a
  regular file or symlink with an mtime older than the age (and matching the glob), then the
  directories that ended up empty; the named directory itself stays. Entries are `lstat`ed,
  directories opened with `openat2` (no symlinks, no other mount) one level at a time and
  checked to be the inode lstat saw, other devices skipped; removal is `os.unlink(name,
  dir_fd=)` / `os.rmdir(name, dir_fd=)` only. One fd per level (names are read, then the
  listing closed), at most 200 levels. `lost+found` as the first component at the volume's top
  is refused for every path, the operator's too (`datause._plan_items`, and again in the
  child), skipped when the operator prunes the top, and refused in `cleanable` by `cfg`.
  Requested paths are deduplicated and a path inside another requested one is dropped, so
  nothing is walked or counted twice.
- **Renames (a known limit).** The deleter keeps the chain of directories it opened below the
  base (parent fd, name, `(dev, ino)`). Before each `unlink`/`rmdir` it checks, top down, that
  each is still linked under its name in its parent (`fstatat`, no symlink followed); on a
  mismatch that subtree is left alone (error kind `moved`). So a directory the app renames out
  of a cleanable directory (built in `tmp/`, moved into `uploads/`) stops being emptied
  through the fd it was opened by. What remains is the instant between that check and the
  removal: the app must not move directories out of a cleanable directory. Files moved out
  are safe, since unlink is by name in its parent. The base itself (the cleanable directory,
  opened once) is not re-checked.
- **Budgets.** Per call: 500 000 removals (the entries budget counts what is removed or would
  be, not what is listed: an entry prune keeps costs only time) and 20 s for a box (it runs in
  the serial pull intake, like du) or 120 s for the operator; the parent kills at the budget
  plus 5 s. At most 1 000 000 names are listed per call (memory). A call cut by the entries
  budget has removed something; a call cut by time goes on where it was as long as walking the
  entries it keeps fits in the time. It answers counts (files, dirs), allocated bytes unlinked (a file
  with other hard links counts as unlinked, not freed), paths not found, errors by kind
  (`permission`, `symlink`, `not a directory`, `other filesystem`, `changed`, `not empty`,
  `moved`, …), the cut, and `fstatvfs` of the mount before and after. `--dry-run` counts only
  (hard links freed only when every name would go).
- **Answer, events, notice.** The text gives the counts, bytes, the free-space change, errors
  with a hint, "stopped at the budget …; run it again to go on" when cut, and "some deleted
  files are still open by a running process …" when unlinked bytes exceed the free-space gain
  by more than 2x and 64 MiB. Events `data-rm` / `data-prune`: `start` before the child, `end
  (done|cut|timeout|refused)` after with counts, bytes and duration (a timeout: "totals
  unknown; owner told"); directories named are the
  cleanable roots (through the name gate), never the paths. A dry run records one `dry run`
  event; a refusal one with its outcome only. The du figure for the warning is dropped before
  the child starts. A box run that unlinked bytes sends the owner `🧹 box dev unlinked 3.1 GiB
  in shop/prod cache/ (1 240 files, free space +3.0 GiB)` (`notify.send`; both numbers, since a
  file still open keeps its blocks); a box run the parent killed sends `🧹 box dev cleaned in
  shop/prod cache/: interrupted (timeout), totals unknown`. At most one per
  target per 10 minutes: `<state>/monitor/data-clean.json` (own flock) keeps the last send and
  the pending sums, written before the send; a run inside the window adds to the sums, and the
  next run after it or the monitor tick (`flush_notices`, in `warn_tick`) sends them folded
  (`… (1 300 files, free space +…, 3 runs)`). The operator's runs send none.
- **Crash safety (D2).** rm and prune are idempotent: whatever a crash, kill or budget cut
  leaves, the same command finishes (what is gone isn't found again; a missing path is no
  error). No backup copy (the repo declared these disposable), no phase stage, no release
  step: nothing for `reconcile` to resolve. A start event without an end event is the only
  trace of an interrupted run.

### Growing a volume with the owner's tap (`datagrow.py`; docs/PLAN-data-grow.md R2, R3)

- **Request** (op `data`, action `grow`, field `size` `\d{1,5}[mg]`; the host CLI's `huta data
  grow`, who `host`). Refused (each with an `outcome`): no data; `data.grow = false`; a bad
  size (64m..512g); a box no longer granted or reachable as it asked (`dataop.authorized`);
  the image missing or not mounted; not larger than max(image, the size that counts), or less
  than 64 MiB larger (`GROW_MIN_STEP`: ext4 grows by whole block groups); above
  `min(data.grow_max, 512g)`; then under the data lock (`wait=0`): an open (`planned`,
  unexpired, or `approved`) data-grow plan of the target (an expired one is superseded here);
  3 or more data-grow plans of the target created in 24 h (any state); the disk (`data.room`:
  free < to − what the image uses + the others' outstanding + the reserve). Then a plan of kind
  `data-grow` (`from`, `to`, `size`, `who`, `box`, `transport`, the disk figures, the use),
  event `data-grow-plan`, `tell` + `ask_owner` (✅ Grow, 30 minutes).
- **Approve** (`cli._approve_plan` → `datagrow.approve`, under the target lock after
  reconcile): the data lock (`wait=0`; busy: refused, the plan stays planned), planned →
  approved, then `apply()`: (1) unless the grow file already records ≥ `to` (the growth is
  committed), under the admission lock: the re-checks (`data.grow`, `grow_max`, the box),
  `_check_room` and (2) `data.write_grow`, **before** any image change; any failure here
  (refusal, the lock busy, an I/O error) → `failed` (`…; nothing changed`); (3)
  `data.grow_steps`, online, outside the admission lock, then `data.fs_size` must be within
  `FS_SLACK` (16 MiB) of `to`; any failure here, expected or not (an unexpected `dumpe2fs`
  output included) → `failed` (`…; the approved size … is recorded, so the next huta data
  ensure … finishes the growth`); (4) approved → applied, event `data-grow`, `notify.send`
  `💾 <p>/<t> data grown to …`, the history message edited. It runs in the approving process:
  `huta approve` on the CLI, or the Telegram press's transient approval unit
  (`huta-approve-<id>`, `RuntimeMaxSec` 45 minutes for a data-grow plan, since resize2fs may
  take 30). No phase: the site keeps running and no step leaves a state the release flow must
  know about.
- **Admission lock** (`data.admission`, `<state>/locks/_host--_admission.lock`, host-wide,
  waits up to 120 s): held from a room check until the commitment it admitted is durable, so
  two admissions on one disk can't both pass the check: an approved growth until its grow file
  is written; `ensure` (a release, `huta data ensure`) until the image is made or truncated to
  its size; a snapshot prepare until its scratch image is made. Lock order: the target lock,
  then the data lock, then the admission lock; never held across `losetup` or `resize2fs`.
  `data.room` counts each volume's commitment as max(its image size, its grow file) minus what
  it has allocated, so a growth recorded but not yet truncated is counted too (the registry's
  size is not: until `ensure` admits it, it isn't committed).
- **Recovery.** An approved data-grow row whose process is gone is never finished inline (a
  resize2fs may outlast the monitor tick's budget): `reconcile`'s generic approved-plan loop
  (it holds the target lock) and the monitor tick's `datagrow.sweep` (target lock `wait=0`, so
  an approval or recovery still running is left alone; an approved row of a target gone from
  the registry fails) call `datagrow.settle_approved`, which starts the transient unit
  `huta-datagrow_<p>_<t>` (`huta data run-op <id>` → `datagrow.run_unit`, `RuntimeMaxSec`
  50 minutes: 10 for the lock waits, 2 for the admission lock, 30 for resize2fs, 8 of margin;
  one per target: systemd refuses a second while it runs, and the next tick tries again). The
  unit waits for the target lock and then the data lock under one 10-minute deadline, and if the
  plan is still approved runs `apply()` again, which is idempotent (the grow file skips the
  re-checks, each grow step looks at what is there), marked `(finished after an
  interruption)`. A unit that dies leaves the row approved for the next tick. The sweep also
  supersedes planned rows past 30 minutes. `tests/test_crash.py` `DataGrowCrash` kills an
  approval after each step (approved, grow file, truncate, `losetup -c`, `resize2fs`, applied)
  and checks the sweep's and reconcile's recovery unit each finish it, and kills the recovery
  unit after each of its own steps.
- **Views.** `huta data runs` ends with the target's 10 newest grow plans and their outcome
  events; `huta data status` says `12g (grown by plan <id> on <date>; the registry says 2g)`.
- **In a release** (R3): `cli.data_grow_line`, called by `plan_release` when the release mounts
  data and the image exists: if the size that counts is larger than the image, `_check_room`
  now (a refusal refuses the plan with ensure's message) and the change line `💾 data volume
  grows A → B (cannot be shrunk later)`. Only in `changes` (so the plan is `infra`), never in
  `effective`: goldens unchanged.

### Deletes outside cleanable (`dataop.py`, D3)

- **Request** (`dataop.request`, a box only; the operator's host `rm|prune` still deletes
  anywhere at once). Needs `data.rm`, `[backup]` on the host ("nowhere to copy the files aside;
  ask the operator"), something live, the mounted loop volume; takes `_data-<t>` (`wait=0`)
  only, since nothing on the volume changes. Refused while a phase file or an import marker
  exists, and while another data-rm plan of the target is `planned` (unexpired: an expired one
  is superseded first) or `approved` ("a delete plan of p/t is open: <id> …"). The paths are
  deduplicated (`_plan_items` with the host's rules) and walked by `datafs.manifest` in the
  confined child (project uid, openat2, lstat only, 20 s): rm lists the named entry (a
  directory recursively), prune the files and symlinks below `DIR` older than the age and
  matching the glob; a directory is listed after its content, and only when everything in it
  is listed (a fifo, socket or device is never listed, so it keeps its directory). Each entry:
  exact path (names as bytes via surrogateescape, JSON `ensure_ascii`), type, dev, ino, size,
  mtime_ns, blocks, mode. More than 20 000 entries, or past 20 s, is refused ("narrow it").
  `--dry-run` answers the counts and makes no plan. Free space in the backup directory below
  the copy's bytes + 5 % + 256 MiB refuses too. Then `<state>/dataops/<id>/manifest.json`
  (`O_EXCL`, 0600, fsync, directory fsync; the id is drawn first) and a plan of kind `data-rm`
  holding its sha256, counts, allocated and apparent bytes, the three largest paths (name
  gate), the box, the live release id, the request (paths, older_than, glob) and the Telegram
  lines. Event `data-rm-plan` (counts and hash, never names); `tell` + `ask_owner`.
- **Telegram.** `PLAN_TITLE` `🗑 DATA DELETE`; the ⚠️ line first (`render_plan` puts ⚠️ lines
  first): counts, bytes, the three largest (cut to 40 characters), the manifest's hash12, "the
  site stops for the delete; the files are copied aside first (undo: huta data undo <id>)";
  then who asked and the request, and the 10 largest paths, each through `datause.Namer` (log
  gate, then `\u` escapes) and HTML-escaped by `render_plan`. Button `✅ Delete (copied aside
  first)`; 30-minute expiry as any plan; approved shows "🔄 approved: the site is stopped,
  copying aside and deleting…".
- **Approve** (`cli._approve_plan` → `dataop.approve`, under the target lock after its
  reconcile): the same live release, `data.rm`, the box still authorized over the transport the
  plan recorded (`dataop.authorized`, as `snapdeliver._authorized`: in `project.boxes`; pull:
  the configured container; push: its `authorized_keys` and registry login still there; the
  request and the unit check it too), `[backup]`,
  the manifest file's sha256. A miss supersedes the plan and removes its files. Then planned →
  approved, the run-lock file is created, and `_start_unit` runs `systemd-run
  --unit=huta-dataop_<p>_<t> --collect --property=RuntimeMaxSec=<30 min job wait + 2 h copy +
  30 min delete + 10 min> --property=ExecStopPost=-huta data run-op <id> --finish huta data
  run-op <id>` (the fixed name also stops a second unit for the target). Approve waits up to 30
  s until the unit holds the plan's **run lock** (`<state>/dataops/<id>/run.lock`, flock); a
  unit that doesn't start, or holds no lock in time, fails the plan ("the delete did not start
  …; nothing was deleted"). So neither the press unit's 20 minutes nor the pull intake waits
  for the work.
- **The unit** (`dataop.run_op`): the run lock first (kept to the end), then the target lock
  (waits up to 30 min for a job, backup or release; else failed, nothing deleted), then
  `_data-<t>` (5 min). Re-checks (plan still approved, no phase, no import marker, the plan's
  re-check, the manifest hash, mounted, a free publish lock within 10 min); a miss fails the
  plan with nothing changed. Then event `data-op-start` and the phase `data-op` (op `rm`, rid,
  step), stepped through: `stopping` → every running container of the target stopped
  (`stop_container`, so the restart policy is `no` meanwhile) and no job running → `stopped`
  (with the ids) → the room check → `<backup dir>/<p>/<t>/undo/<id>/files/` made (parents
  root 0700, `files/` the project's) → `copying` → `datafs.copy_aside` → `copied.json` (the
  copied entry indexes, `O_EXCL`, fsync) and event `data-op-copied` → `copied` → `deleting` →
  `datafs.delete_exact` → `deleted` (with the counts) and event `data-op-deleted` → the stopped
  containers started (`start_container`) unless the stopped marker exists (`huta stop`: left
  stopped), `/healthz` checked (a miss only adds a note) → `started` → plan approved → applied
  ("deleted N files and M directories (… unlinked, free space …); K changed and skipped, J
  missing; undo: huta data undo <id> (until …)"), phase cleared, event `data-op-end`, `tell`.
  Any exception settles the recorded phase (`settle`, with the error as the reason) and runs
  `reconcile`, which starts the routed slot, unless a child killed at its deadline hasn't
  ended (`datafs.children_gone`, 60 s): then the outcome is recorded, a `needs-start` flag is
  left, and the unit's `ExecStopPost` (after systemd killed the unit's whole cgroup) starts it.
- **Copy and delete, in the confined child.** `_confine(other=…)` opens the undo tree's
  `files/` as root before the uid drop and keeps it as a second fd; its parents are root-only,
  so the child reaches it only through that fd, and creates in it as the project's uid
  (`write=True` lifts `RLIMIT_FSIZE` for the copy and the undo only). The undo directories are
  fsynced from `files/` up to the backup root when they are made, before the phase reaches
  `deleting`, so a power loss can't leave the originals gone and the copies unreachable. We chose this over
  copying as root: root never opens a name the app made, the copies are exactly what the app's
  user can read, and they belong to that user for the undo. `copy_aside`: per file or symlink,
  the parent opened with `openat2` from the mount fd, `lstat` compared with the manifest (type,
  dev, ino; size and mtime_ns), a file opened `O_RDONLY|O_NOFOLLOW|O_NONBLOCK` and `fstat`
  compared again, copied into `O_CREAT|O_EXCL|O_NOFOLLOW` (0600) with its mtime, fsynced, and
  compared once more after the copy (changed: the copy is removed, the entry is neither copied
  nor deleted); a symlink is copied as a link. Every directory written is fsynced. Returns the
  copied indexes. `delete_exact`: only copied entries, files and symlinks first, then
  directories in manifest order; for each, the copy's presence in the undo tree (same type, a
  file's size) is checked, the parents opened one name at a time on D2's `_Clean` chain, the
  entry `lstat`ed and compared, the chain checked still linked (`linked()`), then
  `unlink`/`rmdir` by dir fd; a directory goes only if it is the same inode and empty. With
  the writers stopped nothing can change between the check and the unlink, except the same
  inode rewritten with the same size and mtime (documented).
- **Settling** (`dataop.settle`, from `reconcile` on phase stage `data-op`, a `KNOWN_STAGES`
  entry, and from the unit's own error path): never resumed. op `undo`: the phase is cleared
  and an event says to run the undo again. op `rm`, plan approved: step `deleted`/`started`
  (counts recorded) → applied ("… (finished by reconcile)"); a step before `deleting` → the
  undo copy removed, then failed "interrupted before anything was deleted"; `deleting` →
  needs-human "interrupted after deleting started; the undo copy holds every matched file
  (huta data undo <id>)". A plan no longer approved: only the phase is cleared. Reconcile then
  starts the routed slot as after any interruption (unless the stopped marker). Reconcile's
  generic approved-plan loop leaves an approved data-rm plan alone while its run lock is held
  (its unit waits for the target lock) and otherwise fails it ("interrupted before anything was
  deleted (reconcile)"; there is no phase, so nothing changed). The unit's `ExecStopPost`
  (`run-op <id> --finish`) reconciles the target when the unit ended with the plan approved or
  its phase recorded (killed by `RuntimeMaxSec`, a crash).
- **Undo** (`huta data undo <id>`, host only; plan `applied` or `needs-human`; the undo copy
  and the manifest with its hash): target lock (`wait=300`), `_data-<t>` (`wait=0`), no phase
  or import marker; event `data-undo` start; phase `data-op` op `undo`; every container
  stopped; `datafs.put_back` in the confined child as the project's uid, the undo tree as the
  second fd: for each copied entry, missing parent directories made (with the manifest's mode),
  a name that exists is skipped (`exists`), a file written with no name (`O_TMPFILE`; where
  the filesystem lacks it, a random `.huta-undo-<24 hex>` name created `O_EXCL` and unlinked
  only if it is still that inode) with its mode (no setuid or setgid) and mtime, fsynced, then
  `linkat` to its name (never replaces; through `/proc/self/fd` for `O_TMPFILE`). No name the
  app could have made is ever unlinked. A symlink is made with `symlinkat`; then the
  manifest's missing directories; a directory that can't be made again (a file in the way) is
  a skipped path like a file. The containers start again, the phase is cleared, event
  `data-undo` end with the skipped counts by kind; the CLI prints the counts and each skipped
  path (first 1 000). Idempotent. If its child was killed at the deadline and hasn't ended
  (`datafs.children_gone`, 60 s), the undo leaves the writers stopped and its phase recorded,
  and says to run `huta reconcile` once it has.
- **Runs and the sweep.** `huta data runs` (op `data` action `runs`, and the host CLI): the
  target's 20 newest data-rm plans with state, box, request, counts, the outcome event's
  message and the undo copy's date, then its 20 newest `data-rm`/`data-prune` events. The
  monitor tick's `dataop.sweep` (after the data warning): a planned plan past 30 minutes is
  superseded; the manifest directory and undo copy of a rejected, superseded or failed plan
  are removed, and of an applied or needs-human one 7 days after its outcome (event
  `data-undo`). It takes the target and data locks without waiting and skips a busy target.
- **Crash tests.** `tests/test_crash.py` `DataDeleteCrash` kills the unit after every step
  (each phase record, each container stopped and started, the undo directory, each copy,
  `copied.json`, each unlink, the outcome, the phase cleared) and checks after `reconcile`
  (twice): the plan is not approved, no phase, the routed slot runs with its restart policy,
  no file is gone from the volume without its undo copy, a failed plan deleted nothing and kept
  no copy, an applied one deleted everything; then `huta data undo` gives every file back. It
  kills `huta data undo` after each of its steps too, and a second undo completes it.

### `[[maint]]` on the live volume (`maint.py`, D4)

- **Requests.** Op `maint` {project, target, optional `maint` (a name: run it) or `run` (8 hex:
  that run's outcome), not both}; without either, the list. Its own op rather than a `data`
  action: it is a command of the release (like `diag`), not an operation on paths, and an
  older host refuses an unknown op cleanly. The host CLI: `huta maint <p> <t> [NAME]`, `huta
  data result <id>`. `maint.request` (box or operator): `t.data`; for a box `data.maint` and
  `dataop.authorized` (the box and its transport); `[backup]` ("nowhere to pin a recovery
  point …"); something live with that entry; the mounted loop volume. Then the target lock and
  `_data-<t>`, both `wait=0` ("busy …; try again"), and under them `_idle`: no phase file, no
  import marker, a free publish lock, no approved `data-rm` or `maint` plan of the target.
  `datafs.statvfs` (5 s child): above 98 % of blocks, refused unless the entry's room (bytes,
  or 5 % of the volume) is at most the free space; above 98 % of the inodes, refused unless
  room is 0. The run's row is a `plans` row of kind
  `maint`, **born approved** (it needs no tap: the release's tap approved the command), its plan
  JSON the entry, the live release id and sha, box, transport, who and the use before. It is
  counted and inserted in one `BEGIN IMMEDIATE` transaction against `data.maint_per_day` (rows
  of the last 24 h, any state; the operator is not capped), so two requests can't both take
  the last run. Event `maint-run`. The locks are released, `<state>/maint/<id>/` and its
  `run.lock` file are made, and the unit is started as D3's (`systemd-run
  --unit=huta-dataop_<p>_<t> --collect --property=RuntimeMaxSec=<30 min + 5 min + 2 h copy +
  timeout + 15 min> --property=ExecStopPost=-huta data run-op <id> --finish huta data run-op
  <id>`: the same unit name, so a delete's unit and a maint's never run at once). The request
  waits up to 30 s until the unit has taken the run: its run lock held, its durable ack
  `<state>/maint/<id>/started` (written right after it takes the lock, so a fast run that
  already let go counts), or an outcome recorded; else the run is failed ("did not start …; nothing ran")
  and the refusal says so. The answer is immediate, with the run id. A refusal before the row
  is an event `maint-refused` with its reason.
- **The unit** (`dataop.run_op` → `maint.run_unit` by the row's kind): the run lock, the target
  lock (30 min), `_data-<t>` (5 min); else failed, nothing ran. Re-checks: still approved; no
  phase, no import marker; the same live release; the entry equal to the one recorded; for a
  box, `data.maint` and `dataop.authorized`; `[backup]`; mounted; a free publish lock within
  10 min; `recipe.check_image` of the component's image. A miss fails the run. Then event
  `maint-start` and the phase `data-op` (op `maint`, rid, step): `stopping` →
  `dataop._stop_all` (every running container, restart policy `no`; no job running) →
  `stopped` → `copying` → `data.copy_consistent(quiet=True, checksum=True)` (one rsync pass
  with `--checksum` into a new backup generation, no fsfreeze: the writers are stopped; the
  checksum keeps `--link-dest` from linking a file changed in place with the same size and
  mtime; the regular backup path is unchanged) and `data.pin_copy(<id>)` (hard links into
  `pins/<id>`) → a `restore_points` row (id = the run id, kind `maint`, the live release,
  path, fingerprint, the data's schema, `kept`) and event `restore-point` → `pinned`. A
  failing copy or pin is a failure before the command (failed, nothing ran; the pin dropped).
  Then any leftover `huta-maint_<p>_<t>` is killed, removed and confirmed absent → `running` →
  the container: `docker run --rm --name huta-maint_<p>_<t> --network none --user <uid>:<uid>
  --read-only --cap-drop ALL --security-opt no-new-privileges:true --memory/--cpus/--pids-limit
  (the target's, or the component's with several) --tmpfs /tmp:… --pull never --log-driver none
  --no-healthcheck --label run.huta.project=… --label run.huta.target=… --label run.huta.maint=<name> --mount
  type=bind,source=<the mount point>,target=<the component's data path> --env NAME…
  --entrypoint <cmd[0]> <image id> <cmd[1:]…>`, the values (`t.env`, `RELEASE_SHA`,
  `HUTA_PROJECT`, `HUTA_TARGET`, `HUTA_MAINT`; no secrets, no job secrets, no box env, no
  monitoring variables) in docker's own environment. It is attached; stdout+stderr are read
  in a thread, the first 256 KiB kept and the rest drained. The labels don't carry
  `run.huta.slot` or the compose project, so `slot_members` never counts it. When the client
  ends, the container's own end is confirmed first (`confirm_end`: gone by name and by its
  labels within 30 s, or listed as not running and then removed; a docker error is not gone);
  a client exit below 0 (a signal) or 125 (docker's own) or an unconfirmed end kills and
  removes the container and takes the needs-human path below, never `exited`. Then:
  `statvfs` again, `exited` with `{exit, seconds, free}` (the exit is recorded before anything
  else), the output through `logs.gate` (`log_drop`, `cfg.redact`, the target's box needles)
  into `<state>/maint/<id>/output.txt` (`O_EXCL`, 0600, fsync), the stopped containers started
  unless the stopped marker exists (`dataop._start`, `/healthz` checked, a miss is a note) →
  `started` → applied ("exit N after S s, free space ±X; output N lines kept 24 h (huta data
  result <id>); undo: huta data undo <id> (until …)"), event `maint-end`, the phase cleared, a
  plain notice (`notify.send`, HTML-escaped). On its timeout: `docker kill`, the client
  reaped, the container killed, removed and confirmed absent (three tries), the output stored,
  then `_needs_human`: the stopped marker `stopped after maint <id> (needs-human)` written
  **first** (so `reconcile` never starts the target) unless the operator's own marker (`huta
  stop`, a restore) is there, which is kept: the stop stays the operator's, the run needs-human with both ways on in
  its message (`huta start <p> <t>`, `huta data undo <id>`), event `maint-end`, the phase
  cleared only if the container is gone (else kept with step `running`, so every reconcile
  tries again and refuses with needs-human until it is), and a `⚠️ 🛠 maint …` notice. Any
  exception settles the recorded phase (`maint.settle` with the error) and runs `reconcile`.
- **Settling** (`maint.settle`, through `dataop.settle` for op `maint`/`maint-undo`, from
  `reconcile` and the unit's error path): a maint is never run again. Run no longer approved:
  at step `running` the container must be confirmed gone (else `RecipeError`, phase kept);
  the phase is cleared. Approved: step `exited`/`started` with counts, and the maint container confirmed absent
  again → applied ("… (finished by reconcile)"); with a maint container there, it is killed
  and the run is needs-human; `running` → the container killed and removed, needs-human as above (the
  target stays stopped); before → the pin dropped (`restore_points` → `dropped`), failed
  ("interrupted before the maint command ran; nothing ran"), the phase cleared, and the routed
  slot starts below. Reconcile's approved-plan loop leaves an approved maint row alone while
  its run lock is held, else fails it (`maint.settle_approved`). `--finish` reconciles when the
  phase is the run's or the row is still approved.
- **Result** (`maint.result_text`): the row (same project and target, kind maint), its state
  and outcome message; the output (escaped) for the operator always and for a box only with
  `data.output`; else "kept on the host only …". `huta maint` (list): the live release's
  entries (argv, timeout, room, component), the grant, the day's count against the cap, the
  output setting, the 10 newest runs. `huta data runs` appends the 20 newest runs.
- **Undo** (`huta data undo <id>` for a maint row, `maint.undo`; applied or needs-human, its
  restore point `kept`): target lock (`wait=300`), `_data-<t>` (`wait=0`), no phase or import
  marker, the maint container confirmed absent. Event `maint-undo` start; phase `data-op` op
  `maint-undo` step `stopping`; the stopped marker `stopped for maint undo <id>` written (unless
  the operator's own marker is there); every container stopped; step `restoring`;
  `data.restore_pin(checksum=True)` (rsync `--delete --checksum` of the pin onto the volume
  after its fingerprint is checked, so content decides, not size and mtime); step `restored`;
  event end; the undo's (or the run's needs-human) marker removed unless it is the operator's;
  the phase cleared; `reconcile` starts the routed slot (not when the operator had stopped the
  target). Settling an interrupted undo: at `restoring` the marker stays (a half-restored volume
  never serves; run the undo again); at `restored` the undo's marker is removed and the site
  starts (the volume is complete); before `restoring`, the marker is removed (nothing was
  restored). Idempotent.
- **Sweep** (`maint.sweep`, the monitor tick after `dataop.sweep`): an approved run older than
  10 minutes whose run lock is free and that has no phase is failed; `output.txt` goes 24 h
  after the outcome; the pin (`data.drop_pin`), its row (`dropped`) and `<state>/maint/<id>/`
  7 days after (event `maint-undo`), under the target and data locks without waiting.
  `recipe.prune_restore_points` skips kind `maint`, so these never push a release's restore
  point out, and `huta restore` (which looks for kind `data`/`postgres`) never offers them.
- **Crash tests.** `tests/test_crash.py` `MaintCrash` kills the unit after every step (each
  phase record, the container stopped and started, the copy, the pin, its row, the container
  started, its write, its exit, `output.txt`, the outcome, the phase cleared) and checks after
  `reconcile` (twice): the run is not approved, no phase, the maint container is gone, a
  recovery point existed before the container started, the target is stopped only when the
  run is needs-human (with its marker), a failed run changed nothing, an applied one ran; then
  `huta data undo` gives the data back as it was and the site runs. `MaintTimeoutCrash` does
  the same for a command that times out; `MaintUndoCrash` kills the undo after each step and
  checks the site never serves a volume whose restore had begun, and that a second undo
  completes it. Every one also checks that no app container started while a maint container
  existed.

## Monitoring (`monitor.py`)

Built so far (docs/PLAN-monitoring.md milestones 1, 2, 4, 5 and 6): the remote resources, the
variables they give containers, the probe, the watch window, the ↩️ button and the interface
for unattended releases (`ready`, `blocks`, `--ack`). Job checks (milestone 3) are *planned*.

- `ensure` makes what a target's `monitor` grants, once, and finds it again by name
  (`<prefix>_<project>_<target>`): a Bugsink project and its DSN (`errors`; `crashes = <id>`
  adopts that project instead), a Matomo site for `https://<host>` (`analytics`; `matomo = <id>`
  adopts), a healthchecks check fed by the uptime probe (`uptime`; the probe is planned).
- It runs at planning time for `errors` and `analytics` (the kinds that will change the
  container), and for everything with `huta monitor ensure`. One ensure on the host at a time
  (`<state_dir>/monitor-ensure.lock`, outside `locks/`), 30 s for all its calls.
- Calls: no proxy, no redirect, 8 MiB, and 10 s each for the whole exchange (connect,
  headers, body: the request runs in a thread that is abandoned at the deadline, since socket
  timeouts only bound each wait). Answers are checked: ids by regex, exactly one remote
  resource per name (two is `ambiguous`, nothing is guessed; a listing with an entry or a page
  link huta can't read is refused rather than taken as "not there", so it never leads to a
  create), the DSN must be `https://<32 hex>@<dsn_host>/<project id>`. healthchecks' returned
  ping URL is never used; huta builds ping URLs from `ping` and the checked id. Matomo calls are
  POST with the token in the body and `X-Forwarded-Proto: https` (Matomo with `force_ssl`
  redirects plain loopback calls otherwise).
- A failure is an event `monitor-fail` (kind and a short reason) and never fails a release.
- **Variables** (`runtime.environment`, via `monitor.env_for`): only when `app.toml` asks
  (`[monitor] env = ["sentry", "matomo"]`) and the registry grants (`monitor.errors`,
  `monitor.analytics`): `SENTRY_DSN` (the DSN secret), `SENTRY_RELEASE` (the sha),
  `SENTRY_ENVIRONMENT` (the target), `MATOMO_SITE_ID` (`matomo = <id>`, else the site ensure
  made, kept in `<state_dir>/monitor/<p>--<t>.json` since the environment is built without the
  store). A name the registry sets wins. The public component gets them, other components only
  with `monitor_env = true`, jobs as their component; migrations and diag never. A value that
  doesn't exist yet is left out. They follow the state at the time a compose file is written
  (a release, a revert, `huta start`), so a DSN made by `huta monitor ensure` appears in a live
  slot only when its compose is next written.
- `effective` gains `monitor` (kinds, the variable names, what is missing and why, the egress
  added) only for targets with `monitor`; the plan says it as a `📈 monitoring:` line.
- **Probe** (`huta monitor tick`, `huta-monitor.timer` every minute; nothing without
  `[monitoring]`): one tick at a time (`<state_dir>/monitor.lock`), no target lock, 45 s for all
  of it, targets in turn so a slow one can't starve the rest. For each target with
  `monitor.uptime` and a live release: one GET of `https://<host><health>` per host, all hosts
  at once, 5 s, at most 64 KiB, passing only with `ok: true` and the live sha. Every call
  (probe, ping, making a check) gets only the time left in the tick, with 2 s kept for writing
  its state; the self check is made under ensure's lock, as every capability is. Skipped while a phase file or the stop marker
  exists, and dropped if the live release, its episode or those changed during the request (a
  held target lock alone isn't a reason: a backup holds it for hours while the site serves).
  The last 60 samples go to `<state_dir>/monitor/<p>--<t>.probe.json`; a change between ok and
  failing is an event (`probe-down`, `probe-up`). With `[monitoring.healthchecks]` each result
  is also pinged to the target's uptime check (made by the tick if missing, at most hourly), and
  with `self = true` huta pings its own check every tick.
- `recipe.public_check` (after a switch) now also requires `ok: true`, as the slot check does.
- **Watch window** (`watch.py`; targets with `watch`): a row in `watches` per serving episode
  (release id, `live.since`). `cmd_approve` opens it when the outcome is live, after its other
  steps; the tick opens one for a live episode that has none (as `unknown` if its window is
  already over: nobody looked). Opening takes the local baseline in the same write: zero for
  containers the release made (any restart or OOM kill of them counts), what an older container
  shows for one from before. Sources come from what the release got (its plan's
  `effective.monitor`), not from today's files. The tick
  evaluates open rows after the probes, within its deadline: `local` (the live slot's
  containers: restarts, OOM kills, stopped), `probe` (three failed samples of the episode in a
  row, each within 150 s), `errors` (Bugsink issues first seen since the switch; events since
  against the window before, per issue, at most 20 issues and 500 events), `checks` (the uptime
  check's flips, with healthchecks). A signal makes the row `degraded` at once; at the window's
  end it is `ok` if every source answered in each third of the window, else `unknown`. One
  transaction writes state, signals and events, only if the live episode and slot are the ones
  looked at and no release of the target is approved or running; a look during which the episode
  changed or a release started is dropped. Evidence that is incomplete (Docker or an OOM counter
  not readable, a capped Bugsink count, an answer huta can't read) leaves that source without an
  answer for the tick. Rows of an episode no longer live
  are `closed` by the tick, by approval and by every `reconcile`; `huta stop` closes the live
  one. The history message shows the watch line; `degraded` and `unknown` also send a reply
  (retried until sent, so possibly twice; a missing history message is sent first; random order,
  10 a tick, each Telegram call bounded by the tick's time; given up after 24 h with an event); `watch.on_degraded` records `action = notified`
  (the seam for automatic rollback). `huta status` and the box `status` op end with the line.
- **↩️ Roll back** (with Telegram buttons on): while a watch is open and for `button_ttl` (2 h)
  after its window, the live release's history message carries `↩️ Roll back`, if there is a
  release to go back to and the live one isn't itself a rollback. Every history edit posts a
  fresh token (an edit without `reply_markup` would take the keyboard off); its SHA-256, the
  release it rolls back to (the one `huta rollback` would pick, fixed now) and the message go on
  the watch row before the keyboard is posted. `notify.take_press` checks owner and chat before
  touching the database, then (`watch.take_button`, one transaction) spends the button whatever
  the outcome and marks the row `pressed` only on its own message, in time, not spent before.
  `cmd_press` starts `huta rollback <p> <t> --press <release>` as a transient unit
  (`cli.rollback_unit_argv`; a ✅ press starts `huta approve <id> --via telegram` the same way,
  `cli.approve_unit_argv`). Both are plain services, so `systemd-run` returns at once and the
  press is answered. Only a data-grow plan's unit is bounded (`RuntimeMaxSec` 45 min,
  `approve_minutes`; its apply is idempotent and a recovery unit finishes it). A release's and
  a rollback's units are not killed on a timer: their steps carry their own timeouts (a data
  copy may take hours), and a release killed while its old slot is stopped would leave the
  site down until `reconcile`. (`TimeoutStartSec`, used before, never bounded these simple
  services either.) The rollback unit, under
  the target and secrets locks refuses unless that episode is still live and the fixed release
  is still retired with its images on the host, else plans the rollback of exactly that release
  and records `action = rollback-planned:<id>`. Then the plan's message is posted, and the plan
  approved at once (`cmd_approve`, "approved with ↩️ in Telegram"; it gets ✅ / ❌ only if that
  approval refuses without deciding it) only if it is one-tap clean
  (`watch.one_tap_clean`: no one-writer data, no database, code-only, no migration, staged
  secret or external publishing, the commit comparison known); otherwise it waits for its
  buttons. A refusal (`action = refused: <why>`) replies with the reason and the
  `huta rollback` / `huta restore` lines. A press spends the episode's button; `huta rollback`
  never picks a release that ↩️ rolled away from, and a press needs its own `--ack` (an older
  ack of the verdict doesn't cover it). The unit takes the spent keyboard off; the tick does it
  for any button no longer due or spent (the hash goes first, the keyboard edit is retried until
  Telegram takes it). Crash: the unit dead before planning leaves the press spent and nothing
  changed; after planning, a plan waiting for approval (30 min, `huta approve` on the host; its
  Telegram message and buttons only if the unit got that far); during the approval, a release
  like any other. A unit that dies is a failed systemd unit (host alerting sees it), the row
  stays `pressed` or planned, `huta watch` says so, and `blocks` holds unattended releases until
  `--ack`. Known limit as for the approval buttons: the relay is
  trusted with the presser's id; one-tap only for clean plans bounds a forged press to rolling
  code back one release.
- **Interface for unattended releases** (plan 3): `monitor.ready` (every source the watch needs
  is configured and made: `[crashes]` url and the Bugsink project for errors, and the live
  release got the DSN); `watch.blocks` (a watch still
  open, a live episode of a watched target with no row, or any `degraded` / `unknown` verdict
  or ↩️ press not acknowledged; a newer `ok` doesn't clear an older failure);
  `sudo huta watch <release> --ack` acknowledges (root on the host only, recorded with who and
  when). Reasons carry their kind (`new-issues`, `event-rate`, `check`, `probe`, `local`).
- **Egress:** `<dsn_host>:443` is added only for a release that gets `SENTRY_DSN` (the repo
  asks, the registry grants `errors`, the DSN exists): `runtime.egress_for` for its env and
  compose (proxy variables, the egress host), and in the egress policy only while such a
  release of the target is live (or named by the live pointer), approved or running
  (`egress.monitor_grants`, read-only on
  `huta.db`), resynced after every approval's outcome and every `reconcile` of such a target,
  so a grant goes when the release that needed it does. `Target.egress_allow` stays the
  registry's own list.
- The DSN is listed in the plan's `secret_versions`, so approval refuses a plan whose DSN
  changed since; `ensure` writes it under the project's secrets lock.
- Order and crashes: remote create → capability (check ids) → `monitors` row → DSN secret. A
  crash after a create is healed by the next `find` (same name); a row whose DSN secret is
  missing is repaired from the project id. A check is looked up by name before the upsert;
  only one that doesn't exist yet is created with `channels` (healthchecks gives API-made checks
  no channels otherwise), so a create whose answer was lost never overwrites channels the
  operator changed since. Any error in ensure, including its lock file or recording the event,
  stays inside it.

## Snapshots (`snapshot.py`)

Data snapshots for dev boxes (docs/PLAN-snapshot.md). Built (milestones S0-S3): the records
and their recovery, the contract, preparing a snapshot of a data volume, the owner's approval
and delivery to a box on the **pull** transport. *Planned:* delivery over push (the answer
stream, op `snapshot-get`; S4) and Postgres targets (a scratch server; S5).

- `snapshots` table (database version 5): one row per request, states `preparing → ready →
  approved → delivered → deleted`, or `failed` / `rejected` / `expired` / `needs-human`. At most
  one open (`preparing`, `ready`, `approved`) per target, held by a partial unique index and
  checked with the per-day count in the insert's transaction. A snapshot's plan takes the
  snapshot's id (`Store.new_id` checks releases, plans and snapshots; `new_plan(pid=…)`);
  `Store.snapshot_transition` moves the row only along the allowed steps, sets its fields,
  moves the plan with it if asked and writes the event, in one transaction.
- Fixed names per id: work directory `<state_dir>/snapshots/<p>/<t>/<id>/`, input links
  `<backup dir>/<p>/<t>/snaps/<id>` (never `pins/`), outbox `<outbox>/snapshots/<id>/`,
  containers `huta-snap-<id>[-check|-pg]`, unit `huta-snapshot-<id>`. Lock `_snapshot-<t>` in
  `locks/` (so `install.sh` sees it), never the target lock.
- `huta snapshot sweep` (`huta-snapshot.timer`, hourly; also best effort for the target at the
  end of every `reconcile` that has snapshot rows, never failing it): per target whose snapshot
  lock is free, a `preparing` row whose unit is gone and is older than the start budget fails;
  a `ready` row past 30 minutes expires with its plan; a terminal row, or a delivered one past
  its deadline, loses its files and becomes `deleted`; leftovers no row owns are removed.
  Removal is in order (containers, verified gone; the scratch mount, never lazily; its loop
  device; the work directory; the input links; the outbox copy) and strict (fixed parent, a
  name of the id's shape, never a symlink, `--one-file-system`); one that can't finish keeps
  the record as `needs-human` with an event and is retried by every sweep.
- Host commands: `huta snapshot list [--all] [project [target]]`, `show <id>` (with the
  refusal's detail and the command's output, root only), `rm <id>` (an open snapshot is
  rejected with its plan, a running prepare stopped, then its files go), `sweep`,
  `prepare <project> <target> <name>` (or `--id <id>`, what a box's request will run), and
  `export <id> --out FILE|-` (the operator's own copy of a ready artifact, hash re-checked from
  the fd it sends, written to a new 0600 file opened with no symlink anywhere on its path; a
  bypass of the owner's tap like `huta data export`, recorded).
- **Prepare** (`snapprep.py`, data volumes): under the target's snapshot lock and one host-wide
  prepare lock, never the target lock. The live release's definition and image
  (`recipe.check_image`); a fresh needle set for the project (its live and all retired secret
  files, the host's own tokens, the canaries; never staged or temporary files; a missing,
  short or non-ASCII canary fails closed); the current backup generation hard-linked to `snaps/<id>` under
  the publish lock (refused past `max_age`); a room check (`data.room` of the work dir's
  filesystem: volumes and other scratch images on it, this scratch and its packed copy, the
  host's reserve); a
  sparse ext4 image of `scratch` bytes mounted `loop,nodev,nosuid,noexec` at `<work>/mnt`, with
  `mnt/out` (project uid, 0700) bound as `/snapshot`. Sanitize, then the repo's `check` with
  `/snapshot` read-only, each as `docker run` with the diag hardening (`--network none`, no
  secrets, the component's limits and env, the copy read-only at its data path), output
  (256 KiB) through the needle set and the log gate into a root-only `output.log`. Every
  container removed and verified gone, then the frozen tree: walked with directory fds, never
  following a link (regular files with one link and directories only, one filesystem, names
  `[A-Za-z0-9._-]` not starting with `-`, depth 16, 100 000 entries, paths 1024, a logical-size
  cap of `scratch` so sparse files can't make root read zeros); every name and byte scanned
  for the needles in 1 MiB chunks with an overlap; huta's own tar (sorted, 0:0, fixed modes and
  mtime, GNU format, gzip mtime 0), capped at `max` while it is written, fsynced, renamed,
  directory fsynced; scratch and input removed; then `ready` with size, sha256, file count,
  the needle sources' fingerprint and the source (copy time, release, sha, image). A refusal
  is a code (`sanitize-failed`, `check-failed`, `timeout`, `shape`, `too-big`, `secret-found`,
  `secrets-unreadable`, `no-backup`, `too-old`, `no-room`, `error`); its detail (file names,
  which secret) goes to a host event with no release id and to `huta snapshot show`, never to
  the row a box will read. Each durable step is a step in the crash tests: killed after any,
  the sweep leaves no container, mount, loop device, input links or scratch, and the backup
  copy unchanged.
- Backups: rotating a generation (`data._publish`, `recover_publish`, used by `pg.copy` too)
  and pinning one (`huta diag`'s hard links now, a snapshot's later) share a short lock,
  `<backup dir>/<p>/<t>/.publish.lock`, so a pin never sees a tree half-renamed or
  half-removed. `_publish` stamps the generation's directory with the time it was published
  (`data.copy_time`), which is the copy's age a snapshot shows.
- **Request** (op `snapshot`, pull only until S4; over push it is refused): refused before any
  row, so not counted in `per_day`, when the target allows no snapshots, nothing is live, the
  name isn't declared by the live release or shown in its plan, there is no backup copy or it
  is older than `max_age`, the `reason` is bad (over 200 characters, more than one line, a
  control or bidi character), or `[transport.pull] owner_gid` is unset. A wrong box answers
  like a missing project. A repeat for the same box, target and name while one is open answers
  that id (two racing requests too: the loser of the insert re-reads). Otherwise, in one
  transaction with the open-per-target and `per_day` checks, a row `preparing` with box,
  transport, the live release, its images, the definition hash and the redacted reason, then
  `systemd-run --unit=huta-snapshot-<id> --collect` runs `huta snapshot prepare --id <id>`
  (`RuntimeMaxSec` = the snapshot's timeout + 5 min for `check` + 20 min; `ExecStopPost`
  removes the fixed containers). A failed start fails the row (`start-failed`) at once. The
  answer is the id; the box polls.
- **Ready makes the plan.** For a row a box asked for, `ready` and its plan (kind `snapshot`,
  the snapshot's id) are one transaction (`Store.snapshot_ready`); host-made rows (`huta
  snapshot prepare <p> <t> <name>`) get no plan. The plan holds `lines` (huta's own facts: box
  and transport, release and sha, the copy's age, ⚠️ past 24 h, size, file count, sha256,
  `keep`, "sanitized by the repo's command; huta did not inspect the content", and last the
  html-escaped reason as "box says: …") and `bind`: box, transport, target, `def_hash`,
  release, the source generation's time, `sha256`, `size`, `files`, `keep`, the needle
  fingerprint. Then the history message "📦 DATA SNAPSHOT" with ✅ Send / ❌ Reject (best
  effort; the monitoring tick's retry gives a lost one another try). Expiry: 30 minutes from
  `ready`.
- Plan states for a snapshot: `planned → approved → applied` (delivered) or `failed`;
  `planned → rejected` or `superseded` (expired, or a re-check failed). Never left `approved`,
  so `store.busy` and `install.sh` aren't blocked by one.
- **Approve** (`huta approve <id>`, the ✅ Send press) and **reject** (`huta reject <id>`, ❌)
  branch on the plan's kind before any target lock and never run `reconcile`
  (`recipe._reconcile` skips snapshot plans); they hold only `_snapshot-<t>`. Expired: row
  `expired`, plan `superseded`, files removed. Approve re-checks: the registry still allows
  the target snapshots with the same `keep`; the box is still in `boxes` (pull: still the
  configured container; push: still enrolled); the needle sources' fingerprint; the artifact,
  re-hashed from an `O_NOFOLLOW` fd of the root-owned 0600 file (`open_verified`). A failed
  re-check: row `rejected`, plan `superseded`, files removed, the message says why. Then row
  and plan `approved` in one transaction, then delivery. Reject: row and plan `rejected`,
  files removed.
- **Pull delivery.** A room check first (free space on the outbox's filesystem ≥ size +
  64 MiB; else `no-outbox-room`). `<outbox>/snapshots/` and `<outbox>/snapshots/<id>/` are `root:<owner_gid>` 0750,
  the file `<p>-<t>-<name>.tar.gz` 0640, written through directory fds (`O_NOFOLLOW`, an
  `O_EXCL` temp `.<file>.tmp`), fsync, rename, directory fsync, then the published file is
  opened again and hashed. Then row `delivered` (with `delete_after` = now + `keep`) and plan
  `applied` in one transaction, then the host's work directory goes: one copy during `keep`.
  Exposure starts at the rename, even if huta dies before recording it. A delivery that fails:
  row and plan `failed` (`delivery-failed`), files removed.
- **Box answers.** `snapshot-list` (the box's own rows of the target), `snapshot-status` and
  `snapshot-rm` (`snapshot_id`, 8 hex) work on both transports and show only huta's facts: id,
  name, state, created, refusal code, size, sha256, the file's name and path under the outbox
  once delivered, `delete_after` (a deleted one: `deleted`, when it went). Never the command's output, file names inside the artifact
  or which secret was found. Another box's id answers like a missing one. `snapshot-rm`
  deletes the host's copies now (an open snapshot is rejected first). Every box op sweeps the
  target first (try-lock: skipped while busy).
- **Deletion.** At `delete_after`, on `snapshot-rm`, reject, expiry or failure: files first,
  then `deleted`; the history message is edited (best effort; "🗑 deleted from the host").
  "Deleted" means huta's paths are removed, not erased: an open descriptor, the box's own copy
  or a filesystem snapshot outlives it. Leave `<state_dir>/snapshots/` and
  `<outbox>/snapshots/` out of the host's own backups.

## Crash safety

- Every vhost change is journaled (`/var/lib/huta/edge/*.pending` plus `.prev`), validated as
  the `caddy` user and reverted on any failure. `recover()` undoes a half-done change.
- `reconcile` (run before every action, and as `huta reconcile`) treats the slot the vhost routes
  to as the truth: it repairs the live pointer, marks interrupted releases `nothing-activated`
  and stops slots nothing routes to.
- Every host helper command (docker, incus, git) runs with a deadline.
- Edge changes outside a release are plans too: `huta edge --apply` records an edge plan bound
  to what it surveyed (hosts, DNS, certificate, the installed vhost); `huta approve <id>`
  applies it if nothing changed, else it is superseded. `--now` applies at once and is recorded.
  Telegram buttons for these plans are planned (DESIGN-v2 milestone 2).
- Phase records this huta can't read, or with a stage or version it doesn't know, stop
  `reconcile` with `needs-human`; the record is kept, never cleared.
- An approved data delete (D3) runs in its own unit under a phase stage `data-op`; `reconcile`
  never resumes it: before its first unlink the plan fails and the partial undo copy goes,
  after it the plan is needs-human with the undo copy kept, and the routed slot starts
  (details under "Deletes outside cleanable"). A `[[maint]]` run (D4) uses the same stage with
  op `maint`: never run again; before its container, failed; with the container started and no
  exit recorded, the container is killed and removed, needs-human, and the target is left
  stopped (its stopped marker, written before the outcome); with the exit recorded, applied.
- An approved `huta data grow` writes the approved size (the grow file) before any image
  change; every grow step checks what is there. `reconcile` and the monitor tick's sweep start
  a recovery unit (`huta-datagrow_<p>_<t>`, at most 50 minutes) that runs the same steps again under
  the target and data locks and ends the plan `applied` (or `failed` with the reason); any
  later `ensure` grows to the recorded size too. No phase file.
- `huta.db` carries its own version (`PRAGMA user_version`); migrations run forward, one
  transaction each, and a huta that finds a newer database refuses to run. `install.sh`
  refuses while a phase file, a running or approved release, or a held target lock exists.
- The log collector writes the lines, then its cursor (atomic rename): a crash between the two
  stores at most one run's lines twice; it never loses or exposes any.
- Snapshots recover through `huta snapshot sweep` (hourly, before every box op, best effort
  after `reconcile`), never through `reconcile` and never with the target lock. It acts only
  when the target's `_snapshot-<t>` lock is free: a dead prepare (its unit gone, older than
  the start budget) fails and its containers, mount, loop device, input links and scratch are
  removed; a `ready` row past 30 minutes expires with its plan; an `approved` row is finished
  with the same re-checks as an approval (a target or project gone from the registry
  refuses), a published file whose hash matches is marked delivered, anything else is removed
  and delivered again, a refusal ends `rejected`; terminal and overdue rows lose their files.
  A cleanup that can't finish keeps the record as `needs-human` and is retried every sweep.
  `tests/test_crash.py` kills prepare, delivery and deletion after every step
  (`SnapshotPrepare`, `SnapshotDeliverPull`, `SnapshotDelete`, …) and the sweep after each of
  its own.

## Commands (host, as root)

```
huta check                               validate the whole registry
huta edge <project> <target> [--apply|--now]   certificate, vhost, Cloudflare rule, A record if no
                                         A/AAAA/CNAME; --apply plans it (huta approve <id>), --now applies
huta import-dev <project> <ref>          import huta-build/<project>:<sha12> from the dev box
huta submit <project> <target> <sha> <image> [--image name=image …]
huta show <release> | reject <release>
huta approve <id> [--via cli|telegram] [--confirm-data-loss]   a release, or an edge, restore,
                                         snapshot, data-rm or data-grow plan; restore needs --confirm-data-loss on the CLI
huta reject <id>                         also a snapshot plan (its files are removed)
huta rollback <project> <target>         refused if that code can't run on the current schema
huta restore <project> <target> --to <release>   plan: data back to a restore point (loses writes)
huta reconcile <project> <target>
huta status [project [target]] | log [release]   with a target: its containers now (runstate.py)
huta logs <project> <target> [--since --until --grep --tail --slot --release --job]
huta logs-collect                        store new slot output, apply caps (huta-logs.timer, every minute)
huta egress-log|traffic <project> <target> [--since --until]   egress refusals / edge summary
huta crashes <project> <target|legacy> [--since]              Bugsink issues
huta diag <project> <target> <name>      a [[diag]] of the live release (diag.py)
huta intake                              pull: process the inbox (huta-intake.path/.service)
huta push-request                        push: one request per connection (huta-push.socket); exits 0 when
                                         it answered, refusals included; 1 only on a huta error
huta press                               one Telegram button press (huta-press.socket); a refused press
                                         exits 0, a wrong peer, bad config or huta error exits 1
huta enroll <box> --from <ip> --pubkey '<key>'   push: add or update a box, print its settings
huta revoke <box>                        push: remove a box
huta client-bundle                       the client as a .tar.gz on stdout
huta secret list|set|import|rm|discard <project> [NAME…] [--from <env file>]   set/import drop a staged value
huta secret list|set|rm _platform [NAME]   the host's own tokens (never given to a container)
huta env list|rm|discard <project> <target> [NAME…]   a target's box env: rm is staged (applied by the next
                                          approved release; at once with box_env = false), discard drops staged edits
huta monitor status|ensure <project> <target>   what is wired up (and the last probe) / make what is missing
huta monitor tick                        probe public health, watch windows, ping checks, and (always)
                                         the data and host-disk warnings, the delete, maint and
                                         grow sweeps (huta-monitor.timer)
huta watch <release>                     the release's watch window and why
huta snapshot list|show|rm|sweep [id | project [target]]   data snapshots: records and their sweep
huta snapshot prepare <project> <target> <name> | export <id> --out FILE|-   host-made snapshot, operator's copy
huta data status|ensure|import|export <project> <target> [dir | path…]
huta data du|ls <project> <target> [DIR] [--depth N]   what fills the volume (datause.py)
huta data rm <project> <target> PATH… [--dry-run]        remove anywhere in the volume, as the
huta data prune <project> <target> DIR --older-than 14d [--name GLOB] [--dry-run]   app's user
huta data runs <project> <target>        delete plans outside cleanable, maint runs, grow plans, outcomes
huta data grow <project> <target> <size> a data-grow plan the owner approves (grown online)
huta data undo <id>                      put an approved delete's files back, or the volume
                                         as it was before a maint run (7 days)
huta data result <id>                    a maint run's outcome and output (kept 24 h)
huta maint <project> <target> [NAME]     the live release's [[maint]]; NAME: run one
huta data run-op <id> [--finish]         hidden: an approved delete's unit (and its ExecStopPost), a maint
                                         run's, or an interrupted grow plan's recovery unit
huta backup <project> <target>           consistent copy + ship (the timer runs it)
huta job list|run <project> <target> [name]
huta units <project> <target>            rewrite job and backup timers from the live release
huta egress sync                         refresh the egress daemon's policy
huta stop|start|restart <project> <target>
```

The `web` recipe with v1 (details in `DESIGN-v1.md`): concurrent targets start the new slot,
check health and smoke on loopback, switch, run the public checks while the old slot runs
(failure: switch back, `rolled-back`), drain, stop the old. One-writer targets (data without
host and repo both allowing concurrency) stop the old slot, copy the data, start the new one
(failure before the switch: restore the copy, start the old slot, `nothing-activated`; after:
`needs-human`). `reconcile` additionally thaws a frozen volume, starts the routed slot of the
live release if a crash left it stopped, and finishes an interrupted revert as `rolled-back`.
Migrations (DESIGN-v2 §2): a release whose `[state] schema` is higher than the target's
recorded one runs exclusive: stop every writer → copy (quiet) → pin the copy as a restore point
(`<backup dir>/<p>/<t>/pins/<release>/`, hard links, a fingerprint in `restore_points`) → phase
`migrating` → the `[migrate]` container (release image, no network, `migrate_secrets` only) →
schema recorded, phase `migrated` → start, check, switch. Any failure before the switch, or a
crash, restores the copy and the schema: nothing but the migration wrote since the copy.
Online migrations (DESIGN-v2 §6; `recipe.online_ok`): when the repo asks, the host's
`migrate_online` allows it, the live release's `runs_on` includes the new schema and the two
releases may overlap, the migration runs with the old slot serving: reference copy pinned →
phase `migrating` (`online`) → `[migrate]` → schema recorded → the release continues as an
ordinary overlapping one. Never restored automatically: a failure is `needs-human` (the repo's
`check` tells the schema when it can); reconcile waits for a migration still running, asks
`check`, stops the new slot, and records `nothing-activated`, or `needs-human` when the result
can't be known.
`health_timeout` (registry) sets how long a new slot has to get healthy.
Postgres (DESIGN-v2 §4, `pg.py`): one server per target in compose project
`huta_<p>_<t>_pg`, image from `[postgres.images]`, its own loop volume (`<t>-pg.img`, PGDATA
`pgdata-<version>`), the project uid, read-only root, internal networks `…_pga`/`_pgb`/`_pgm`
(slot a, slot b, the migration; bridges `dp-<hash>`, in the guard's `huta_intra` set). Roles
`huta_owner`, `migrate` (owns the schema) and `app` (rows only), passwords as project secrets
`HUTA_PG_<TARGET>_<ROLE>`. A release that asks for it: `PG.ensure` (create or repair; a changed
definition is refused: `huta postgres upgrade` plans it), slots join their network with
`DATABASE_URL`, `[migrate]` runs on `…_pgm` with the migrate role; copies, pins and restores are
`pg_dump -Fc` / `pg_restore --single-transaction` under `<backup>/<p>/<t>-pg/`. Jobs join the
live slot's database network as a second `--network` (Docker 25+). reconcile starts a stopped
server first; an interrupted upgrade puts the old definition back.
External publishing (DESIGN-v2 §5, `external.py`): at planning, each `[external.<name>]` dir is
copied out of its image (`docker create` + `docker cp`, tar through a validator) into
`/var/lib/huta/external/<p>/<t>/<sha12>/<name>/`, hashed, and the plan says where it goes.
After the switch, checks, workers and drain, each one runs: phase `external` (name, content
hash, the deployment before) → `E.find` (already there after a crash?) or wrangler in the
`[external] wrangler` image on network `huta_external` (bridge `dp-…`, policy target
`huta/external`, egress to api.cloudflare.com:443 only), the registry's token only, files
read-only, a generated config → `external_deploys` row. A failure leaves the site live,
`needs-human`; reconcile finishes an interrupted publish and publishes what a live release
never recorded. `huta external rollback` plans going back by deployment or version id.
Restore plans (`huta restore`) put a kept restore point back for code that can't run on the
current schema: stop marker, stop every slot, rsync the pin (its fingerprint checked again), the
point's schema recorded, phase `restoring` so reconcile redoes it after a crash. The target stays
stopped; a release of that code is planned. A release that fails on a stopped target leaves it
stopped. Plans (edge, restore) get Telegram history messages and buttons like releases; data-loss
and migration lines come first in every message.
A switch back replays the vhost files Caddy served before the switch (kept in the phase record
when the switch starts), so it needs no certificate check and no call to Cloudflare; if it
can't be done, the release ends `needs-human` with the reason. `tests/test_crash.py` kills a
release after every step, and `reconcile` after each of its own, on a fake host
(`tests/fakehost.py`) and checks these rules.

## Transports: how dev asks

Both are available and carry the same request (`src/huta/proto.py`) into the same verify → plan
→ approve path.

**Request rules (both):** one JSON object, at most 16 KB, duplicate keys refused, `v` must be
the integer `1`, fields exact per op (`submit`, `status`, `log`, `jobs`, `secret`, `snapshot`,
`snapshot-list`, `snapshot-status`, `snapshot-rm`, `env`, `data`; `credentials` push only;
`digest` required on a push submit and refused on pull), names matched in full. Snapshot ops:
`snapshot` {project, target, snapshot, optional reason (≤ 200 printable characters, one line,
no control or bidi characters; redacted before it is stored)}, `snapshot-list` {project,
target}, `snapshot-status` and `snapshot-rm` {project, target, snapshot_id (8 hex)};
`snapshot-get` (push, a header line then the bytes) is *planned* (S4). `data` {project,
target, action `du`|`ls`, optional dir (`datafs.check_rel`), optional depth (du, 1..4)};
action `rm` {paths: 1..100 relative paths, not the top; optional dry_run} and `prune` {dir,
older_than (`\d{1,7}[mhd]`), optional glob (≤ 64 characters, no `/` or control characters),
optional dry_run}; action `runs` {} (delete plans, rm/prune events, maint runs); a field of
another action is refused. `maint` {project, target, optional `maint` (a `[[maint]]` name) or
`run` (8 hex), not both}: the list, a run (answered at once with `run`, the work in its own
unit), or one run's outcome with `state` (docs/PLAN-data-files.md, D4). A box's rm/prune runs inside the intake (one request at
a time), at most 25 s (its 20 s budget; the operator's host CLI gets 120 s). A request id
(16 hex) can be used **once**, across both transports; a retry needs a new id (the client makes
one per call). Every answer is `{"v": 1, "id": <id or null if unparsable>, "ts": <unix>, "ok":
..., ...}`; the client refuses an answer whose id is not its request's. Who sent a request is
never read from it. `submit`, `status`, `jobs`, the snapshot ops and `log` (through the
release's project) need the box in the project's `boxes`; otherwise the answer is the same as for a missing project or
release, so a box can't learn what else the host runs.

**pull:** for a dev box on the same host (an Incus container in v0).

- an inbox directory owned by the dev box's user (as the host maps it) and an outbox only root
  can write, both mounted into the dev box (for example `/huta/inbox` read-write, `/huta/outbox`
  read-only), plus a root-only work directory on the same filesystem (`work`, default
  `<inbox>/../work`);
- the client writes `.<id>.json.tmp` and renames it to `<id>.json`. `huta-intake.path` runs
  `huta intake`, which only accepts names `<16 hex>.json`, removes anything else (stale temp
  files after 10 minutes), handles at most 50 requests per run, one at a time, claims each by
  renaming it into the work directory before opening it (O_NOFOLLOW, regular file of the dev
  uid, size cap), and requires the id inside to equal the file name;
- the image comes from `incus exec <container> -- docker save` (15-minute deadline), checked:
  one image, plain relative entries, at most 20000 entries and 2 GiB logical size, no sparse
  files or duplicate paths; then every name is stripped and it is loaded by id;
- answers are written to the outbox (kept 7 days, at most 500); an approved snapshot is
  delivered to `<outbox>/snapshots/<id>/<project>-<target>-<name>.tar.gz` (directories
  `root:<owner_gid>` 0750, file 0640) and deleted after the registry's `keep`.

**push:** for any dev box with ssh to the host.

- each box has its own system user `huta-<box>` in group `huta-push`, home
  `/var/lib/huta-ssh/<box>` (root-owned), `authorized_keys` line
  `restrict,command="/usr/local/sbin/huta-ssh",from="<ip>" <key>` (the key alone can't get a
  shell, even without the sshd block);
- sshd needs **no per-box change**: one static drop-in with `AllowUsers huta-*@<tailnet CIDR>`
  (on the host's existing `AllowUsers` line, if any) and `Match User huta-*` →
  `ForceCommand /usr/local/sbin/huta-ssh`, no TTY or forwarding, closed with `Match all`
  (`systemd/sshd-huta-push.conf.example`); each key is pinned to its box with `from=`;
- `huta-ssh` (as `huta-<box>`) reads one request (16 KB, 30 s) and passes it to
  `huta-push.socket` (`/run/huta/push.sock`, group `huta-push`). `huta push-request` (root)
  learns the box from the socket peer's uid (`SO_PEERCRED`), accepts it when `huta-<box>` is
  in the `huta-push` group (or the box is in the optional `[transport.push] boxes`), and
  writes exactly one JSON line back; logs go to the journal;
- `huta login` (op `credentials`) hands the box its own registry login (`secrets/registry/<box>`)
  for `docker login --password-stdin`; `huta submit` pushes to the registry and sends the
  reported digest; the host pulls `<registry_local>/huta-build/<project>@<digest>`;
- **enrolling a box** (operator, as root):
  - `huta enroll <box> --from <ip> --pubkey '<key line>'` creates the group and user if
    needed, writes the pinned key, creates the registry login, rebuilds the registry's
    htpasswd from `secrets/registry/*` and restarts the registry (compose project
    `registry_project`), then prints one JSON line:
    `{"box", "ssh": "huta-<box>@<ssh_host>", "port": <ssh_port>, "registry": <registry_public>,
    "host_key": <the host's ed25519 key>}`. Re-running replaces the key (and fixes the user's
    home, shell and group); a different key also gets a new registry password. Keys:
    `ssh-ed25519` or `ecdsa-sha2-nistp256`, parsed with `ssh-keygen -l`; `--from` a plain IP;
    box names at most 27 characters (`huta-<box>` ≤ 32). The registry restart needs exactly one
    `registry` service container in `registry_project`, or enroll fails;
  - `huta revoke <box>` cuts access first (key, push group, registry login), then ends the
    box's sessions, removes the user and its home, and restarts the registry; a box that is
    mid-request can't block it;
  - `huta client-bundle` writes the installed client (`install-client.sh` + `src/huta`) as a
    `.tar.gz` to stdout, so a box can get it with `ssh <host> sudo huta client-bundle | tar -xz`;
- **on the box:** `install-client.sh --box <box> --keygen-only` (makes `~/.ssh/id_huta_push`,
  prints the public line), then `install-client.sh --box <box> --settings <enroll JSON>`
  (refuses settings for another box; pins the host key; writes `client.toml`). The manual form
  `--ssh huta-<box>@<host> --port <port> --registry <host:port> --host-key "<key>"` still works.
  The box needs Python 3.11+, Docker, `~/.local/bin` on `PATH`, and a registry its Docker trusts
  (real TLS, or listed in `insecure-registries`). Agent-guided flow: `site/public/install.md`
  (https://huta.run/install.md).

On the dev box, `huta` (the same command, as a normal user) is the client:

```
huta pack   [--app deploy/app.toml]       # dirty tree refused; builds from git archive of HEAD
huta submit <target> [--app …] [--no-wait | --follow]   # --no-wait: pull only; --follow: until the outcome
huta status <project> <target>            # the target's last 10 releases, then its containers now
huta log    <release>                     # its last 50 events
huta jobs   <project> <target>            # live jobs, next runs, last 20 outcomes (no output)
huta logs   <project> <target> [--since 1h --until … --grep text --tail N --slot a|b|live|previous
            --release id --job name]       # redacted container output (or a legacy unit's journal)
huta egress-log|traffic <project> <target> [--since 1h --until …]
huta crashes <project> <target|legacy> [--since 1d]
huta diag   <project> <target> <name>
huta secret set <project> <NAME>          # value from stdin; staged until an approved release
huta secret import <project> NAME… --from <env file>
huta env set|import|rm|discard|list|apply <project> <target> [NAME…] [--from <file>] [--apply | --no-apply]
huta snapshot request <project> <target> <name> [--reason …] [--wait]   # pull only until S4
huta snapshot list <project> <target>     # this box's snapshots of the target
huta snapshot status|rm <project> <target> <id>
huta snapshot get <project> <target> <id> [--out file]   # pull: from the outbox mount
huta login                                # push only
huta self-update                          # replace this client with the host's version now
```

with `~/.config/huta/client.toml` (`transport = "pull"` plus `[pull] inbox, outbox`, or
`transport = "push"` plus `[push] registry, ssh, port, key, known_hosts`; optional top-level
`auto_update = false`).

**Snapshots from a box** (the host side is under Snapshots above). `huta snapshot request`
sends op `snapshot` and prints the id; with `--wait` it polls `snapshot-status` until the
snapshot is delivered or final, up to 45 minutes. `get` (pull) reads
`<outbox>/snapshots/<id>/<file>` from the client's outbox mount, the path `snapshot-status`
names, checks size and sha256 against that answer and writes the file 0600 through a temp file
and a rename, never over an existing file. Over push, `request` is refused until S4 (the
stream); `list`, `status` and `rm` work.

**Secrets from a box.** Op `secret` {project, name, value} (both transports; the value is one
line of 1..8192 characters with no control characters, so line-by-line job-log redaction
catches it; multi-line secrets are set by the operator; never quoted in an error). The box must
be in the project's `boxes`, and the name must already be in the registry (in any target's
`secrets`, `job_secrets`, `migrate_secrets`, a component's `secrets` or the gateway header:
`cli.secret_names`): a box can't add names, read values or reach other projects. The
host writes the value root-only to `secrets/<p>/.staged/<NAME>` (unique `O_EXCL|O_NOFOLLOW`
temp file, rename, directory fsync; over pull the client writes the request 0600 and removes
it if the host never claims it) and records an event with the box but not the value. Nothing
reads staged values except planning and approval.

Every step that touches a project's secret files (staging, the operator's `secret` commands,
planning, approval from its checks until the release's outcome, settling) holds the project's
**secrets lock** (`Store.lock(<p>, "_secrets")`, taken after the target lock). So no value
changes between a plan's checks and the moment its containers read their environment. A box
that sends a value while a release of the project runs waits up to 20 s, then is told to send
it again.

- `plan_release` treats a staged value as set (a first release needs no operator step), lists
  `🔑 new value for secret <NAME>, sent by a dev box <time>` in the plan's changes (so the plan
  is `infra`; the line names the project's other targets that use the name), and stores
  `staged_secrets` = {name: inode:mtime_ns:size} and `secret_versions` (the same fingerprint of
  every live secret the target uses).
- `huta approve` supersedes the plan when a live fingerprint differs (another target's release
  applied a value, or the operator set one). Before recording the approval it **claims** every
  planned file (rename to `.claim-<rid>-<NAME>`; a value a box sends meanwhile lands beside it
  and stays staged) and checks each fingerprint on the claimed file; on a mismatch the claims
  go back and the plan is superseded (the approval isn't used up). After the approval is
  recorded, each claimed value goes live with the old one kept aside first
  (`.prev-<rid>-<NAME>`, a hard link, or `.none-<rid>-<NAME>` when there was none), with
  directory fsyncs and an event before and after.
- **Values go live with the release or not at all.** After the outcome, `live` and
  `needs-human` (the new slot may be serving) keep the new values and drop the old copies;
  `nothing-activated` and `rolled-back` put the old values back and stage the new ones again
  (unless a newer one was sent meanwhile), with an event. While the release runs, the
  project's jobs already read the new values.
- **Crash:** the journal files are named by release id. `reconcile`, `submit` and `rollback`
  settle every journal whose release has an outcome (`settle_journal`, under the secrets
  lock, so no apply is in progress): kept for `live`, `retired`, `needs-human`; reverted for
  `nothing-activated`, `rolled-back`, `rejected`, `superseded` and `planned` (claims taken
  before a crash during approval); left alone while the release is still `approved` or
  `running` until its own target's `reconcile` decides it. A crash between keeping the old
  value and the rename is told apart by inode, so the old value is never staged as new.
  Every other path that runs `reconcile` and then starts containers or a job (`huta
  start/restart`, `backup`, a job run, approving a plan that is not a release, a Postgres
  upgrade) settles the journal too (`settle_due`), so nothing starts with the values of a
  release that never went live. It takes the secrets lock only when a release in the journal
  has an outcome, so it never waits for another target's release that is still running.
- A project's secrets are shared by its targets: a value applied by one target's release
  reaches the other targets' jobs at their next run (the plan says so), and their pending
  plans can no longer be approved.
- The operator's `huta secret set/import` drop a staged value for the same name (theirs is
  newer); `huta secret discard` drops one and keeps the live value; `list` shows staged ones.
- Redaction (`cfg.redact`) reads every live value under `secrets/` but **not** staged values,
  journals or temp files (dot names): a box chooses those, and as needles they could blank out
  plan text the owner must read. Every value `read_secret` returns for use is added to the
  process's cache, so a value applied by another process after the cache loaded is still
  redacted. Each value becomes several needles (`cfg.needles`): its parts (entries split on
  whitespace `, ; & |`, `k=v` values, every URL userinfo found anywhere in the value, its
  password) and each of those URL-encoded, JSON-escaped and base64 at all three alignments;
  under 8 characters a part is skipped, except the context-bound forms `:pass@`, `user:pass@`
  and the base64 of `user:pass` (from 3 characters) and a bare `user:pass` (from 6).
- A live value that is replaced or removed (`huta secret set/import/rm`, an approved release's
  apply, a revert) is first hard-linked into `secrets/.retired/<p>.<NAME>.<unix time>.<rand>`
  (`runtime.retire`); `cfg.redact` keeps those as needles for 30 days, then they are deleted.
- **Known limit:** a value a box sent becomes a live value, and so a needle, once the owner
  approves the release that applies it, and stays one for 30 days after it is retired. A box
  that got such a value approved can blank out text that contains it in later plans and
  events. Values a box sets for a target's own env (box env, below) never enter the global
  redactor.

**Box env** (`docs/PLAN-box-env.md`; built through B3, `gen` and job grants are *planned*). A
target's own env, set by the
project's boxes: `secrets/<p>/.box/<target>/<NAME>` (registry `box_env`, default `true`; never
for a gateway). A separate store, so a box value never aliases, shadows or falls back to an
operator secret.
- **Names** (`runtime.box_refusal`): refused, never settled by precedence, when reserved
  (`RESERVED_ENV`, `HUTA_*`), set by huta (`DATABASE_URL`, the monitoring variables), used by
  the registry for any target of the project (`cfg.registry_names`), a canary, or the name of
  an operator secret file of the project. The operator's `huta secret set` refuses a name a box
  store holds.
- **Values:** read exactly as stored (no strip: a password keeps its spaces), one line of
  1..8192 characters, no control characters; at most 64 names and 128 KiB per target, counted after the staged edits (a
  staged removal frees room at once; retired values don't count; `huta env list` shows sizes
  and use, and a refusal says how to free room). Files
  root 0600, opened with `O_NOFOLLOW`; `secrets/<p>`, `.box` and `.box/<target>` must each be a
  real root-only directory (no link can swap in another project's tree).
- **Fail closed** (`runtime.box_env`): a store that breaks a rule now (the registry took a name
  since, `box_env = false` with values left, a cap, a link, a file where a directory belongs)
  makes `compose_doc` raise, so plans and starts are refused with the name; a broken store is
  never read as empty. One exception: an abort that brings the old slot back only logs it, so
  the old slot still comes back (`_bring_back` starts its own stopped containers as they were).
- **Recipients:** only the public component, put in first so nothing huta sets can be
  overridden. Never jobs, `[migrate]`, diag, sanitize or other components (they build their
  environment without the store). The plan's `effective` compose holds the names with the
  placeholder, so a changed name set supersedes a pending plan; an empty store changes nothing.
- **Redaction:** the store is under a dot name, so `cfg.redact` and the project's snapshot
  needles never read it as global needles. `runtime.box_needles` (live values and those retired
  to `.box/.retired/<target>.<NAME>.<time>.<rand>` in the last 30 days) redacts the target's
  own output: its slots' logs and its jobs' output (stored and the journal copy) at ingest and
  when read, `huta crashes`, diag output and its snapshots.
- **Edits** wait in `.box/<target>/.staged/<NAME>`: a value, or an empty file for a removal
  (values are never empty). `runtime.box_stage` checks a whole batch (names, values, the caps
  of what would result with everything already staged) before writing any of it; the same edit
  again changes nothing. Removals are written first, and staging checks the caps on what the
  batch would leave, so a crash mid-batch leaves part of it staged (nothing applies without a
  plan that lists it) and sending the batch again completes it.
- **Plan:** `plan_release` checks the staged edits with what is live (`runtime.box_edits`, so
  an approved batch can't then refuse to start), lists `🔑 box env of <target>: +NEW ~CHANGED
  −REMOVED, staged <time>` (names only, cut at 600 characters with a count; the plan is
  `infra`, never one-tap clean), and stores `box_staged` {name: inode:mtime_ns:size} and
  `box_versions` (the live store), only when there is a store or an edit.
- **Approve** supersedes when the live store differs from `box_versions`. An edit staged after
  planning just waits for the next release. Before the approval is recorded it claims the
  planned edits by fingerprint (`.claim-<rid>-<NAME>` in the target's staged directory; a
  mismatch puts every claim back and supersedes); after it, each goes live with the old value
  kept aside (`.prev-<rid>-<NAME>` hard link, or `.none-…`); a removal moves the live file to
  `.prev-<rid>-<NAME>` in one rename, so the value is either live or kept, never lost. If
  anything fails before the approval is recorded, every claim (box and operator) goes back at
  once.
- **Settle** by the release's outcome, the same rules and journal as operator secrets, per
  target (`settle_journal` and `settle_due` walk every target's journal): `live`,
  `needs-human` keep the edits and retire replaced and removed values; every other outcome puts
  the old store back (a removed value returns, an added one goes) and stages the edits again
  unless a newer one was sent meanwhile. `tests/test_crash.py` (`BoxEnvApply`) kills the apply
  and the settling after every file operation and state change.
- **From a box:** op `env` {project, target, action} (both transports; the box must be in the
  project's `boxes`). `set` {values: {NAME: one line}} and `rm` {names} stage a batch under the
  secrets lock (20 s, then "send again"); a `set` with `part: true` is one part of a batch
  `check` passed whole, so its caps are checked on the staged edits alone (the plan checks the
  result); `discard` [{names}] drops staged edits; `list` gives
  names, states and times; `check` {batch: {NAME: bytes or null}} runs the whole batch's rules
  and caps without staging; `apply` plans the live release again (`_plan_rollback` of the live
  release's images already on the host: nothing pushed or imported; the gates as for a submit;
  refused with nothing staged or nothing live) and notifies the owner like a submit. Requests
  stay within 16 KiB: the client's `huta env import` checks the whole file with `check`, sends
  it in parts, then asks `apply` (unless `--no-apply`); a part that is lost is sent again by
  running the same command (staged edits are skipped). The client parses env files strictly (a
  line without `=`, a bad name, a key twice, unclosed quotes or ` #` in an unquoted value refuses
  the file; a value whose request would pass 16 KiB is refused before anything is sent). Values are never answered,
  logged or put in an event (events `env-staged`, `env-discarded`, `env-apply` carry names);
  over pull the request file is 0600 and removed if the host never claims it.

**Client updates.** Every answer carries `"huta": "<host revision>"` (`/opt/huta/REVISION`). The
client records its own in `~/.local/lib/huta-client/REVISION` (written by `install-client.sh`).
After any command, if they differ, the client sends op `client` (both transports): the host
answers with the same bundle as `huta client-bundle` plus `REVISION`, base64 with its sha256.
The client checks the hash and that every tar entry is a regular file in a fixed list
(`src/huta/*.py`, `install-client.sh`, `REVISION`), unpacks next to the install and swaps the
directory in (two renames). With `auto_update = false` it only prints
`huta: the server runs <x>, this client <y>; update with huta self-update`. Only per-user
installs update themselves (never `/opt/huta`). The client trusts the host already: a pinned
ssh host key (push) or a root-owned read-only outbox (pull).

## Notifications

With `[telegram]`, the host keeps **one history message per release** (HTML) and edits it as
the release moves: waiting for approval (with the approve command and the expiry), approved /
deploying, live (hosts and slot), not activated / needs a human / rejected / expired (with the
reason), replaced. Failures to notify never affect a release. Without `[telegram]`,
`platform.notify` (an argv that gets the text on stdin) is told when a plan waits.

Delivery: every Bot API call has one deadline for the whole exchange; it connects to each of
Telegram's addresses in turn with 3 s per connect (one family whose connects hang can't use up
the call). An edit is tried again while time is left; the first message only when it never
left (no connection), since one that timed out after sending may have landed. Buttons whose
posting failed are forgotten. Every minute the monitoring tick (`huta monitor tick`, with or
without `[monitoring]`) gives a plan that has waited over 90 s, and hasn't expired, the message
or buttons it lacks (one retry at a time on the host; a first message whose send timed out
after leaving may arrive twice, never not at all), and a box's submit answer says when the
message didn't get there (`sudo huta approve <id>` meanwhile).

## One-tap approval

With `history_chat`, `owner_id`, `relay_user` and `buttons = true`, every new plan (submit over
either transport, CLI submit, rollback) gets two inline buttons on **its history message in the
configured topic** (`notify.ask_owner` edits that message's `reply_markup`). One message per
release, in one place:

- `callback_data` is `huta:a:<22 chars>` (Deploy) / `huta:r:<22 chars>` (Reject): 128 random
  bits each, single use, expiring with the plan (30 min), stored only as SHA-256 hashes
  (`approvals` table, with the message's chat and id).
- The chat gateway (OpenClaw) receives the press. The `huta-press` plugin
  (`openclaw-plugin/`, deterministic, no LLM, never logs the data) claims the `huta`
  namespace and writes `{v, data, from_id, chat_id, message_id}` to `/run/huta/press.sock`
  (root, group `huta-press`, 0660). `huta-press.socket` runs `huta press`, which also checks
  the peer is `relay_user` (`SO_PEERCRED`).
- `notify.take_press` checks: presser is `owner_id`; chat is `history_chat` (or `owner_id`);
  the hash matches an open plan and is consumed atomically; the press came from that plan's
  own message (same chat and message id); not expired (a late press marks the release `superseded`). Deploy runs
  `huta approve <id> --via telegram` as a transient systemd unit (same checks as the CLI);
  Reject rejects. The message is edited as the release moves; the keyboard is removed when the
  plan is decided. CLI approve/reject and expiry retire the buttons (`close_ask`).
- Safe in a group against other members and bots: only `owner_id` is accepted, and only huta's
  own message carries the secret, so a lookalike button can't approve anything.
- **Known limit:** huta trusts `from_id` from the relay. The secrets sit in the message's
  keyboard (visible to the bot account and chat clients) and the gateway may store updates
  durably, so anything running as `relay_user` (for example the chat bot's own AI agents) can
  read a Deploy string and forge an owner press. Operators accept this when they enable
  `buttons`. Planned: a receiver only huta controls (its own bot token, root-only), so presses
  don't pass through the chat agent.
- The plugin replies in chat only on refusal (`this button is no longer valid`,
  `only the owner can approve`, `this button doesn't belong to this chat`,
  `not a huta button`, `this plan expired; submit again`) or if huta is unreachable
  (`huta is unavailable; use sudo huta approve on the host`). OpenClaw answers the callback
  itself, so there is no toast.
- Operator setup: install `openclaw-plugin/` as a local plugin (its README), add the gateway
  user to `huta-press`, restart that user's systemd manager (a service restart keeps the old
  groups), then set `buttons = true`. Until then the buttons stay off: an unclaimed press would
  reach the chat agent as text.

The CLI `huta approve` remains the fallback.

A snapshot plan's history message ("📦 DATA SNAPSHOT") carries ✅ Send / ❌ Reject the same
way (same strings, checks and 30-minute expiry); Send runs `huta approve <id> --via telegram`.
The known limit above applies: a forged press can send one artifact that is ready, validated
and bound by its hash, and only to the box that asked for it; nothing else (decided in
docs/PLAN-snapshot.md, question 10).

A data delete plan's message ("🗑 DATA DELETE", D3) carries ✅ Delete (copied aside first) /
❌ Reject the same way; Delete runs `huta approve <id> --via telegram`, which only re-checks and
starts the plan's own unit. A forged press can delete only that plan's manifest, bound by its
hash, and only what was first copied aside (the operator's `huta data undo`, 7 days).

A `[[maint]]` run (D4) has no button and no plan message: the release's tap approved the
command, and every run sends a plain notice (`🛠 maint …: applied: …`, or `⚠️ 🛠 maint … needs
a human: …; the site stays STOPPED …`).

## Not yet

Unattended releases, plain (non-Cloudflare) TLS, snapshot delivery over push and snapshots of
Postgres targets (docs/PLAN-snapshot.md, S4 and S5), a one-off command on a live data volume
(`huta data exec`; docs/PLAN-data-files.md D5, deferred), monitoring hooks beyond their remote
resources (docs/PLAN-monitoring.md), plain-HTTP egress.

v2 is built (`DESIGN-v2.md`, `BUILD-v2.md`): several containers per target, Postgres per
target, migrations with schema versions (exclusive and online), gateways, and publishing to
Cloudflare Pages and Workers; targets that use none of it run exactly as in v1. Not yet in v2:
a data volume and a database on one target together, `run.huta.release` labels, a restore
drill for database dumps, `--component` on `status` and `diag` (logs and jobs have it).
