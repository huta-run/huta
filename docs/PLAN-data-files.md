# Plan: a full data volume (`huta data` from a box, `[[maint]]`)

Status: **D1–D2 built; D3–D4 planned; D5 deferred.** Codex and grok reviewed the first draft (2026-11-30); their
findings are folded in below, and "Decided after review" says what changed.

## Goal

A target's data volume has a fixed size (the registry's `data.size`). When it fills, writes fail
with "no space left", and today a developer can do little about it alone: `huta status` shows the
use, a `[[diag]]` can list sizes in the last backup copy, and anything that frees room is code
in a release. If the app can't pass `/healthz` on a full disk, that release never goes live,
and only the operator can help (grow the volume, or delete by hand).

This plan lets an agent on a dev box see the volume filling before it is full and see what
fills it. The agent can free room in directories the repo declares disposable, run the repo's own
maintenance code on the live volume, and ask the owner to delete other files. The trust model
doesn't change: a box asks; the host checks and acts. Anything irreversible that the repo didn't
declare is approved by the owner, and has an undo the operator can run.

## Non-goals

- No shell in the live container and no `docker exec` from a box. The live container holds the
  secrets, the network and the app's rights, so a shell there is a deploy without approval.
- No reading file contents from a box. `huta snapshot` (sanitized, approved) is for that, and so
  the output of maintenance code stays on the host by default (D4).
- No writing files from a box (the app does that, or `huta data import` on the host).
- No shrinking a volume. Growing it stays the operator's (`data.size`, `huta data ensure`).
- Postgres targets: freeing room there is SQL in a job or a migration. This plan covers
  `state.kind = "data"`.

## What an agent does when the volume fills (the page we will write: `docs/data.md`)

1. The owner gets a Telegram warning at 85% (blocks or inodes). `huta status` marks the data
   line with ⚠️ and says how much of the use is in `cleanable` directories.
2. `huta data du <p> <t>` shows which directories are large, how many files each holds and
   which are `cleanable`. `huta data ls <p> <t> <dir>` lists one directory's files where the
   operator allows names (`browse = "files"`).
3. Disposable things (cache, temp files, old logs) sit in `cleanable` directories, declared in
   `app.toml`. `huta data prune <p> <t> logs/ --older-than 14d` or `huta data rm <p> <t>
   cache/thumbs/` frees room at once, with no tap; the owner gets a notice. `--dry-run` first
   says what it would free.
4. Shrinking needs app logic (compress old logs, `VACUUM` SQLite, recompress images): a
   `[[maint]]` from the live release, `huta maint <p> <t> compact`. It needs no tap, since the
   owner approved that command with the release. The writers stop first, a recovery point is
   pinned, and it runs without network or secrets.
5. Anything else: `huta data rm <p> <t> uploads/tmp-import/` outside `cleanable` makes a plan
   the owner approves with one tap. The files are copied aside first and the operator can put
   them back (`huta data undo`).
6. A full disk blocks most shrinking (gzip writes the new file before removing the old one;
   `VACUUM` needs room the size of the database). Free room first (step 3 or 5) or ask the
   operator to grow `data.size`, then shrink. `huta maint` refuses above 98% unless the
   `[[maint]]` says it needs no room (`room = "0"`).
7. A deleted file that a process still holds open keeps its blocks until that process ends. The
   answer to `rm`/`prune` shows bytes unlinked and the change in free space separately, and
   says when only a restart of the slot gives the room back. That restart is the next release
   or the operator's `huta restart`.

## Contract (planned)

### app.toml

```toml
[state]
kind = "data"
cleanable = ["cache/", "tmp/", "logs/"]   # D2: directories a box may empty without a tap

[[maint]]                                   # D4: at most 10
name = "compact"
cmd = ["node", "scripts/compact.js"]
timeout = "10m"                             # at most 30m
room = "200m"                               # free space it needs on the volume (default 5%)
```

- `cleanable`: up to 20 relative directory paths under the data path, each ending in `/`.
  Components are `[A-Za-z0-9._-]{1,64}`, with no `.`, `..` or empty component. Paths are
  unique, and none sits inside another. Matching is by whole components, so `cache/` never
  covers `cache-backup/`. The plan lists the list and its changes (`🧹 cleanable: +cache/
  −old/`). A path missing on the volume is no error.
- `[[maint]]`: `name` `^[a-z][a-z0-9-]{0,30}$`, unique; `cmd` argv (`cmd[0]` must not be under
  the data path); `timeout` (default `10m`, at most `30m`); `room` (default 5% of the volume,
  `"0"` for none); `component` (default the public one, which must have `data`). The release
  plan lists each added or changed maint with its full argv. It also says `🛠 maint compact: a
  box may run it on the live data at any time, without a tap; the site stops while it runs`.
  Such a plan is `infra`, never one-tap-clean.
- Absent `cleanable` and `[[maint]]` change nothing: no new key in `effective` (goldens stay).

### Registry (`data` table)

`data = { size = "2g", browse = "dirs", maint = true, rm = true, warn = 85, output = false }`

- `browse` (default `"dirs"`): what `du`/`ls` may name. `"off"` turns both off. `"dirs"` shows
  directory names to depth 3 with sizes and counts, and no file names. `"files"` also allows
  `ls` and the largest files in `du`. Redaction removes secrets, not users' data, so file names
  need the operator to say so. Directory names are usually the code's (`uploads`, `cache`);
  where they are users' (`uploads/<email>/`), set `"off"`.
- `maint` (default `true`): boxes may start `[[maint]]` and `rm`/`prune` in `cleanable`.
- `rm` (default `true`): boxes may ask for deletes outside `cleanable` (each one a plan).
- `warn` (default `85`, 50..99): the percent of blocks or inodes that sends the warning.
- `output` (default `false`): a `[[maint]]`'s output goes to the box (redacted like logs).
  Without it, the box gets the exit code, duration and the change in free space, and the
  output stays on the host for the operator.
- Keys at their default are not written to `effective`, so existing plans and the goldens
  don't change.

### Box commands (op `data`, both transports)

```
huta data du    <p> <t> [DIR] [--depth N]        # sizes, file counts, cleanable or not
huta data ls    <p> <t> DIR                      # browse = "files": name, type, size, modified
huta data rm    <p> <t> PATH… [--dry-run]        # in cleanable: at once; elsewhere: a plan
huta data prune <p> <t> DIR --older-than 14d [--name '*.log'] [--dry-run]
huta data runs  <p> <t>                          # data operations and maint runs, newest first
huta maint      <p> <t> [NAME]                   # list the live release's maint, or run one
```

On the host the operator has the same `du`, `ls`, `rm` and `prune` without plans, plus
`huta data undo <id>`, `huta data result <id>` (a run's output) and the existing
`status|ensure|import|export`.

## Rules for every milestone

- **Paths.** A path from a box is relative to the data path: at most 1024 bytes, components
  1..255 bytes without `/` or NUL, no `.` or `..`, no leading `/`. The host never opens a path
  string. It resolves each request from a directory fd of the mount with `openat2`
  (`RESOLVE_BENEATH | RESOLVE_NO_SYMLINKS | RESOLVE_NO_MAGICLINKS | RESOLVE_NO_XDEV`, via ctypes;
  refused where the kernel lacks it), and checks the mount fd's device against the volume's
  loop device. It walks with `os.scandir` on fds and `lstat` only: a fifo or device is listed,
  never opened. A symlink is listed and removed as itself. A `cleanable` root is opened once
  and kept as an fd, never looked up by name again.
- **Whose rights.** Walking and deleting run in a forked child that first closes every other fd.
  It then sets `PR_SET_DUMPABLE` 0 and `PR_SET_NO_NEW_PRIVS`, sets rlimits, and drops to the
  project uid and gid (`setgroups([])`, `setresgid`, `setresuid`). So a bug can't remove what
  the app couldn't, and can't leave the volume. `lost+found` is skipped.
- **Locks.** Mutations take the target lock and then the data lock `_data-<t>` (`wait=0`, so a
  busy target answers "busy, try again" and never queues). Mutations are rm, prune, an approved
  delete, maint, and undo. A backup, release, restore, import or job holds the target lock, so
  none of them overlaps a mutation. Each mutation also refuses while a phase file, an import
  marker or a held publish lock exists. Read-only `du`/`ls` take only `_data-<t>` and skip a
  volume a backup has frozen (`fsfreeze`; `statvfs` and walks run in a child with a deadline).
- **Bounds.** `du`/`ls`: 200 000 entries and 20 s, with the answer marked "at least" when cut.
  `rm`/`prune` in cleanable: 120 s and 500 000 entries per call, then "run it again to go on".
  Approved delete plans: 20 000 entries. Answers stay within 64 KiB. One open data plan per
  target. Maint: a cap per day (`data.maint_per_day`, default 12, failures included).
- **Names in answers and Telegram** pass the log gate (the target's box needles, then
  `cfg.redact`). Control, format and bidi characters become `\u…`, and everything shown in
  Telegram is HTML-escaped after that.
- **Events and outcomes.** A start event is written before any change. Every run ends in an
  event with box, counts, bytes and duration. A plan is never left `approved`: it ends
  `applied`, `failed`, `needs-human`, `rejected` or `superseded`. Every durable step is a step
  in `tests/test_crash.py`.
- **Long work runs in its own unit.** An approved delete and a maint run in a transient
  systemd unit (`huta-dataop_<p>_<t>`, with a `RuntimeMaxSec` from the timeout), started the way
  `snapdeliver._start` starts a prepare. The request answers at once with a run id. Pull intake
  is never blocked, and the Telegram approve unit's 20 minutes don't apply.
- **Docs.** Each milestone updates `docs/ARCHITECTURE.md`, the site pages and their `llms-full`
  copies, and the `llms.txt` index in the same commit. D1 adds `site/public/docs/data.md`, "A
  full data volume": the steps above with real output and the refusals. Later milestones extend
  it. Every refusal text gets an FAQ entry.

## Milestones

**D1. See it coming, see what fills it.**
- The warning is a step of `huta monitor tick` that runs whether or not `[monitoring]` is set,
  outside the probe lock. Each mounted data volume is read with `statvfs` in a child with a 5 s
  deadline. Blocks and inodes are tracked separately, at `warn`%, 95% and 99%, and a level
  re-arms when use falls 5 points below it. The state lives in `<state>/monitor/data.json`,
  written **before** the send, so a crash can't repeat a notice: at most once, never twice.
  The notice: `💾 myapp/prod data 91% used (1.8 of 2 GiB, inodes 12%); in cleanable dirs: 0.6
  GiB; the host disk can grow it to 6 GiB`. It is a plain Telegram message (no buttons) plus an
  event `data-warn`. Without Telegram, only the event. The cleanable share comes from the last
  `du` the host ran (D2: the live release's `cleanable`); with none, the clause is left out.
- `huta status`: the data line shows blocks and inodes, `⚠️` at or above `warn`.
- `huta data du`: directories to `--depth` (default 2, at most 3 with `"dirs"`, 4 with
  `"files"`), the 40 largest, each with allocated bytes (`st_blocks * 512`), apparent bytes,
  file count and `cleanable` mark. With `"files"`, also the 20 largest files. Hard-linked files
  are counted once (`(dev, ino)`), and the answer says how many.
- `huta data ls` (`"files"` only): up to 500 entries of one directory, largest first: type,
  allocated size, mtime, name.
- Op `data` with actions `du`, `ls`; the host CLI's `huta data du|ls`. New `site/public/docs/
  data.md`; updates to commands, contract (registry `browse`, `warn`), runtime, rules, faq and
  llms.

**D2. Free room in `cleanable` without a tap.**
- `cleanable` parsed in `cfg` (`[state]`), listed in the plan, absent ⇒ no change to anything.
- `huta data rm` and `huta data prune` for paths inside a `cleanable` directory of the **live**
  release (rechecked under the lock). `rm DIR/` removes the content and keeps a cleanable root
  itself. `prune` removes regular files and symlinks older than `--older-than` (mtime; 1h..
  3650d), optionally only names matching `--name` (`fnmatch.fnmatchcase`, at most 64
  characters), then empty directories under the root. `--dry-run` counts only. A request
  that mixes paths in and out of `cleanable` is refused whole before anything happens.
- The answer gives files removed, bytes unlinked (allocated), the change in free space, errors
  by kind, whether it stopped at the budget, and the open-file note when the two numbers
  differ a lot. The owner gets a notice, `🧹 box dev freed 3.1 GiB in myapp/prod cache/ (1 240
  files)`, at most one per target per 10 minutes (the rest are summed into the next one).
- No backup copy: the repo declared these disposable, and the app must cope with them vanishing
  at any time. A crash mid-way leaves part removed. The same command goes on from there,
  because rm and prune are idempotent.
- Events `data-rm`, `data-prune` (start and end).

**D3. Delete elsewhere, with the owner's tap and an undo.**
- `huta data rm|prune` outside `cleanable` (registry `rm = true`) walks first and writes a
  manifest: each entry's path, type, dev, ino, size and mtime_ns, at most 20 000 entries; more
  is refused with "narrow it". The manifest goes in a root-only file under
  `<state>/dataops/<id>/`, and its sha256 goes in the plan of kind `data-rm`. Telegram puts
  one `⚠️` line first: `🗑 DATA DELETE myapp → prod: 1 240 files, 3.1 GiB, largest
  uploads/tmp-import/a.bin, …; manifest <hash12>; the site stops for the delete; the files are
  copied aside first (undo: huta data undo <id>)`. The first paths follow, then ✅/❌ as for any
  plan, valid 30 minutes.
- Approve: re-check (the live release, grants, the manifest hash, the requesting box still
  granted), then start the unit. The unit:
  1. records phase `data-op`;
  2. stops the live slot and waits for running jobs of the target (the target lock);
  3. checks room in the backup directory for the manifest's bytes plus slack;
  4. copies the entries that still match to `<backup dir>/<p>/<t>/undo/<id>/` (as the project
     user, with paths kept, fsynced);
  5. unlinks only entries whose type, dev, ino, size and mtime_ns still match;
  6. starts the slot and records the counts (deleted, changed and skipped, missing).

  With the writers stopped, nothing can change between the check and the unlink. The same
  inode rewritten with the same size and mtime would still match; the page says so.
- `huta data undo <id>` (operator only, under the same locks, with the slot stopped) puts the
  files back where nothing exists under that name now, and lists what it skipped. Undo copies
  are kept 7 days (`snapshot.sweep`'s pattern) and listed by `huta data runs`.
- Refused without `[backup]` on the host (`nowhere to copy the files aside; ask the operator`).
- Crash: `reconcile` sees phase `data-op` (a new `KNOWN_STAGES` entry). Before the unlink
  step, it removes the undo copy and records `failed: nothing deleted`. After it, it records
  `needs-human: interrupted after N of M (the undo copy has all M)`. Either way it then starts
  the routed slot (the data is consistent at each step; the undo copy covers the rest). A
  delete is never resumed.

**D4. `[[maint]]`: the repo's own code on the live volume.**
- Spec, plan lines and `infra` class as in the contract. One-writer targets (data without
  `concurrent`) always stop the slot. On a concurrent target the slot still stops: a unix socket
  on the volume would reach an app that has the secrets and the network. So every maint stops
  the site, and the plan says so.
- `huta maint <p> <t> <name>` refuses above 98% use unless `room` fits. It then starts the unit:
  1. phase `data-op`;
  2. stop the slot and wait for jobs;
  3. a **quiet** local copy (writers stopped, no freeze needed), pinned as a recovery point
     (`pin_copy` hard links, recorded in `restore_points` with kind `maint` and 7 days'
     retention);
  4. one container `huta-maint_<p>_<t>`: the live release's image with `--entrypoint` set to
     `cmd[0]` (as jobs do), project uid, read-only root, `/tmp` tmpfs, the target's limits,
     `--network none`, `--log-driver none`, **no secrets** (the registry's non-secret `env`
     plus `RELEASE_SHA`, `HUTA_PROJECT`, `HUTA_TARGET`, `HUTA_MAINT`, passed with `--env NAME`
     and the process environment), and the **live** volume read-write at its data path;
  5. start the slot when the command exited by itself (0 or not);
  6. record exit, duration and free-space change.
- If it times out, or huta dies while it runs (`reconcile` finds phase `data-op` with a maint),
  the container is killed and removed, its absence confirmed, and the outcome is
  `needs-human`. The slot stays **stopped** and a Telegram notice gives the two ways on:
  `huta start <p> <t>` (keep what maint did) or `huta data undo <id>` (the pinned copy back,
  then start).
- Output: the log gate, 256 KiB kept on the host 24 h (`huta data result <id>`). The box gets
  it only with registry `output = true`; otherwise it gets exit, duration, bytes and the
  outcome.
- The undo of a maint is `restore_pin` of its recovery point (whole volume, under the locks,
  slot stopped).

**D5. A one-off command (`huta data exec`): deferred.** Both reviews: the argv a box picks plus
one forged press (the relay's `from_id` trust limit) is arbitrary code on the live data, and
its output is a read path. If built, it gets D4's runner, a plan that binds image id, argv,
timeout and requester and shows them in full (refused if they don't fit the message), output
on the host only, and approval only with `huta approve --confirm-data-loss` on the host until
the relay limit is lifted. Until then, a `[[maint]]` in a release does the same job.

**Not planned: a shell.** An approved, recorded shell in a separate container covers nothing a
`[[maint]]` or D5 doesn't, and the owner would no longer see what runs.

## Decided after review

- `browse` is a level, default `"dirs"`: directory names and sizes, no file names. The reviews
  said to turn it off by default. We keep directory sizes on, because an agent can't act on a
  full volume without them, and leave file names to the operator.
- The output of maintenance code is a read of the data, so it stays on the host unless the
  operator sets `output = true` (both reviews: the log gate only knows secrets).
- "Fresh backup first" is replaced. D3 copies the files it deletes aside, and D4 pins a quiet
  copy. A full generation through `fsfreeze` fails on a large full volume (60 s freeze cap),
  and `huta restore` restores migration pins, not backups. So each has its own undo, kept 7 days.
- Every mutation stops the writers (D3, D4) or works only in declared-disposable directories
  (D2). One lock order: target lock, then `_data-<t>`.
- Approved work runs in its own unit with a phase stage. `reconcile` knows it, never resumes a
  delete, and leaves a killed maint `needs-human` with the slot stopped.
- `openat2` with `RESOLVE_NO_XDEV` replaces the `st_dev` check (a bind mount keeps the device),
  together with the uid drop. Maint and exec override the image's `ENTRYPOINT`.
- The warning runs without `[monitoring]`, outside the probe lock, with a deadline, and its
  state is written before the send.
- Order: D1, D2, D3, D4; D5 deferred.
