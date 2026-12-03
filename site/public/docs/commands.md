# Commands

There is one command name, `huta`. As a **normal user** (on dev) it is the client: it builds
and asks. As **root** (on the host) it is the platform: it verifies, plans and acts. Run the
client as a non-root user; as root you get the host commands instead.

## Dev side (you)

### `~/.config/huta/client.toml`

One of two transports. All values are set up by the operator (or by `install-client.sh` for
push); the ones below are examples, not defaults.

```toml
transport = "pull"            # a dev box on the same host
[pull]
inbox = "/huta/inbox"         # you write requests here
outbox = "/huta/outbox"       # the host writes answers here (read-only for you)
```

```toml
transport = "push"            # any dev box; written by install-client.sh
[push]
registry = "registry.example.org:4882"   # the host's registry
ssh = "huta-mybox@host.example.org"      # this box's own user on the host: huta-<box>
port = 22
key = "~/.ssh/id_huta_push"              # a key made for huta only
known_hosts = "~/.config/huta/known_hosts"  # the host key, pinned at install time
```

If `huta` is not on your `PATH` or `client.toml` is missing, ask the operator.

`huta` with no command prints a short overview: which server this box ships to (or that it isn't
set up yet) and the commands below. `huta <command> -h` shows a command's options.

### `huta login` (push only)

Gets this box's own registry login from the host over ssh (request op `credentials`) and passes
it to `docker login <registry> -u <box> --password-stdin`. huta never prints or stores the
password. Output: `logged in to <registry> as <box>`. Run it once after install, and again if
`docker push` says you are not logged in. On pull: `` `huta login` is only for the push transport``.

### `huta self-update`

Replaces this client with the one the host would install (request op `client`, over the box's
own transport). Output: `client <old> → <new>`, or `client already at <rev>`.

You rarely need it: **the client keeps itself at the host's version.** Every answer names the
host's revision; when it differs from this client's, the client updates itself after the
command and prints `huta: client updated to the server's version <rev>` on stderr. If the box's
`client.toml` has `auto_update = false`, it prints
`huta: the server runs <x>, this client <y>; update with huta self-update` instead. If an
update fails, the command's own result still stands; it says `couldn't update the client …`.

### `huta pack [--app deploy/app.toml]`

Builds the image for `HEAD` of the current git checkout.

- refuses uncommitted changes to tracked files (releases are commits);
- reads `--app` (default `deploy/app.toml`) and builds every `[images.*]` (with several, each
  labelled `run.huta.image=<name>`);
- exports the commit with `git archive HEAD` into a temporary directory and builds **from that
  export**, never from the working tree. Untracked and git-ignored files (a `.env`, a local
  build output, `node_modules`) never reach the image. Anything the image needs must be
  committed or produced by a build stage in the Dockerfile;
- runs `docker build -q -f <dockerfile> --platform linux/amd64 --provenance=false
  --build-arg RELEASE_SHA=<sha> --label org.opencontainers.image.revision=<sha>
  --label run.huta.project=<project> -t huta-build/<project>:<sha12> <context>`.
  Always `linux/amd64`, also on arm64 machines (emulated, slower).

Output:

```
building huta-build/myapp:0123456789ab from 0123456789ab (a clean export of the commit)
built huta-build/myapp:0123456789ab (sha256:4f2c9a1b0e7d)
next: push 0123456789ab to main if it isn't there, then `huta submit <target>`
```

### `huta submit <target> [--app deploy/app.toml] [--no-wait | --follow]`

Asks the host to plan `HEAD` for `<target>`. There is no default target. Needs
`huta-build/<project>:<sha12>` to exist locally (run `huta pack` first).

While it waits it says what is happening, in lines starting with `…`: when the host picks the
request up (it then checks the commit and imports the image, which can take a minute for a
large image), and `still working (N s)` every 30 s. `huta pack` prints `still building` the
same way.

With `--follow`, after the plan it keeps reporting until the release ends: the owner's
approval (button or CLI), each recorded step, then `outcome: <state>`. It exits 0 only for
`live`. Ctrl-C stops following, not the release. Use it when you want to tell the human the
result without asking them.

- **pull:** writes the request into the inbox and waits up to 10 minutes for the answer in
  the outbox. With `--no-wait` it prints
  `sent request <id>; the answer will be in <outbox>/<id>.json` and exits 0.
- **push:** first `docker push`es the image to the host's registry and prints
  `pushed huta-build/<project>:<sha12> (sha256:...)`, then sends the request, with the digest
  the registry reported, over ssh and waits for the answer (up to 20 minutes). `--no-wait` has
  no effect on push.

Each run sends a request with a fresh id; the host accepts an id only once. To retry, just run
the command again (and `huta pack` again first if `HEAD` moved).

Request:

```json
{"v": 1, "id": "<16 hex>", "op": "submit", "project": "myapp", "target": "<target>",
 "sha": "<40 hex>", "image": "huta-build/myapp:<12 hex>"}
```

(push adds `"digest": "sha256:<64 hex>"`.)

On success it prints the plan, then `waiting for the owner's approval`:

```
plan 1a2b3c4d · myapp → prod · state planned
  (nothing live) → 0123456789ab   image huta/myapp:0123456789ab-4f2c9a1b0e7d
  image id sha256:4f2c9a1b0e7d...
  hosts: myapp.example.org · uid 20001 · slots [18300, 18301] · limits {'memory': '64m', 'cpus': 0.5, 'pids': 64}
  env: PUBLIC_ORIGIN · secrets (names): API_TOKEN
  egress: api.example.com:443 · upstreams: vpn-exit
  data: 2g at /data · NOT concurrent-safe: the old slot stops first (a few seconds of 502) · backup hourly · local copy 0.4 h ago, last ship ok, off-site 0.4 h ago
  jobs: rotate (*-*-* 03:10:00) · smoke: 2 checks
  class: infra — first release of this target
  checks: on origin/main ✓ · CI green · built by dev
  plan hash 0f1e2d3c4b5a6978 · expires 14:32

waiting for the owner's approval
```

If the sha is older than the live one, or not based on it, the plan has a `⚠️ DOWNGRADE` or
`⚠️ NOT BASED ON LIVE` line under the shas, and the client repeats it on stderr after the plan.
That is usually a stale checkout or another session's older commit: if you didn't mean it, ask
the owner to reject the plan, then update and submit again. huta doesn't refuse it.

`1a2b3c4d` is the **release id** (8 hex). The `env`, `egress`, `data` and jobs lines appear when
the target has them. `class` is `code-only` when only the image changed, `infra` when anything
else changed; then it names what changed (`changed: egress, jobs`). `CI` reads `not required`
when the target does not require CI.

On refusal it prints `refused: <ExceptionType>: <reason>` to stderr and exits 1. See
[faq.md](faq.md).

### `huta status <project> <target>`

`status`, `log`, `jobs`, `logs`, `egress-log`, `traffic`, `crashes`, `diag`, `data`, `snapshot` and `submit` work only for projects whose host registry names
this box in `boxes`; anything else answers `no project '<name>' for box <box>` (or `no release
<id> for box <box>`), exactly as if it didn't exist.

That target's **last 10 releases**, newest first: `id  MM-DD HH:MM  sha12  state`, then what its
containers are doing **now**:

- per slot: the release and sha it runs, live or idle, Docker's state, when it started, its
  restart count, its last exit code and time, and `OOM-KILLED` when the kernel killed it;
- for a running slot: memory now and peak against the limit with `memory.events` (`oom`,
  `oom_kill`, `max`), pids now and peak against the limit with `pids.events max` (forks refused
  at the limit), and cpu in cores over a 1 s sample against the limit;
- for the live slot: one health request now (`ok`, or what was wrong) and how long it took;
- with data: the volume's use and size, blocks and inodes, with ⚠️ at or above the registry's
  `data.warn` (default 85 %), and the age of the last local copy and off-site ship
  ([A full data volume](data.md));
- with egress or upstreams: open connections to the egress daemon against its cap of 256.

```
1a2b3c4d  11-09 14:02  0123456789ab  live
9f8e7d6c  11-08 10:15  fedcba987654  retired

now:
slot a (idle): release 9f8e7d6c sha fedcba987654 · exited · started 2026-11-08T09:15:02Z (1.2 d ago) · restarts 0 · last exit 0 at 2026-11-09T13:02:40Z (1.0 d ago)
slot b (live): release 1a2b3c4d sha 0123456789ab · running · started 2026-11-09T13:02:21Z (1.0 d ago) · restarts 0
  memory 99 MiB now, peak 101 MiB, limit 768 MiB · memory.events oom 0 oom_kill 0 max 0
  pids 18 now, peak 24, limit 128 · pids.events max 0 (forks refused at the limit)
  cpu 0.02 cores (1 s sample) of 1
  health /healthz now: ok in 11 ms
data: 49.2 MiB used of 1.9 GiB (3 %), inodes 1 %
backup: local copy 0.8 h ago, last ship ok, off-site 0.8 h ago
egress: 0 open connections (cap 256)
```

### `huta log <release>`

The **last 50 events** of one release, oldest first: `MM-DD HH:MM:SS  kind  message`.

```
11-09 14:02:10  planned            myapp/prod 0123456789ab
11-09 14:02:10  submitted-by       from devbox (pull)
11-09 14:05:40  button             Deploy pressed in Telegram
11-09 14:05:41  approved           approved with the Telegram button
11-09 14:05:41  running            starting slot b on 127.0.0.1:18301
11-09 14:05:44  live               live on slot b
11-09 14:05:58  public-ok          https://myapp.example.org/healthz reports 0123456789ab
```

### `huta logs <project> <target>`

The target's container output (stdout and stderr), redacted by the host. Options:

| option | meaning |
|---|---|
| `--since` | `90s`, `15m`, `1h`, `2d` ago, or a UTC time `2026-11-25` / `2026-11-25T10:00[:00]`; default `1h` |
| `--until` | the same forms; default now |
| `--grep` | a plain substring, case-insensitive, at most 200 characters (no regex) |
| `--tail` | the last N matching lines, 1..5000; default 500 |
| `--slot` | `a`, `b`, `live` or `previous` (the other slot) |
| `--release` | one release's lines (8 hex) |
| `--job` | a job's output instead of the slots' (only if the host sets `logs.jobs = true`) |
| `--component` | one component's lines, on a target with several |

One line per output line, oldest first, times in UTC:
`<time> slot-<a|b> <release> <out|err> <text>` (or `job:<name>` instead of the slot).
A first line names the range and filters; a line in `‹…›` says when lines were left out (more
matches than `--tail` or the answer size of about 900 KB, a scan stopped after 20 s, or the
oldest hour still kept). Output with no newline is cut at 64 KiB, a line at 8192 characters.

```
myapp/prod logs 2026-11-25T09:00:00Z .. 2026-11-25T10:01:00Z (UTC), slot b
2026-11-25T09:58:01.204113Z slot-b 1a2b3c4d out listening on :8080
2026-11-25T09:59:12.880042Z slot-b 1a2b3c4d err fetch failed: token=‹redacted›
```

What you get and what you don't:

- **A slot that never became healthy** keeps its output: a release that ends
  `nothing-activated` or `needs-human` records the slot's state in `huta log <release>`
  (`slot-state`: exit code, OOM kill, restarts) and its lines are readable at once with
  `--slot` and `--release`.
- **Releases and slot swaps don't lose lines**: the host stores them every minute and right
  before it recreates a slot container.
- **Kept** 7 days and 200 MB per target by default (the host can set other values), and a
  host-wide cap; the oldest hours go first.
- **Redaction is a gate, before `--grep` and before any cut:** every live secret value of the
  host and every value replaced or removed in the last 30 days, also as parts (list entries,
  `k=v` values such as cookie pairs, every URL `user:pass@` inside it and its password) and as
  URL-encoded, JSON-escaped and base64 forms. Parts shorter than 8 characters are not redacted
  on their own, except `:pass@` and `user:pass@` (any length from 3), a bare `user:pass` (from
  6) and the base64 of `user:pass`.
  Lines holding one of the project's `log_drop` strings (host registry) are never stored.
  It is a second layer: don't print secrets.
- Every read is recorded on the host (who, which filters, how many lines, never the lines).
- Only stdout and stderr: a container has no syslog socket, so log to stdout.

### `huta egress-log <project> <target> [--since 1h] [--until …]`

What the egress proxy refused for this target, per minute: `<minute> <count> <what and why>`,
for example `api.example.com:443 is not on the allowlist`, `… resolves to a non-public
address`, `upstream vpn-exit unreachable: ConnectionRefusedError`, `too many open
connections`. A name that is not on the allowlist is shown masked (its last two labels and a
hash), since an app could put data in a name. No paths or payloads. At most 8 days at a time.

### `huta traffic <project> <target> [--since 1h] [--until …]`

An edge summary from the target's access log: per minute, requests by status class
(`2xx 41  4xx 2  5xx 1`), then each 5xx with its time, status, duration and method. A `502`
means the slot didn't answer. No client addresses, paths, queries or headers. Needs
`access_log = true` (the default).

### `huta crashes <project> <target> [--since 1d]`

`--since` looks back at most 90 days (the other reads: 8).

Crash reports from the host's Bugsink for the target's Bugsink project (the host registry's
`crashes`), newest first, at most 20 issues: type and message, count, first and last seen,
then the newest event's release, environment and stack trace (up to 80 lines). Redacted like
logs. The DSN is the owner's: send it as a secret only when the owner says so.

### `huta diag <project> <target> <name>`

Runs a `[[diag]]` of the live release ([Runtime](runtime.md#diagnostics)): no network, no
secrets, the data's last backup copy read-only. Prints one line with the exit status,
duration and the copy's age, then the output. Exits 1 when the diagnostic did.

### `huta data du <project> <target> [DIR] [--depth N]` / `huta data ls <project> <target> [DIR]`

What fills the target's data volume, read-only (request op `data`). `du`: the directories under
`DIR` (default: the top of the volume) to `--depth` levels (default 2; at most 3, or 4 where the
registry's `data.browse = "files"`), the 40 largest, each with allocated bytes, apparent bytes
and file count for its whole subtree; hard links counted once. With `browse = "files"` also the
20 largest files. `ls` (only with `browse = "files"`): up to 500 entries of one directory,
largest first, with type, allocated size, modification time (UTC) and name. With `browse =
"off"` both are refused.

The walk runs on the host as the app's user, confined to the volume (no symlink followed, no
file opened). Names pass the log gate, and control and bidi characters show as `\u…`. A walk
stops at 200 000 entries or 20 s; the answer then starts with `AT LEAST:` and the client adds a
note on stderr. Directories in the live release's `cleanable` list are marked `[cleanable]`,
and a line sums what they hold. [A full data volume](data.md) has example output and what to
do next.

### `huta data rm <project> <target> PATH… [--dry-run]` / `huta data prune <project> <target> DIR --older-than 14d [--name GLOB] [--dry-run]`

Frees room on the live data volume: at once and without a tap inside the `[state] cleanable`
directories of the **live** release; anywhere else, as a plan the owner approves (below).
Request op `data`, actions `rm` and `prune`. `rm`: up to 100 paths; a cleanable directory itself is emptied and kept, any other
directory is removed with its content, anything else is removed as itself (a symlink is never
followed). `prune`: below `DIR`, the regular files and symlinks older than `--older-than`
(mtime; `90m`, `36h`, `14d`; 1h..3650d), only names matching `--name` when given (shell-style,
case-sensitive, at most 64 characters, no `/`), then the directories left empty; `DIR` stays.
`--dry-run` counts and removes nothing: use it first.

The answer: files and directories removed, bytes unlinked (allocated), free space before and
after, paths that weren't there, errors by kind, and notes (hard links; files still held open
by a running process, whose room comes back only at a restart). A run is refused whole when
its paths mix cleanable and other directories (`a request can't mix them`), without
`data.maint` in the registry, while a release, backup or job of the target runs (`busy: …; try
again`), or while another data command of the target runs, or for a path starting with
`lost+found`. The same path twice, or
one inside another, counts once. One call stops at 500 000 removals or 20 s and says so (`run
it again to go on`; the client adds a line on stderr); running the same command again goes on.
The owner gets a `🧹` Telegram notice for a run that unlinked something, with the bytes
unlinked and the free-space change (at most one per target per 10 minutes, the rest summed),
and one when the host had to kill a run (`interrupted (timeout), totals unknown`). Exits 1 on a refusal. [A full data volume](data.md#5-cleanable-directories)
has the rules and example output.

**Outside cleanable** (every path outside; the registry's `data.rm`, default on): nothing is
deleted at once. The host walks the paths as the app's user and lists every entry it would
delete in a manifest (at most 20 000, else `narrow it`), and the answer is
`PLANNED: plan <id> asks the owner to delete N files and M directories, …` with the manifest's
hash (and `"plan": "<id>"` in the JSON; the client adds a line on stderr). The owner approves it
with one tap (`🗑 DATA DELETE`, 30 minutes). Then the site stops, the entries that still match
are copied aside on the host, only those are deleted, and the site starts again. `--dry-run`
walks and makes no plan. One open plan per target; refused without `[backup]` on the host
(`nowhere to copy the files aside; ask the operator`). [A full data
volume](data.md#9-deletes-outside-cleanable-the-owners-tap-and-an-undo) has the whole flow.

### `huta data runs <project> <target>`

The target's delete plans outside cleanable, newest first (request op `data`, action `runs`):
id, when, state (`planned`, `approved`, `applied`, `failed`, `needs-human`, `rejected`,
`superseded`), the box, the request and its counts, then the outcome line (`deleted N files and
M directories (… unlinked, free space +…); K changed and skipped, J missing; undo: huta data
undo <id> (until …)`) and until when the undo copy is kept. Then the target's recent `data-rm`
/ `data-prune` events (cleanable runs, dry runs and refusals), then its `[[maint]]` runs with
their outcomes, then its grow plans (`huta data grow`) with theirs. Read-only.

### `huta data grow <project> <target> <size>`

Asks the owner to grow the target's data volume to `<size>` (the new total, `12g` or `1536m`;
request op `data`, action `grow`, field `size`). Refused unless the volume is mounted, the
registry's `data.grow` is on, `<size>` is at least 64 MiB larger than the volume and at most
`data.grow_max`
(default 64 GiB), the host disk could hold every volume full plus the host's reserve (10 GiB by
default), no other grow plan of the target is open, and the target had fewer than 3 grow
requests in 24 hours. Answers with the plan id:

```
$ huta data grow shop prod 12g
shop/prod data grow 12g
PLANNED: plan 4c1d9e2a asks the owner to grow the volume 2 GiB → 12 GiB (it can't be shrunk later)
host disk: 252 GiB free, needs 22 GiB with the 10 GiB reserve
the owner approves it in Telegram within 30 minutes (or huta approve 4c1d9e2a on the host); see it with huta data runs shop prod
on approval the volume grows online: the site keeps running
```

The owner gets a `💾 DATA GROW` message with ✅ Grow / ❌ Reject (30 minutes). On approval the
host checks again, records the size and grows the image, loop device and filesystem online;
the site keeps running. The outcome is in `huta data runs`. A volume never shrinks. [A full data
volume](data.md#11-the-volume-is-too-small-ask-to-grow-it) has the whole flow and the refusals.

### `huta maint <project> <target> [<name> [--wait] | --result <id>]`

The live release's `[[maint]]` (request op `maint`; [Contract](contract.md#maint)):

- `huta maint <p> <t>`: each entry with its argv, timeout and room; whether boxes may run them
  (`data.maint`), how many of the day's runs are used (`data.maint_per_day`), whether output
  reaches the box (`data.output`); then the recent runs with their outcomes. Read-only.
- `huta maint <p> <t> <name>`: runs that entry **on the live data volume**, with no tap (the
  owner approved the command with the release). The answer comes at once, with the run id;
  the host then stops the site, pins a copy (undo for 7 days), runs the command without network
  or secrets, and starts the site again. `--wait` polls every 10 s until the run ends and prints
  its outcome (exit status 0 only for `applied`). Refused while the volume is above 98 % full
  unless the entry's `room` fits the free space (above 98 % of its inodes unless `room = "0"`), above the day's cap, without `data.maint`,
  while another data operation runs, a release or data operation was interrupted, or without
  `[backup]` on the host.
- `huta maint <p> <t> --result <id>`: one run's outcome: `applied` with the exit code, time and
  free-space change, `failed` (nothing ran), `needs-human` (cut off; the site is stopped until
  the operator decides) or still running. The output only where the operator set
  `data.output = true`; otherwise it stays on the host. Exit status 0 only for `applied`.

Writing one, the outcomes, the undo and every refusal: [A full data
volume](data.md#10-maint-the-repos-own-code-on-the-live-volume).

### Services huta doesn't run (`legacy`)

When the host registry lists `[legacy.<name>]` for your project, `huta logs <project> <name>`
reads that service's journal (`--since`, `--until`, `--grep`, `--tail`; no slots or releases)
and `huta crashes <project> <name>` its Bugsink project. Its own env file's values are
redacted too; if the host can't read that file, nothing is shown. Read-only: huta never
changes that service.

### `huta jobs <project> <target>`

The live release's jobs (schedule, timeout, `after each release` when set, next run) and the
outcomes of the last 20 runs, newest first: `MM-DD HH:MM  kind  message`, where kind is
`job-ok`, `job-fail` or `job-queued` (started after a release). Exit status, duration and peak
memory against the limit (`OUT OF MEMORY` if the kernel killed in it) only; a job's output
stays on the host (`huta logs --job <name>` reads it where the host allows it). Read-only: there
is no dev-side way to run a job.

```
pulse                    *-*-* *:25:00            timeout 600 s · after each release · next Mon 2026-11-09 10:25:40 CET
rotate                   *-*-* 03:10:00           timeout 600 s · next Tue 2026-11-10 03:10:12 CET
last runs:
  11-09 09:25  job-ok     pulse: exit 0 in 5 s · peak 412 MiB of 768 MiB
  11-09 08:40  job-queued pulse: after the release
```

### `huta secret set <project> <NAME>` / `huta secret import <project> NAME… --from <file>`

Sends a value for a secret the host registry already lists for the project (request op
`secret`, over the box's own transport; the box must be in the project's `boxes`). `set` reads
the value from stdin (not echoed on a terminal; one trailing newline is dropped); `import`
reads named keys from an env file (`KEY=VALUE`, comments, `export `, simple quotes) and sends
one request per name. Never put a value on the command line.

The host **stages** the value (root-only, never answered, logged or shown) and answers:

```
API_TOKEN staged for myapp (used by prod). It goes live with the next release of prod the owner
approves; its plan lists it. With no code change, submit the live commit again.
```

The next plan for a target that uses the name lists
`🔑 new value for secret API_TOKEN, sent by a dev box 11-09 14:02; it goes live with this release`
(plus `and also reaches <targets>` when other targets use the name),
and the value replaces the live one only when the owner approves that plan. If that release
then ends `nothing-activated` or `rolled-back`, the old value is live again and the new one is
staged again (the release's log says so). Refusals: a name the registry doesn't list (`myapp
has no secret API_TOKEN in the host registry; ask the operator to add the name`), an empty
value, more than one line, a control character, or over 8192 characters (a multi-line secret,
such as a PEM key, is set by the operator on the host). While a release of the project is
applying values, the host answers `a release of myapp is applying secrets right now; send the
value again in a few minutes`. There is no way to read a value back.

### `huta env …`: a target's own env, without the operator

Variables for one target that the host registry doesn't list (a page password, an API key,
twenty settings at project start), set from this box (request op `env`; the box must be in the
project's `boxes`, and the target's `box_env` is on unless the operator turned it off). Only
the target's public component gets them, as environment variables; jobs, `[migrate]`, diag
and other components don't.

```
huta env set     <project> <target> NAME [NAME…] [--apply]   # values on stdin, one line each, in order
huta env import  <project> <target> --from <env file> [NAME…] [--no-apply]   # every key, or the named ones
huta env rm      <project> <target> NAME… [--apply]
huta env discard <project> <target> [NAME…]                  # drop staged edits; live stays
huta env list    <project> <target>                          # names: live / staged, when, bytes; never values
huta env apply   <project> <target>                          # plan the live release with the staged edits
```

Values never go on the command line: `printf '%s\n' "$PASSWORD" | huta env set myapp prod
PAGE_PASSWORD` (a terminal asks without echo), or `--from` a file that is not in the repo. The
host **stages** each edit (never answered, logged or shown) and nothing changes until a release
of that target the owner approves: `--apply` (and `import` by default) asks for one at once
(`apply` plans the live release again with its images already on the host: no pack, no push;
gates as for a submit), or the edits ride your next `huta submit`. One plan, one tap, for the
whole batch. The plan lists names only:
`🔑 box env of prod: +PAGE_PASSWORD ~API_KEY −OLD_FLAG, staged 11-09 14:02; it goes live with
this release (the public component only)`. If that release ends `nothing-activated` or
`rolled-back`, the old env is back and the edits are staged again.

Rules (refused whole, nothing staged): a name the host registry uses for any target of the
project, one huta sets (`DATABASE_URL`, `SENTRY_*`, `MATOMO_SITE_ID`, `HUTA_*`, proxy and loader
variables), a canary, or an operator secret's name; a value that is empty, more than one line,
has a control character or is over 8192 characters; more than 64 names or 128 KiB of values
per target. `import` refuses a file with a line it can't read, a key twice, quotes that don't
close at the end of the line, or ` #` in an unquoted value (put comments on their own lines). A
value too large for one request as JSON (16 KiB; non-ASCII characters count six bytes) is set by
the operator. A large import is checked whole first, then sent in parts; if a part is lost, run the same command again
(what is already staged is skipped). `rm` only removes a live name (`discard` drops a staged
edit). A plan made before more edits were staged still applies exactly what it listed; the
rest waits for the next release.

**When the target is full** (64 names or 128 KiB), `huta env list` shows each name's size
and what the target uses, counting staged edits. To free room, `huta env rm` the names you no
longer need: a staged removal counts as gone at once, so you can stage the new values
right after and one apply takes both (`huta env rm myapp prod OLD_A OLD_B`, then
`huta env set … --apply`). `huta env discard` drops staged edits you no longer want. Old values
the host keeps for a while after a change (for redaction) don't count.

### `huta snapshot …`: a sanitized copy of a target's data

A copy of the target's data made by the repo's own `[[snapshot]]` command
([contract.md](contract.md#snapshot)) from the last backup copy, without network or secrets,
checked by the host, and sent to this box only after the owner approves that exact file.
Needs the box in the project's `boxes` and `snapshot` on the target in the host registry.
Delivery works on the **pull** transport; over push, `request` is refused (push delivery is
*planned*), while `list`, `status` and `rm` work.

```
huta snapshot request <project> <target> <name> [--reason "…"] [--wait]
huta snapshot list    <project> <target>
huta snapshot status  <project> <target> <id>
huta snapshot get     <project> <target> <id> [--out file]
huta snapshot rm      <project> <target> <id>
```

- **`request`** (op `snapshot`) asks for the snapshot `<name>` the live release declares and
  prints its id (8 hex). `--reason` is shown to the owner as `box says: …`: one line, at most
  200 printable characters, no control or bidi characters; secret values in it are redacted.
  With `--wait` it keeps polling until the snapshot is delivered or ends (up to 45 minutes).
  This box asking again for the same target and name while one is open gets the same id
  (another box is refused while one is open). Refused
  before anything is made (and not counted against the daily limit): the target allows no
  snapshots, nothing is live, the live release doesn't declare the name, there is no backup
  copy or it is older than the host's `max_age`, a bad reason, or (pull) the host has no
  `owner_gid`. One open snapshot per target, and at most `per_day` accepted requests per target
  and day, failures included.
- The host then prepares it (sanitize, `check`, validation, packing; this can take minutes),
  and asks the owner with a `📦 DATA SNAPSHOT` message and ✅ Send / ❌ Reject. The owner has 30
  minutes.
- **`status`** / **`list`** (ops `snapshot-status`, `snapshot-list`) show only huta's own facts:
  id, name, state, when it was asked for, a refusal code, size, sha256, and once delivered the
  file's path under the outbox and when the host deletes it; once deleted, when it was.
  `list` shows this box's snapshots of the target only.
- **`get`** (pull) copies the delivered file from your outbox mount, checks its size and
  sha256 against `status`, and writes it 0600 through a temp file. It never writes over an
  existing file. Without `--out`, the file keeps its own name in the current directory.
- **`rm`** (op `snapshot-rm`) deletes the host's copy now (an open one is rejected first).
  Otherwise the host deletes it after the registry's `keep` (default 24 hours).

States: `preparing`, `ready` (waiting for the owner), `approved`, `delivered`, then `deleted`;
or `failed`, `rejected`, `expired` (not approved within 30 minutes), `needs-human` (the
host couldn't clean up; the operator's turn). Refusal codes: `sanitize-failed`,
`check-failed`, `timeout`, `shape` (something other than plain files and directories with
safe names), `too-big`, `secret-found`, `secrets-unreadable`, `no-backup`, `too-old`,
`not-declared`, `no-room`, `no-outbox-room`, `delivery-failed`, `start-failed`,
`interrupted` (the host stopped mid-way), `removed` (the operator removed it), `error`. You never get the command's output, file names from inside
the snapshot, or which secret was found: they could carry data the owner never approved. The
operator can read them with `sudo huta snapshot show <id>`.

The delivered file is `<outbox>/snapshots/<id>/<project>-<target>-<name>.tar.gz`, readable by
the dev user's group. Every agent that runs as that user can read it, also ones working on
other projects. Delete your own copies when you are done; huta can't see them.

### Answers

Each answer is one JSON object: `{"v": 1, "id": "<request id>", "ts": <unix>, "ok":
true|false, ...}`. `id` is `null` when the host could not parse the request. The client refuses
an answer whose id is not its request's. On `ok: false` the field `error` holds the reason.
Submit answers carry `release`, `state` and `text` (the plan). Push answers are exactly one
JSON line on the ssh connection; pull answers are `<outbox>/<id>.json`, kept up to 7 days.

## Release states

| State | Meaning |
|---|---|
| `planned` | verified and planned; waits for approval (30 min). Expiry is applied on the next approve attempt, so an old plan can still show `planned` |
| `approved` | approved; the recipe is about to run |
| `running` | the new slot is starting; no traffic yet |
| `live` | serving traffic |
| `retired` | was live, replaced by a newer release |
| `rejected` | the owner said no (Reject button or `huta reject`) |
| `superseded` | not approved in time, or prod or host config changed before approval: submit again |
| `nothing-activated` | **outcome:** traffic was never switched to it. If an earlier release was live it still serves; on a first deploy the site still answers 503 `not released yet` (or an adopted site's old config still serves) |
| `rolled-back` | **outcome:** it went live, its public checks failed, and huta switched traffic back to the release before it (or to an adopted site's old config) |
| `needs-human` | **outcome:** the operator must decide or repair (`huta log <release>` says why; `huta reconcile` repairs state from what the vhost routes to) |

Every **approved** release ends in one of four outcomes: `live`, `nothing-activated`,
`rolled-back`, `needs-human`. A submit refused before planning creates no release; a plan that is never
approved stays `planned` or becomes `superseded` (or `rejected`).

## Host side (operators, as root)

You, the agent, cannot run these. They are listed so you can tell the human exactly what to do.

| Command | Does |
|---|---|
| `huta check` | validate `/etc/huta/huta.toml` and every `projects.d/*.toml` (no shared uids, ports or hosts) |
| `huta edge <project> <target> [--apply\|--now]` | certificate, vhost, Cloudflare per-host SSL rule, and a proxied A record for hosts with no address record (A/AAAA/CNAME); dry run by default. `--apply` makes an edge plan, applied by `huta approve <id>`; `--now` applies at once (for the console; recorded) |
| `huta import-dev <project> <ref>` | import `huta-build/<project>:<sha12>` from the dev box by hand |
| `huta submit <project> <target> <sha> <image> [--image <name>=<image> …]` | verify and plan by hand (`--image` for every image of a project with several) |
| `huta show <release>` | print a plan |
| `huta approve <id> [--via cli\|telegram\|rollback-button] [--confirm-data-loss]` | re-check everything and run the release, or apply an edge or restore plan, or start a data delete plan (its own unit `huta-dataop_<p>_<t>`; the command answers when the unit holds its lock). `--via telegram` is what a button press runs (as a transient systemd unit), `rollback-button` what a ↩️ press's one-tap rollback runs; they only change how the approval is recorded. A restore plan needs `--confirm-data-loss` on the CLI |
| `huta reject <release>` | reject a planned release |
| `huta rollback <project> <target>` | **plan** a release of the previous image; it then needs `huta approve`. Refused when that code can't run on the data's current schema (its `runs_on` lacks it): then `huta restore` |
| `huta postgres <project> <target> [status\|upgrade]` | the target's database: what runs, its schema, whether an upgrade is pending; `upgrade` **plans** applying a changed image, version or limits (the site is down meanwhile: the app stops, a dump is pinned, the new server starts, restored from the dump when the version changed; any failure puts the old one back). huta never applies such a change by itself |
| `huta external <project> <target> [status\|rollback <name>]` | what releases published to Cloudflare; `rollback` **plans** going back to the deployment before the last one (the host target doesn't change) |
| `huta restore <project> <target> --to <release>` | **plan** putting the data back to the restore point pinned before the migration that left a schema `<release>` runs on. Every write since that point is lost, and the plan says so first. Approve with `huta approve <id> --confirm-data-loss` (or the Telegram button). The target stops and stays stopped; a release of `<release>`'s code is then planned for approval |
| `huta reconcile <project> <target>` | repair state from what the vhost actually routes to |
| `huta status [project] [-n N]` | recent releases on the host (default 20); without a project, then a `disk` line for each huta disk in trouble: `disk <path>: 7.9 GiB free, under the 10 GiB reserve: huta grows no volume until space is freed`, or `disk <path>: 28 GiB free; the data volumes may still grow into 22 GiB, plus the 10 GiB reserve: overcommitted` |
| `huta status <project> <target> [-n N]` | that target's releases, then its containers now (as on dev) |
| `huta logs <project> <target> [options]` | the target's logs, same options and redaction as on dev; collects first, so it is up to the moment |
| `huta egress-log` / `traffic` / `crashes <project> <target> [--since …]` | as on dev |
| `huta monitor status\|ensure <project> <target>` | monitoring hooks: what is wired up for the target (a Bugsink project and its DSN, a Matomo site, a healthchecks check), and `ensure` makes what is missing. Failures are events, never release outcomes. `status` also shows the last probe |
| `huta watch <release>` | the release's watch window: state, sources, reasons, how many answers each source gave, and whether unattended releases of the target are blocked. `--ack` (root on the host) acknowledges its `degraded` / `unknown` verdicts and ↩️ presses |
| `huta monitor tick` | run every minute by `huta-monitor.timer`: gives a waiting plan whose Telegram message or buttons didn't get there another try; and (only with `[monitoring]`) probes the public health URL of every target with `monitor.uptime` (`ok: true` and the live sha), keeps the last 60 results, records `probe-down` / `probe-up` events, and pings healthchecks checks when configured; and, with or without `[monitoring]`, reads each mounted data volume's blocks and inodes (in a child with a 5 s deadline) and sends the owner one `💾` Telegram message (event `data-warn`) when one crosses the registry's `data.warn` (default 85 %), 95 % or 99 %; a level fires again only after use fell 5 points below it. The state is `<state>/monitor/data.json`, written before the message. It also sends the `🧹` sums of box `huta data rm|prune` runs whose 10-minute window is over (`<state>/monitor/data-clean.json`), supersedes delete plans (`data-rm`) not approved within 30 minutes, and removes the manifests and undo copies of delete plans that never deleted, and of applied ones after 7 days (event `data-undo`) |
| `huta secret list\|set\|rm _platform [NAME]` | the host's own tokens (`GITHUB_TOKEN`, `CLOUDFLARE_API_TOKEN`, `BUGSINK_TOKEN`, `HEALTHCHECKS_API_KEY`, `MATOMO_TOKEN`); `set` reads the value from stdin; containers never get them |
| `huta diag <project> <target> <name>` | as on dev; recorded with the operator's name |
| `huta logs-collect` | store new slot output of every target, then apply the size caps (run every minute by `huta-logs.timer`) |
| `huta snapshot list\|show\|rm\|sweep [id \| project [target]]` | data snapshots for dev boxes: the records (`show` adds the refusal's detail and the command's output, for the host only), and the sweep that expires, deletes and cleans up after them, and finishes a delivery a crash interrupted (run hourly by `huta-snapshot.timer`). `rm` rejects an open one first |
| `huta snapshot prepare <project> <target> <name>` | make a snapshot on the host from the last backup copy of a data volume: the live release's `[[snapshot]]` command, then its `check`, no network or secrets; the result is validated (only plain files and directories, safe names, size caps, no secret or canary value in it) and packed. Refused with a code that says why |
| `huta snapshot export <id> --out FILE\|-` | the operator's own copy of a ready snapshot (hash checked; recorded). It bypasses the owner's tap, like `huta data export`. A box's snapshot goes to the box with `huta approve <id>` (or ✅ Send), never this |
| `huta approve <id>` / `huta reject <id>` (snapshot) | send a snapshot a box asked for, or refuse it. Approve re-checks the registry, the box, the secret sources and the file's hash, then delivers (pull: the box's outbox); reject deletes it. Neither takes the target's lock |
| `huta log [release] [-n N]` | events (default 50) |
| `huta intake` | pull: process the inbox (run by `huta-intake.service`, triggered by `huta-intake.path`) |
| `huta push-request` | push: one request from `huta-ssh` (run by `huta-push.socket`). A refused request is answered and exits 0; only a huta error fails the unit |
| `huta enroll <box> --from <ip> --pubkey '<key line>'` | push: create or update a box (user `huta-<box>` in group `huta-push`, its key pinned with `from="<ip>"`, its registry login), restart the registry, print the client settings as one JSON line for `install-client.sh --settings`. Re-run to replace the key |
| `huta revoke <box>` | push: remove the box's user, its key and its registry login; restart the registry |
| `huta client-bundle` | write the client (`install-client.sh` + `src/huta`) as a `.tar.gz` to stdout: `ssh <host> sudo huta client-bundle \| tar -xz` |
| `huta press` | one Telegram button press from the relay plugin (run by `huta-press.socket`); checks owner, chat, secret, expiry, then approves (`--via telegram`) or rejects. A refused press (stale, reused, not the owner) exits 0; a wrong relay peer, bad config or huta error fails the unit |
| `huta secret list <project>` | secret names, when each was set, which the registry needs but are NOT SET, and which have a new value from a box waiting for an approved release; never values |
| `huta secret set <project> <NAME>` | set one secret; the value is read from stdin (not echoed on a terminal). Drops a value a box staged for that name |
| `huta secret import <project> NAME… --from <env file>` | copy named keys from an existing `.env` (without names: every secret the registry lists); drops staged values for those names |
| `huta secret rm <project> <NAME>…` | remove secrets (live and staged) |
| `huta secret discard <project> <NAME>…` | drop a value a box staged, keep the live one (a plan that listed it can no longer be approved) |
| `huta env list\|rm\|discard <project> <target> [NAME…]` | a target's box env (names a box set for that target's own env; never values): `list` shows each name live or with an edit staged, its size, and what the target uses of its caps; `rm` stages a removal that goes with the next release of the target the owner approves (with `box_env = false` it removes at once, since plans refuse until the store is empty); `discard` drops staged edits and keeps what is live. The box side is `huta env` on dev |
| `huta data status <project> <target>` | volume size, use, mount, last local and off-site backup. After an approved `huta data grow` the size says so: `12g (grown by plan <id> on <date>; the registry says 2g)` |
| `huta data ensure <project> <target>` | create, mount or grow the volume to its size: the registry's `data.size`, or a larger size the owner approved with `huta data grow` (a release does it too; it also finishes a growth that was interrupted). Refused when the disk can't hold every volume full plus `[disk] reserve` |
| `huta data grow <project> <target> <size>` | as on dev: a `data-grow` plan the owner approves (no rate exemption for the operator); approve it with `huta approve <id>`. The approved size goes to `<state>/data/<p>/<t>.grow.json` (root 0600) before the image changes; the registry file is never rewritten, and `ensure` removes the grow file once the registry's `data.size` is at or above it |
| `huta data import <project> <target> <dir>` | copy a directory into the volume (nothing of the target may run), set ownership, back it up |
| `huta data export <project> <target> [path…] > out.tar` | a tar of the last backup copy (or parts of it) |
| `huta data du\|ls <project> <target> [DIR] [--depth N]` | as on dev, without the registry's `browse` limit: `ls` and the largest files always, `--depth` up to 4. Recorded as `data-du` / `data-ls` with `host` |
| `huta data rm <project> <target> PATH… [--dry-run]` / `huta data prune <project> <target> DIR --older-than 14d [--name GLOB] [--dry-run]` | the operator's delete: like a box's, but anywhere in the volume (no `cleanable` needed, no `data.maint`), still as the app's user, confined to the volume, never following a symlink, under the target and data locks. A cleanable directory named itself is emptied and kept; `prune ''` works on the whole volume (`lost+found` skipped; a path starting with `lost+found` is refused). A call may take 120 s (a box's: 20 s). Recorded as `data-rm` / `data-prune` with `host`; no `🧹` notice. No undo: `--dry-run` first. (A box's delete outside `cleanable` is a plan with an undo instead) |
| `huta data runs <project> <target>` | as on dev: the target's delete plans, their outcomes and undo copies, the recent rm/prune events, the maint runs and the grow plans |
| `huta maint <project> <target> [NAME]` | as on dev: list the live release's `[[maint]]` and recent runs, or run one (the same checks, unit, copy and container; no grant, transport or day cap for the operator). Answers at once with the run id |
| `huta data result <id>` | a maint run's outcome and its output (through the log gate; kept 24 hours, root-only, under `<state>/maint/<id>/`), whatever `data.output` says |
| `huta data undo <id>` (a maint run) | put the whole volume back to the copy pinned before that run (`applied` or `needs-human`): under the target and data locks, the target marked stopped and its containers stopped, `restore_pin` of the run's recovery point comparing content (`rsync --checksum`), then the routed slot starts (unless `huta stop` had stopped it: the operator's stop marker is never replaced). Every write since the copy is lost. Interrupted once the restore began, the target stays stopped: run it again. The point is kept 7 days, then the monitor tick removes it (event `maint-undo`) |
| `huta data undo <id>` (a delete plan) | put a delete plan's files back (`applied` or `needs-human`): under the target and data locks, with every container of the target stopped, each file copied aside goes back where **nothing has that name now** (never replacing), with its mode (without setuid/setgid) and mtime, as the app's user; directories that are gone are made again. Prints what it put back and each path it skipped (`something has that name now`). Safe to run again. The copies are kept 7 days after the delete (`<backup dir>/<p>/<t>/undo/<id>/`), then the monitor tick removes them (event `data-undo`) |
| `huta data run-op <id> [--finish]` | hidden: what an approved delete plan's or a maint run's unit runs (`huta-dataop_<p>_<t>`; `--finish`: its `ExecStopPost`, which reconciles the target when the unit ended without an outcome), and an interrupted grow plan's recovery unit (`huta-datagrow_<p>_<t>`, started by the monitor tick or reconcile). Not for people |
| `huta backup <project> <target>` | consistent copy, then the platform's ship command (the generated timer runs it on the target's schedule) |
| `huta job list <project> <target>` / `huta job run <project> <target> <name>` | the live release's jobs, next runs and recent results / run one now |
| `huta units <project> <target>` | rewrite the target's job and backup timers from the live release |
| `huta egress sync` | refresh the egress daemon's policy (releases do it too) and print it |
| `huta stop` / `start` / `restart <project> <target>` | stop the slots (the site answers 502), start the routed slot again, or recreate it with the current env and secrets |

CLI approve and reject retire the release's Telegram buttons.
