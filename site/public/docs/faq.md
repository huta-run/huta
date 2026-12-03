# FAQ: refusals and questions

Host refusals reach you as `refused: <ExceptionType>: <message>`. Client errors start with
`huta: `. The messages below are the exact strings (with example values). A refused submit
creates no release; fix the cause, commit, push, `huta pack`, `huta submit <target>` again.

## `app.toml` refusals

**`ConfigError: app.toml: components.web has unknown keys ['order'] (top-level keys must come before the first [table])`**
`order` is written after a `[table]` header, so TOML put it inside that table. Move it above the
first `[...]` line. (The same message names any other unknown component key.)

**`ConfigError: app.toml: schema must be 1`** / **`ConfigError: app.toml: project must be 'myapp'`**
Either the key is missing or wrong, **or** it sits below a `[table]` header (the same TOML
pitfall: a misplaced `schema` or `project` shows up as this message, not as "unknown keys").
`project` must also equal the project name in the host registry.

**`ConfigError: app.toml: unknown top-level keys ['name']`**
Only `schema project order build images components state preflight smoke jobs external` exist.

**`ConfigError: app.toml: no components`**: add one `[components.<name>]`.

**`ConfigError: app.toml: top-level 'order' must list every component exactly once`**
`order` is missing, not an array, or does not match the `[components.*]` names.

**`ConfigError: app.toml: huta needs 1..8 [images.<name>] tables`**.

**`ConfigError: app.toml: images.web has unknown keys ['args']`**: only `dockerfile` and
`context`. **`ConfigError: app.toml: images.web.dockerfile is required`**.

**`ConfigError: app.toml: components.web.image must name one of [images]: ['web']`**
Set `image = "<the [images.*] name>"` in the component.

**`ConfigError: app.toml: [state] accepts only 'kind', got ['kind', 'path']`**,
**`ConfigError: app.toml: [build] accepts only 'test', got [...]`**: remove the other keys.

**`ConfigError: app.toml: 'preflight' is not supported by huta yet`** (also `external`),
**`ConfigError: app.toml: exactly one HTTP component is public`**: mark one `public = true`,
**`ConfigError: app.toml: components.web.upstream_api is not supported yet`**:
the project needs a feature that is planned. Do not delete the need to get past the check; tell
the human.

**`ConfigError: app.toml: state.kind must be "none" or "data"`**: `sqlite`/`postgres` are not
kinds; an SQLite file on a `data` volume works.

**`ConfigError: app.toml: [state] kind = "data" needs components.web.data`** /
**`components.web.data needs [state] kind = "data"`**: set both, or neither.

**`ConfigError: app.toml: components.web.data must be an absolute path like /data (not a system directory)`**:
for example `/data` or `/var/lib/myapp`; not `/`, `/tmp`, `/etc`, `/usr`, `/run`, ….

**`ConfigError: app.toml mounts data at /data, but the host registry gives myapp/prod no data`**:
the operator has to add `data = { size = "…" }` to the target. Give them the size you need.

**`ConfigError: secret API_TOKEN is not set: sudo huta secret set myapp API_TOKEN`**: the host
registry lists the secret but nobody has set its value. If you have the value, send it with
`huta secret set myapp API_TOKEN` (stdin) and submit again; otherwise tell the human that command.

**`ConfigError: myapp has no secret API_TOKEN in the host registry; ask the operator to add the name`**:
a box can send values only for names the registry already lists. Give the operator the name
(and which target needs it, or which job for `job_secrets`).

**`a secret value staged by a box changed since this plan was made; submit again`**: a new value
was sent after the plan was made, so the plan no longer says what would go live. Submit again.

**`a secret's live value changed since this plan was made; submit again`**: since planning, the
operator set a secret this target uses, or another target's release made a staged value live.
Submit again; the new plan is made against the current values.

**Can I set a secret from my box?** Yes, for a name the registry lists: `huta secret set
<project> <NAME>` with the value on stdin. It is staged and goes live with the next release
of a target that uses it, once the owner approves that release; the plan lists it. You can't
read a value back.

**Can I add a variable the registry doesn't list?** For one target's web container, yes:
`huta env set <project> <target> NAME --apply` (value on stdin) or `huta env import <project>
<target> --from <file>`. The owner approves it with one tap; the plan shows names only. Refused
names (`… the host registry already uses it`, `… huta sets it`, `reserved`) need the operator
or another name. `box env of myapp/prod: box_env is off for this target`: the operator turned
it off; ask them.

**`ConfigError: app.toml: smoke[0]: …`**: a check has a wrong key or value: `path` must start
with `/`, `status` is an int, `headers`/`request_headers` are tables of one-line strings,
`headers_absent` is a list of header names, and
`Host`, `Content-Length`, `Transfer-Encoding`, `Connection`, `X-Forwarded-*` can't be sent.

**`ConfigError: app.toml: jobs[0]: schedule 'every 5 min' is not a systemd OnCalendar expression`**:
use OnCalendar syntax (`hourly`, `*-*-* 03:10:00`, `*:0/15`); test with
`systemd-analyze calendar '<expr>'`. **`… fires more often than every 5 minutes`**: the minimum
interval is 5 minutes.

**`ConfigError: app.toml: maint compact: cmd[0] '/data/bin/compact' lies on the data volume (/data); a maint runs code from the image, never from the data`**:
`[[maint]]` runs code from the image only: put the script in the image and name it there
(`/app/bin/compact`), or name the interpreter (`["node", "scripts/compact.js"]`).
**`… cmd[0] 'bin/compact' is relative; give a command name (found in the image's PATH) or an absolute path`**:
a relative path would resolve against the working directory, which may be the data path.

**`ConfigError: app.toml: [[maint]] needs [state] kind = "data" (it runs on the target's data volume)`**:
maint is for data volumes; with Postgres, shrinking is SQL in a job or a migration.
**`ConfigError: app.toml: maint compact: component worker mounts no data (components.worker.data); a maint runs on the data volume`**:
name the component that mounts the data, or leave `component` out (the public one).
**`… [[maint]] is a list of at most 10 entries`**, **`maint[0]: name must be a unique lowercase name`**,
**`maint compact: cmd must be an argv list of 1..64 strings (no shell)`**,
**`maint compact.timeout: 45m is out of range`** (at most `30m`), **`maint compact.room ("0" for none): size like '512m' or '2g'`**,
**`maint[0]: keys are name, cmd, timeout, room, component`**: fix the entry as the message says
([Contract](contract.md#maint)).

**`RecipeError: sha256:…: the image declares VOLUME ['/data']`**: remove `VOLUME` from the
Dockerfile (and from base images you control). Persistent data is the target's data volume.

**`ConfigError: app.toml: web.port invalid`** / **`web.health invalid`**: port must be an int
1..65535; health a path matching `^/[A-Za-z0-9/_.-]*$`.

**`ExtError: GET /repos/example/myapp/contents/deploy/app.toml: HTTP 404`**
`deploy/app.toml` is not in the commit (or the registry's `app_toml` points elsewhere).

## Commit and CI refusals

**`ExtError: 0123456789ab is not on example/myapp main`**
The commit is on GitHub but not on `main`. Merge to `main`.

**`ExtError: example/myapp: compare 0123456789ab...main failed`**
GitHub does not know the commit: you did not push it.

**`ExtError: CI for 0123456789ab (push to main) is not green`**
Only when the target requires CI: among runs of the workflow whose top-level `name:` is `ci`,
for that sha, on a `push` to `main`, the **newest** is not `completed` with `success` (none yet,
still running, failed, a re-run in progress, or the workflow has another `name:`). Wait for it,
or fix it. A minimal workflow is in [start.md](start.md).

## Image refusals

**`RecipeError: sha256:4f2c9a1b0e7d: image runs as root (USER unset)`**
Add a non-root `USER` (numeric, e.g. `USER 20001:20001`) to the final stage.

**`RecipeError: sha256:4f2c9a1b0e7d: linux/arm64, expected linux/amd64`**
Build with `huta pack` (always `linux/amd64`), not plain `docker build`.

**`RecipeError: image labels don't name this project and a full sha; refused`**
Build with `huta pack`, which sets both labels.

**`ConfigError: image says 0123456789ab, request says fedcba987654`**
The image was built from another commit than `HEAD`. Run `huta pack` again, then submit.

**`RecipeError: docker save on devbox failed: ...`** (pull; the dev container's name appears
instead of `devbox`): the image is not in dev's Docker any more. Run `huta pack` again.

**`RecipeError: docker save on devbox took longer than 900 s`** (pull): the image is too big or
the dev box too slow. Make the image smaller.

**`RecipeError: image archive larger than 2 GiB; refused`**,
**`RecipeError: archive expands past 2 GiB; refused`**,
**`RecipeError: archive has more than 20000 entries; refused`** (pull): make the image smaller
(multi-stage build, slim base, fewer files).

**`RecipeError: archive entry '...' is sparse; refused`**, **`RecipeError: archive has '...' twice; refused`**,
**``RecipeError: archive entry '...' is not a plain relative file; refused``** (pull): the
`docker save` archive is malformed. Rebuild with `huta pack`; if it repeats, tell the human.

A refused submit untags the image the host imported; nothing is left behind to clean up.

**`RecipeError: image must be named huta-build/myapp:<12 hex>, got '...'`** (push) /
**`RecipeError: dev image must be named huta-build/myapp:<12 hex>, got '...'`** (pull): the image
name in the request is not the one `huta pack` makes. Do not hand-craft requests; use
`huta submit`.

## Host registry and edge

**`ConfigError: no project 'myapp' for box mybox`**: either the host registry has no entry, or
its `boxes` doesn't name this box (the host gives one answer for both, on purpose). Write the
registry request for the operator ([contract.md](contract.md)), or ask them to add your box to
`boxes`. `no release <id> for box mybox` from `huta log` is the same: a release of a project
this box isn't granted, or none at all.

**`ConfigError: myapp has no target 'staging' (targets: prod)`**: use one of the listed targets.

**``ConfigError: no valid certificate for myapp.example.org; run `huta edge myapp prod --apply` ``**
appears at approval: the operator must set up the edge first.

## Logs and status

**`ConfigError: myapp/prod: the host doesn't let boxes read its logs (logs.boxes = false)`**:
the operator turned box access off for that target; ask them.

**`ConfigError: myapp/prod: job output is not readable from a box (the host sets logs.jobs = true to allow it)`**:
`--job` needs the operator's `logs.jobs = true`; the slots' logs need nothing extra.

**`RequestError: bad since`** (also `bad until`, `bad slot`, `bad grep`, `tail must be 1..5000`):
times are `90s`, `15m`, `1h`, `2d` or a UTC time like `2026-11-25T10:00`; `--grep` is one line
of plain text up to 200 characters.

**`huta logs` shows `(no matching lines)` for a release that failed.** Widen `--since` (the
default is the last hour), or pass `--release <id>`: lines carry the time the app wrote them.
`huta log <release>` shows the slot's exit code and OOM kill as `slot-state`.

**`‹huta: earlier lines lost: Docker rotated its log before huta read it›`**: the app wrote
more than about 30 MB between two collections (one minute); log less.

**`ConfigError: myapp/prod has no Bugsink project (crashes = <id> in the host registry)`** /
**`this host has no [crashes] in huta.toml`**: the operator hasn't connected crash reports for
that target yet.

**`ConfigError: the live release has no diag 'db-check' (it has: …)`**: the name must be a
`[[diag]]` of the **live** release; a new one is available once a release with it is live.

**`ConfigError: a diag of myapp/prod is running; try again when it ends`**: one at a time.

**`ConfigError: /opt/… is not readable (…); its logs are not shown`**: a legacy service's env
file is needed to redact its logs; ask the operator.

**`ConfigError: at most 8 days at a time`**: narrow `--since`/`--until`.

**`status` says `now: not available`**: the host couldn't read the containers' state; the
release list above it is still right. Ask the operator if it persists.

## A full data volume

What each answer of `huta data du|ls|rm|prune` means ([A full data volume](data.md) has the whole story).

**`ConfigError: myapp/prod has no data volume (no data in the host registry)`**: the target
has no data volume, so there is nothing to read.

**`ConfigError: browse is off for myapp/prod (the registry's data.browse); ask the operator`**:
the operator turned `du` and `ls` off for this target, usually because its directory names are
users' data. Ask for `browse = "dirs"` and say why you need it.

**`ConfigError: huta data ls needs browse = "files" for myapp/prod (it is "dirs": directory sizes only); huta data du shows them`**:
file names aren't allowed on this target. `huta data du` still shows which directories are
large. If you need the names to act, ask the operator for `"files"`.

**`ConfigError: --depth must be 1..3 for myapp/prod (browse = "dirs")`**: use a smaller
`--depth`, or name a directory to start lower (`huta data du myapp prod uploads/originals`).
The limit is 4 with `"files"`.

**`ConfigError: --depth is for huta data du`**: `ls` lists one directory; leave out `--depth`.

**`ConfigError: the data volume of myapp/prod is not mounted; ask the operator (huta data ensure myapp prod)`**:
tell the owner. The operator mounts it with `huta data ensure`.

**`ConfigError: a data operation of myapp/prod is running; try again`**: one data read per
target at a time, and a second one is refused, not queued. Try again in a few seconds.

**`ConfigError: the data volume of myapp/prod did not answer in 25 s (a backup may have it frozen); try again in a minute`**:
a backup freezes the volume for a moment. Try again; if it persists, tell the owner.

**`ConfigError: uploads/x: no such directory`** (also `not a directory`): the path is relative
to the data path. Run `huta data du` one level up to see what is there.

**`ConfigError: uploads/x: the directory is or passes through a symlink; refused`** (also
`the directory leaves the data volume; refused`): the walk never follows a symlink and never
leaves the volume. Name the real directory.

**`ConfigError: uploads/x: the app's user can't read that directory`**: the walk runs as the
app's own user, so what the app can't read isn't shown. Fix the permissions in the app.

**`RequestError: bad dir: …`**: the directory broke the path rules: relative to the data path,
no leading `/`, no `.` or `..`, no empty component (`a//b`), components up to 255 bytes, at
most 1024 bytes in all. **`depth is for du only, 1..4`**: as it says.

**`ConfigError: this host's kernel has no openat2 (Linux 5.6 or later): huta data can't read the volume safely here; ask the operator`**:
the host can't confine the walk, so it refuses. Only the operator can fix this (a newer kernel).

**The answer starts with `AT LEAST: the walk stopped after 200 000 entries`** (or `20 s`):
every number is a lower bound. Name a smaller directory to get exact numbers.

**A name shows as `‹name withheld (log_drop)›` or `‹redacted›`, or has `\u202e` in it**: names
pass the same gate as logs. A name that holds a `log_drop` string or a secret value is hidden,
and control and bidi characters are shown escaped so that they can't fake the output.

**The data warning came, but `du` shows less than the warning said.** `du` counts what the
app's user can read, and hard links once. A deleted file that a process still holds open is
in neither, but keeps its blocks until that process ends (a release or `huta restart` frees
them). Inodes fill separately from blocks: `inodes 97%` means too many files.

### `huta data rm` and `huta data prune`

**`ConfigError: uploads/ is not in a cleanable directory of the live release (cleanable: cache/, logs/) and the other paths are: a request can't mix them (deletes outside cleanable need the owner's tap); send them apart. Nothing was removed`**:
some paths of the request are in cleanable directories (removed at once) and some aren't (a
plan the owner approves). Nothing of it ran. Send the cleanable paths in one request and the
others in another. Matching is by whole path parts: `cache/` doesn't cover `cache-old/`.

**I ran `huta data rm` and got `PLANNED: plan <id> asks the owner to delete …`**: every path
was outside the live release's cleanable directories, so nothing was deleted yet: the owner
gets a `🗑 DATA DELETE` message and approves it with one tap within 30 minutes. Follow it with
`huta data runs <project> <target>`. On approval the site stops briefly, the files are copied
aside and deleted ([A full data volume](data.md#9-deletes-outside-cleanable-the-owners-tap-and-an-undo)).
If the files are disposable and come back, declare their directory `cleanable` in a release
instead.

**`ConfigError: nothing is live for myapp/prod: cleanable directories come from the live release`**:
release first.

**`ConfigError: maint is off for myapp/prod (the registry's data.maint); ask the operator`**:
the operator turned box deletes off for this target. Ask, and say what you want to remove and
why.

**`ConfigError: busy: a release, backup or job of myapp/prod is running; try again`**: `rm` and
`prune` never run alongside a release, backup, restore, import or job of the target, and they
don't queue. Check `huta status` and `huta jobs`, then run the same command again.

**`ConfigError: a data operation of myapp/prod is running; try again`**: another `du`, `ls`,
`rm` or `prune` of the target is running. Try again in a few seconds.

**`ConfigError: a release of myapp/prod was interrupted; the operator runs huta reconcile myapp prod first`**
(also `a data import of myapp/prod was interrupted; …`): the target is between steps of
something only the operator can finish. Tell the owner.

**`ConfigError: a backup copy of myapp/prod is being rotated or pinned; try again in a minute`**:
a backup is publishing its copy right now. Try again.

**`ConfigError: the data volume of myapp/prod did not finish in 25 s (a backup may have it frozen); part may be removed: run it again to go on`**:
the host killed the run. Whatever it removed stays removed; the same command finishes the
rest. The owner gets `🧹 … interrupted (timeout), totals unknown`.

**`ConfigError: lost+found/x: lost+found is the filesystem's own; huta data never touches it`**:
a path whose first part is `lost+found` is always refused, for the operator too.

**`ConfigError: huta data prune needs --older-than (like 14d)`**, **`--older-than must be
1h..3650d`**, **`--older-than is an age like 36h or 14d`**: give an age such as `90m`, `36h` or
`14d`.

**`ConfigError: --name is a pattern for one name (like '*.log'): 1..64 characters, no / and no control characters`**:
`--name` matches the file's name only, never a path. Name the directory as `DIR` instead.

**`ConfigError: huta data rm needs a path below the top of the volume`**, **`RequestError: bad
path: …`**: name paths inside a cleanable directory, by the same rules as `bad dir` above.
**`RequestError: data rm takes no older_than`** (or another field): `--older-than` and
`--name` are for `prune`, `--depth` for `du`.

**The answer says `stopped at the budget (500 000 removals or 20 s); run it again to go on`**:
one call from a box does that much. Run the same command again; the next run goes on. If runs
remove nothing new, the directory holds too many entries to walk past in 20 s: name a smaller
directory.

**The answer says `some deleted files are still open by a running process`**: the files are
gone, but a process (usually your app: a log it writes to, a temp file it never closed) still
holds them open, so the room comes back only when it closes them or restarts. That is the next
release, or ask the owner for `huta restart`. Then fix the app: close temp files, reopen logs
when they rotate.

**The answer says `errors: 3 permission (the app's user can't remove them)`**: `rm` and
`prune` run as the app's user, so what the app couldn't remove stays. Other kinds: `symlink`
or `not a directory` (a path passes through a symlink or names a file as a directory; never
followed), `other filesystem` (never crossed), `changed` or `not empty` (the app wrote there
meanwhile: run it again), `moved` (the app renamed a directory while it was being emptied: it
was left alone; don't move directories out of a cleanable directory).

**I ran `rm` on `cache/` and the directory is still there**: a cleanable directory itself is
kept and only emptied, so the app can go on writing to it. Directories inside it are removed.

**There is no undo for `rm` or `prune`**: in cleanable directories no copy is taken, because
the repo declared the directories disposable. Use `--dry-run` first. Deletes outside cleanable
(a plan) do have an undo: the operator's `huta data undo <id>`, for 7 days.

### Deletes outside cleanable (a plan the owner approves)

**`ConfigError: deletes outside the cleanable directories are off for myapp/prod (the registry's data.rm); ask the operator`**:
the operator doesn't allow delete plans from boxes on this target. Ask, and say what you want
removed and why.

**`ConfigError: box dev is not the configured pull container; ask the operator`** (also `box dev
is no longer enrolled (huta revoke)`, `there is no push transport on this host`): a delete plan
is bound to the box and the transport it was asked over, checked at the request, at approval
and before the delete runs. Ask from a box the operator set up for this project.

**`ConfigError: nowhere to copy the files aside; ask the operator`**: the host has no
`[backup]` directory, so there would be no undo: huta makes no plan. Tell the owner.

**`ConfigError: the backup directory has 1.2 GiB free, too little to copy 3.1 GiB aside; ask the operator`**:
the copy needs the bytes plus 5 % and 256 MiB on the host's backup disk. Narrow the request
(several smaller plans, one after another), or ask the operator for room. At approval the
same check fails the plan (`failed: …; nothing was deleted`).

**`ConfigError: a delete plan of myapp/prod is open: 7c1e09a2 waits for the owner (it expires 30 minutes after it was made); one at a time (huta data runs myapp prod)`**
(or `… is being applied`): one open delete plan per target. Wait for the owner's answer or the
outcome, or for 30 minutes.

**`ConfigError: the request covers more than 20 000 entries; narrow it (a deeper path, or prune with --older-than or --name)`**,
**`the walk took longer than 20 s; narrow it …`**: one plan lists at most 20 000 entries and
the walk has 20 s. Name deeper directories, or prune by age or name, in several plans.

**`ConfigError: … nothing to delete: none of the paths exist`** / **`nothing there matches`**:
check the paths with `huta data du`, the age and `--name` for `prune`. Fifos, sockets and
devices are never deleted (`note: N entries are not files, symlinks or directories`).

**`ConfigError: nothing is live for myapp/prod: a delete plan is checked against the live release`**:
release first.

**`ConfigError: a release or data operation of myapp/prod was interrupted; the operator runs huta reconcile myapp prod first`**:
tell the owner.

**The plan was superseded at approval**: the reason is in `huta data runs` and the Telegram
message: `a release went live since the delete was planned`, `the manifest changed since
planning`, `box dev is no longer granted myapp`, `deletes outside cleanable directories were
turned off (data.rm) since planning`, or `approval expired (30 min)`. Ask again if it still
makes sense; the walk runs again on what is there now.

**The plan ended `applied` with `N changed and skipped`**: those files were rewritten (or new
ones appeared in a listed directory) between your request and the approval. They no longer
matched the manifest, so they stayed, with their directories. Ask again for them if needed.

**The plan ended `failed … ; nothing was deleted`**: something failed before the first delete
(no room for the copy, a job kept the target busy for 30 minutes, the volume not mounted, an
interruption). The partial copy is gone and the site runs again. Ask again once the cause is
fixed.

**The plan ended `needs-human`: `interrupted after deleting started; the undo copy holds every matched file (huta data undo 7c1e09a2)`**:
huta stopped while it was deleting, so part was deleted. (Interrupted after the last delete, a
plan ends `applied … (finished by reconcile)` instead; before the first, `failed`.) The site runs again. Tell the owner: the operator decides whether to put the
files back (`huta data undo`) or keep it so.

**The site was down for a moment after the owner approved**: expected. Every container of the
target stops while the files are copied aside and deleted, so nothing writes meanwhile, and
starts again after. If the operator had stopped the target (`huta stop`), it stays stopped.

### `huta data grow`

**`ConfigError: myapp/prod data is 2 GiB already; ask for a larger size (volumes never shrink)`**:
`<size>` is the volume's new total size, not the amount to add. Ask for more than it has.

**`ConfigError: myapp/prod data is 2 GiB; ask for at least 2112m (a growth adds at least 64 MiB)`**:
a growth adds at least 64 MiB (ext4 grows in whole block groups). Ask for that much or more.

**`ConfigError: 70g is above the 64 GiB this target may grow to with huta data grow (the registry's data.grow_max); ask the operator`**:
the operator caps what a tap may grow it to. Ask for less, or ask the operator (with your `du`
figures) to raise `data.grow_max` or `data.size`.

**`ConfigError: the host disk can't hold a 70g volume: 30 GiB free, 80 GiB needed (every volume full, plus the 10 GiB reserve); free space on the host or ask the operator`**:
the host grows a volume only while its disk could hold every huta volume full and keep its
reserve for releases, logs and backups. Ask for less (the data warning's "the host disk can
grow it to N GiB" is the most it can be today), free room in the data, or tell the owner the
host disk needs room.

**`ConfigError: growing the data volume of myapp/prod with huta data grow is off (the registry's data.grow); ask the operator`**:
the operator grows this target only by hand. Tell the owner what you need and why.

**`ConfigError: a grow plan of myapp/prod is open: 4c1d9e2a waits for the owner (it expires 30 minutes after it was made); the owner rejects or approves it first`**:
one at a time. Wait for the owner, or for the 30 minutes.

**`ConfigError: myapp/prod had 3 grow requests in the last 24 hours (at most 3, failed and rejected ones count); try again later or ask the operator`**:
ask the owner why the earlier ones were rejected before you ask again.

**`ConfigError: size '12': a size like 4g or 1536m, at most 512g`** (or, from the request
check, `RequestError: bad size`): give the new size with its unit.

**The grow plan ended `failed`: `not enough disk for a 12g volume: …; nothing changed`**: the
host disk filled between your request and the owner's tap (also `huta data grow was turned off
(data.grow) since planning`, `the registry's data.grow_max is … now`). Nothing changed. Ask
again only if the reason went away.

**The grow plan ended `failed`: `…; the approved size 12g is recorded, so the next huta data ensure myapp prod (or release) finishes the growth`**:
the growth began but a step failed on the host. The size is kept; the next release or the
operator's `huta data ensure` completes it. Tell the owner.

**`huta submit` answers `not enough disk for a 6g volume: …`**: the release would grow the
volume to the registry's `data.size` and the host disk can't hold it. Tell the owner: the
operator frees disk or lowers `data.size`.

### `huta maint`

**`ConfigError: the live release of myapp/prod has no maint 'compact' (it has: vacuum)`**:
the name is wrong, or the release that adds it isn't live yet (`huta maint myapp prod` lists
what is live).

**`ConfigError: maint is off for myapp/prod (the registry's data.maint); ask the operator`**:
the operator doesn't allow box maint (nor `rm`/`prune` in cleanable) on this target. Ask, and
say which command and why.

**`ConfigError: nowhere to pin a recovery point before the maint (no [backup] on the host); ask the operator`**:
a maint always pins a copy first, for the undo; without a backup directory there is none.
Tell the owner.

**`ConfigError: the data volume of myapp/prod is 99 % full (12.0 MiB free) and maint compact needs 100.0 MiB free (its room); free room first (huta data rm|prune in cleanable directories) or grow the volume (huta data grow)`**:
above 98 % a run starts only when its `room` fits. Free room first (cleanable `rm`/`prune`, a
delete plan), or ask the owner to grow the volume (`huta data grow`). A maint that frees as it goes
(deleting expired files) can say `room = "0"` in a release.

**`ConfigError: the data volume of myapp/prod has 99 % of its inodes used (812 free) and maint compact needs room to write; remove files first (huta data rm|prune in cleanable directories) or grow the volume (huta data grow; a maint that only deletes can say room = "0")`**:
the volume is out of files, not bytes: every file a maint writes needs an inode. Remove files
(prune a cleanable cache, a delete plan) or ask the owner to grow the volume (`huta data grow`:
a larger volume has more inodes).

**`ConfigError: myapp/prod had 12 maint runs in the last 24 hours, the most the registry allows (data.maint_per_day = 12, failures included); try later or ask the operator`**:
every run counts, failed ones too. Look at `huta maint myapp prod` for why earlier runs failed
before trying again.

**`ConfigError: a maint run of myapp/prod is being applied (92fa18ca); one data operation at a time (huta data runs myapp prod)`**
(or `an approved delete of myapp/prod is being applied …`): wait for its outcome
(`huta maint myapp prod --result 92fa18ca`).

**`ConfigError: busy: a release, backup or job of myapp/prod is running; try again`**,
**`a data operation of myapp/prod is running; try again`**, **`a backup copy of myapp/prod is
being rotated or pinned; try again in a minute`**, **`the data volume of myapp/prod did not
answer in 5 s …`**: try again in a minute.

**`ConfigError: a release or data operation of myapp/prod was interrupted; the operator runs huta reconcile myapp prod first`**
/ **`a data import of myapp/prod was interrupted; …`**: tell the owner.

**`ConfigError: box dev is not the configured pull container; ask the operator`** (or `is no
longer enrolled`): the box must still reach the host the way it asked; it is checked again in
the unit before anything stops.

**`ConfigError: maint compact of myapp/prod did not start: …; nothing ran (run 92fa18ca)`**:
the host couldn't start the run's unit (another data operation's unit may still be ending). It
counts against the day's runs. Try again in a minute; tell the owner if it repeats.

**`ConfigError: no maint run 92fa18ca of myapp/prod`**: a wrong id, or another target's run.

**The run ended `failed`** (`the live release's maint compact changed`, `a release went live
since the maint was asked for`, `the target stayed busy … for 30 minutes`, `the copy before the
maint failed: …`, `the live image: …`, `interrupted before the maint command ran`, each `;
nothing ran`): your command never started and the site runs again. Ask again if it still
makes sense; a failing copy is the owner's to look at.

**The run ended `applied` with `exit 1`**: your command ran and exited non-zero by itself.
huta started the site again. Read why with `huta maint <p> <t> --result <id>` (the output only
with `data.output = true`; otherwise ask the operator for `huta data result <id>`), fix the
command in a release, and run it again: it must be idempotent.

**The run ended `needs-human`: `killed after its 10 min timeout; the site stays STOPPED …`**
(or `huta stopped while the maint command ran; it was killed`): the command was cut off, so
the data may be half done, and the site stays stopped. Tell the owner what the command does
and whether its work is safe to keep: the operator runs `huta start <p> <t>` (keep it) or
`huta data undo <id>` (the volume back to the copy taken before it, then start). Then make the
command fit its timeout (smaller batches) in a release.

**The run ended `needs-human`: `the docker client ended (exit 125) but the end of the maint container could not be confirmed; it was killed`**:
the host lost sight of the container (the Docker client was killed, Docker returned its own
error, or the container was still there afterwards), so it can't tell whether your command
finished. It treated it as a cut-off run: the site stays stopped for the operator, as after a
timeout.

**`output: kept on the host only (the registry's data.output is off)`**: the output of a
maint is a read of the data, so by default only the operator sees it (`huta data result <id>`,
24 hours). Print counts, so the exit code and the free-space change tell you enough; ask the
operator for `data.output = true` if you need the lines.

**The site was down while a maint ran**: expected. Every maint stops every container of the
target, even where two writers are allowed, because the command has the live volume and the
app must not touch it meanwhile.

## Transport errors

**`RequestError: this request id was already used`**: every request id is accepted once, across
both transports. Run the command again; the client makes a new id each time. Do not resend an
old request file or JSON line.

**`RequestError: the request id must match its file name`** (pull): the inbox file
`<id>.json` holds a different `id`. Use `huta submit`; do not write inbox files by hand.

**`RequestError: duplicate key 'id'`**, **`RequestError: request must be an object with v = 1`**,
**`RequestError: request is not JSON`**, **`RequestError: fields for submit: missing [...], unexpected [...]`**,
**`RequestError: bad project`** (also `bad target`, `bad sha`, `bad image`, `bad release`,
`bad digest`; `bad image` means the image is not `huta-build/<project>:<12 hex>`): the request is
malformed. Use the `huta` client, not hand-written JSON.

**`ConfigError: box 'mybox' is not allowed to push`** (push): the box is not enrolled: its user
`huta-mybox` is not in the host's `huta-push` group (and the box is not in the optional
`[transport.push] boxes`). Enroll it again (`sudo huta enroll`, see
[install.md](https://huta.run/install.md)).

**`ConfigError: socket peer uid 1234 is not a huta push user`** (push): the ssh login is not a
`huta-<box>` user. Your `client.toml` `ssh` must be `huta-<box>@<host>`; if it is, the operator's
setup is incomplete.

**`huta-ssh: no complete request within 30 s`**, **`huta-ssh: request too large`**,
**`huta-ssh: host service unavailable (...)`** (push): the forced command on the host could not
read your request or reach the host service. Retry once; if it repeats, tell the human.

**`huta: the host answered request <id>, not <id>`**, **`huta: the host's answer has no request id`**,
**`huta: the host's answer is not a huta answer`**: the answer does not belong to your request.
Retry once; if it repeats, tell the human.

**`huta: no answer over ssh within 20 minutes`** (push): the host is slow or stuck. Check
`huta status <project> <target>` before retrying.

**`ConfigError: a push submit must name the pushed digest`**,
**`ConfigError: digest is only used by the push transport`**,
**`RequestError: credentials is not available over pull`**: the request and the transport do
not match; use `huta submit` with the right `client.toml`.

**`huta: no answer over ssh: ...`** (push): ssh failed. Typical causes: the key is not yet added
on the host, the host key in `~/.config/huta/known_hosts` does not match, wrong `port`. Tell
the human the stderr shown.

**``huta: docker push failed (did you run `huta login`?): ...``** (push): run `huta login`, then
submit again.

**``huta: `huta login` is only for the push transport``**: on pull there is nothing to log in to.

**`huta: no answer after 10 minutes; check /huta/outbox/<id>.json later`** (pull): the host has
not answered (intake not running, or a slow import). Read that file later; if it never appears,
tell the human.

## Client errors

**`huta: the checkout has uncommitted changes; commit first (releases are commits)`**: commit.

**`huta: git archive failed: ...`** / **`huta: could not unpack the commit`**: `huta pack`
could not export `HEAD`. Check that you are in a git checkout with a commit.

**My image is missing files that are on my disk.** `huta pack` builds from `git archive HEAD`:
untracked and git-ignored files are not in the build. Commit them, or produce them in a build
stage of the Dockerfile.

**`huta: no deploy/app.toml in this checkout (use --app)`**: run from the repo, or pass
`--app <path>`.

**`ConfigError: app.toml at <sha> names 2 images and the request brought one`**: the client is
older than the host: `huta self-update`, then `huta pack` and `huta submit` again.

**``huta: huta-build/myapp:0123456789ab not built; run `huta pack` first``**: `HEAD` moved since
the last pack, or you never packed.

**``huta: no /home/agent/.config/huta/client.toml; see `huta --help` ``**: the client is not set
up. See the prerequisites in [start.md](start.md).

**`huta: unknown transport 'ftp'`**: `transport` must be `"pull"` or `"push"`.

## Telegram button replies (the owner sees these)

The relay plugin replies in the owner's chat only when a press did not work. If the human
quotes one:

**`this button is no longer valid`**: the button was already used, or the plan was decided
another way (CLI approve or reject, expiry on an approve attempt), or a newer message replaced
it. Check `huta status <project> <target>`; submit again if needed.

**`this plan expired; submit again`**: more than 30 minutes passed; the press marked the
release `superseded`. Run `huta submit <target>` again; a new release message with new buttons
arrives.

**`only the owner can approve`**: someone other than the owner pressed. Only the owner's
Telegram id is accepted, also in a group.

**`this button doesn't belong to this chat`**: the press came from a chat other than the
configured one (`history_chat` or the owner's own chat), or from a different chat than the
message that carried this button (for example a forwarded copy). The button is now used up;
the owner approves on the command line, or you submit again.

**`not a huta button`**: the press carried data huta does not recognize.

**`huta is unavailable; use sudo huta approve on the host`**: the relay could not reach the
host's press service. The owner approves on the command line instead.

A press on **✅ Delete (copied aside first)** (a `🗑 DATA DELETE` plan) answers `Deleting in
<project> → <target> (copied aside first)…` when it started the delete; the message is then
edited with the outcome. A press on **✅ Grow** (a `💾 DATA GROW` plan) answers `Growing the
data volume of <project> → <target>…`; the message is then edited with the outcome.

**`huta: <ExceptionType>`**: the host failed while handling the press. The owner uses the command
line; tell the operator.

A successful press gets no reply: the release's message in the topic is edited to show the
release moving (deploying, then live or not activated), and its buttons are removed. There is
no pop-up notice.

## Data snapshots

**What does "sanitized" mean?** Only that the repo's own `[[snapshot]]` command ran on a
backup copy without network or secrets, its `check` passed, and the host's checks passed
(plain files and directories, safe names, size caps, no known secret or canary value). huta
does not know what personal data is and never looks at the content. Whether personal data is
gone is up to that command.

**What does the secret scan miss?** Values shorter than 8 characters, and values that are
hex-encoded, UTF-16, SQL- or bytea-escaped, split, transformed, or inside compressed,
encrypted or re-encoded content (a zip or a gzip inside the snapshot, for example), and old
values whose retired files were already deleted. Don't rely on it: write the command so no
secret reaches the output.

**I deleted rows in SQLite, is the data gone?** Not from the file: deleted rows stay in its
free pages. Sanitize a copy in `/tmp`, then write the result with
`VACUUM INTO '/snapshot/db.sqlite'` (a new, compact file).

**`huta snapshot request` over push is refused.** Delivery over push is *planned*; ask from a
box on the pull transport, or ask the human. `list`, `status` and `rm` work over push.

**The request is refused at once.** Nothing was made and the daily limit is unchanged. The
answer says why: the target allows no snapshots (the operator adds `snapshot = { … }` to the
target in the host registry), nothing is live, the live release doesn't declare that name,
there is no backup copy yet or it is older than the host's `max_age` (ask the human for a
backup), the reason is longer than 200 characters, has a line break or a control character,
or (pull) the host has no `[transport.pull] owner_gid`. A second request while one is open for
the target answers with the open one's id (the same box and name) or is refused; at most
`per_day` requests a day are accepted per target, failed ones included.

**My snapshot ended `failed`.** `huta snapshot status` gives a code: `sanitize-failed` or
`check-failed` (the command or `check` exited non-zero), `timeout`, `shape` (a link, a device,
a hard link, a bad name, too deep or too many entries), `too-big` (over the host's `max`),
`secret-found` (a secret or canary value is in the output: fix the command, don't retry as
is), `secrets-unreadable`, `no-room`, `no-outbox-room` or `delivery-failed` (the operator's
turn), `start-failed`, `interrupted` or `error`. The
output and the details stay on the host on purpose; the operator sees them with
`sudo huta snapshot show <id>`. A snapshot is never retried by itself: fix the cause, release,
then request again.

**It says `expired` or `rejected`.** Expired: the owner didn't approve within 30 minutes.
Rejected: the owner said no, or a re-check at approval failed (the registry, the box, a secret
file or the file itself changed since it was prepared). Request again if you still need it.

**Who can read the delivered file?** Everyone who runs as the dev user on the box, also agents
working on other projects. The host deletes its outbox copy after `keep`; copies you made are
yours to delete.

## Other questions

**The release ended `nothing-activated`. Is the site down?** Traffic was never switched to the
new release. If an earlier release was live, it still serves. **On a first deploy nothing was
live: the site still answers 503 `not released yet`.** `huta log <release>` says why (usually
`/healthz` never reported the sha within 30 s: the server listens on `127.0.0.1` instead of
`0.0.0.0`, wrong port, wrong sha, `ok` not `true`, a redirect, or the app needs a writable path
other than `/tmp`).

**It ended `needs-human`.** Stop and give the human the release id and `huta log <release>`.

**My plan says `superseded`.** It was not approved within 30 minutes, or prod or host config
changed before approval. Submit again.

**It is more than 30 minutes old but still says `planned`.** Expiry is checked when someone
tries to approve (with the CLI or a late button press): the release stays `planned` until
then, and that attempt marks it `superseded` (`plan expired; submit again`). Treat it as
expired and submit again.

**`nothing-activated` with `127.0.0.1:18300/healthz never reported 0123456789ab (...)`**: the
container never answered with the sha in 30 s. Most often the server listens on `127.0.0.1`
inside the container; it must listen on `0.0.0.0` at the `app.toml` port. Other causes: wrong
port, `/healthz` reports another sha or `ok` not `true`, a redirect, a crash at start (for
example writing outside `/tmp`).

**Are requests dropped during a deploy?** The new release is verified on its own port, the vhost
switches in one graceful reload, and the old release keeps running for the target's `drain`
seconds (default 10) before it is stopped. Short requests are fine; long requests, streams and
websockets on the old release can be cut.

**Can I deploy a static site?** Yes: a tiny static-server image. See
[dockerfile.md](dockerfile.md).

**Can my app call an external API?** Yes, over HTTPS to the hostnames the operator allows
(`egress` in the host registry), through the proxy in `HTTPS_PROXY`. Your HTTP client must
honour that variable; names don't resolve inside the container otherwise. See
[Runtime](runtime.md#egress). A refused call returns `403` from the proxy; plain `http://`
returns `405`.

**Can my app reach a service on the host or the tailnet?** Only one the operator names as an
upstream (`HUTA_UPSTREAM_<NAME>` = `huta-egress:<port>`), or a literal `ip:port` egress entry.

**Can I store data?** Yes: `state.kind = "data"` and a mount path; the operator sets the size
and the backup schedule. See [Runtime](runtime.md#data). Everything else is read-only except
`/tmp`.

**My release ended `rolled-back`.** Its public checks failed after the switch, so huta
switched traffic back to the release before it. `huta log <release>` says which check failed.

**My release ended `needs-human` with "Not switched back automatically".** The target lets only
one release write its data at a time, and the new release had already written and served.
The human decides: `sudo huta rollback <project> <target>` plans the previous image (it doesn't
restore data).

**`… is busy (another action holds the lock)`**: a release, backup, job or import is running
on the target. A release waits up to 5 minutes; try again after it finishes.

**`<file>.caddy also serves www.example.org: move those to their own file before adopting it`**
(operator): the old vhost file to adopt must serve only the target's hosts.

**How do I roll back?** Ask the human: `sudo huta rollback <project> <target>` plans the
previous image; it needs approval like any release. Or check out an older commit that is on
`main`, `huta pack`, `huta submit <target>`.

**Where do headers, redirects and 404 pages go?** In your image's own server config. The host
vhost only terminates TLS and proxies.

**Which `huta` am I running?** As a non-root user, the dev client (`pack submit status log
login`). As root, the host CLI.

**My Mac is arm64.** `huta pack` builds `linux/amd64` anyway, through emulation; it is slower but
works.
