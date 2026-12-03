# A full data volume

A target with `state.kind = "data"` has its own filesystem of a fixed size: the operator's
`data.size` in the host registry ([Runtime](runtime.md#data)). When it fills, every write fails
with "no space left" (`ENOSPC`), and an app that can't answer `/healthz` on a full disk can't
get a new release live either. This page is what to do from a dev box: see it coming, find what
fills it, and get room back.

What you can do today: read the warning, read `huta status`, and run `huta data du` and
`huta data ls`, which are read-only. In the directories your `app.toml` declares `cleanable`
(caches, temp files, old logs), `huta data rm` and `huta data prune` free room at once, with no
tap. Anywhere else in the volume the same two commands make a **plan the owner approves** with
one tap: the site stops for a moment, the files are copied aside, deleted, and the operator can
put them back for 7 days ([step 9](#9-deletes-outside-cleanable-the-owners-tap-and-an-undo)).
To **shrink** what must stay (compress old logs, `VACUUM` a database, recompress images), your
repo declares its own maintenance commands as `[[maint]]` in `app.toml`, and a box runs one on
the live volume with `huta maint`, with no tap: the site stops, a copy is pinned, the command
runs without network or secrets, the site starts again
([step 10](#10-maint-the-repos-own-code-on-the-live-volume)). When the data really grows, a box
asks the owner to **grow the volume** with `huta data grow`: one tap, grown online, the site keeps
running ([step 11](#11-the-volume-is-too-small-ask-to-grow-it)).

## 1. The warning

`huta monitor tick` runs every minute on the host and looks at each mounted data volume. When
blocks **or** inodes reach the registry's `data.warn` (default 85 %), and again at 95 % and
99 %, the owner gets one Telegram message, where release messages go:

```
💾 shop/prod data 91% used (1.8 of 2 GiB, inodes 12%); in cleanable dirs: 0.4 GiB (huta data rm|prune); the host disk can grow it to 6 GiB (huta data grow)
```

- Each level is said **once**. It is said again only after use has fallen 5 points below it
  and then climbed back (85 % fires again after use was under 80 %).
- Blocks and inodes are separate. Many small files can fill the inodes while plenty of space
  is left: `inodes 97%` means "too many files", not "too many bytes".
- "in cleanable dirs: N GiB" is how much of the use sits in the live release's `cleanable`
  directories, from the last `huta data du` of the whole volume (yours, another box's or the
  operator's), if that ran within a day and no `rm` or `prune` ran since. Without such a `du`
  the clause is left out: the warning itself never walks the volume.
- "the host disk can grow it to N GiB (huta data grow)" is the largest size `huta data grow`
  may ask for today (step 11): what the host disk allows with every other volume on it full and
  the host's reserve kept, capped by the registry's `data.grow_max`. When the disk allows more
  than the cap, the warning says so (`… above data.grow_max (8 GiB): ask the operator`); when
  `data.grow` is off for the target, it says `huta data grow is off for it: ask the operator`.
  "the host disk has no room to grow it" means growing isn't an option: room must come from
  the data.
- Without Telegram on the host, the warning is only an event (`data-warn`) on the host,
  where the operator sees it in `huta log`.
  Nobody is told, so check `huta status` yourself after a deploy that writes a lot.

The owner may forward this message to you. Start with step 2.

## 2. `huta status`

The `data:` line shows blocks and inodes, with ⚠️ on whichever is at or above the warn level:

```
data: 1.8 GiB used of 2.0 GiB (91 %) ⚠️, inodes 12 % · warning at 85 %
backup: local copy 0.6 h ago, last ship ok, off-site 0.6 h ago
```

Other forms of the line: `data: not mounted` (ask the operator), and `data: no answer in 5 s (a
backup may have the volume frozen)`. A backup freezes the volume for a moment: try again in a
minute.

## 3. `huta data du`: what fills it

```
huta data du <project> <target> [DIR] [--depth N]
```

The directories under `DIR`, or under the top of the volume, down to `--depth` levels (default
2). Each row has allocated bytes (what the disk really holds: `st_blocks × 512`), apparent
bytes (file sizes) and the number of files in its whole subtree, largest first, at most 40 rows.

```
$ huta data du shop prod
shop/prod data: 1.8 GiB of 2.0 GiB used (91 %), inodes 12 % · browse dirs
the volume: 1.8 GiB allocated, 1.7 GiB apparent, 48210 files · depth 2
in cleanable dirs (cache/, logs/): 474.5 MiB allocated, 39106 files

 allocated    apparent     files  directory
   1.1 GiB     1.1 GiB      9102  uploads/
 904.2 MiB   900.8 MiB      9050  uploads/originals/
 410.5 MiB   352.0 MiB     38400  cache/  [cleanable]
 398.0 MiB   340.1 MiB     38012  cache/thumbs/  [cleanable]
 220.3 MiB   220.1 MiB         2  db/
 180.0 MiB   180.0 MiB        52  uploads/tmp-import/
  64.0 MiB    63.9 MiB       706  logs/  [cleanable]

note: 12 more hard links to files already counted were counted once
```

How to read it:

- A row counts everything below it, so `uploads/` includes `uploads/originals/`. Don't add the
  rows up.
- Allocated well above apparent means many small files, each taking at least one block:
  `cache/thumbs/` above. Apparent above allocated means sparse files.
- A file with several hard links is counted once, in the first directory where the walk meets
  it. The note gives how many extra links there were.
- `lost+found` (the filesystem's own) is left out. Symlinks are counted as links, never
  followed. Fifos, sockets and devices are counted, never opened.
- `[cleanable]` marks a directory that is, or lies in, one of the live release's `cleanable`
  directories ([below](#5-cleanable-directories)): `huta data rm` and `prune` work there. The
  `in cleanable dirs` line sums them at any depth, so it is right even when a row is cut off.
  When you name a directory with nothing cleanable below it, the line says `(none below this
  directory)`.
- `--depth` goes to 3 with `browse = "dirs"` and to 4 with `"files"`. To look deeper, give a
  directory instead: `huta data du shop prod uploads/originals`.

With `browse = "files"`, the answer also lists the 20 largest files:

```
largest files:
 allocated    apparent  type  file
 220.0 MiB   220.0 MiB     f  db/app.sqlite
 140.0 MiB   140.0 MiB     f  uploads/tmp-import/batch-2026-10.zip
  38.1 MiB    38.1 MiB     f  uploads/tmp-import/batch-2026-09.zip
```

## 4. `huta data ls`: one directory's files

```
huta data ls <project> <target> [DIR]
```

Only where the operator set `browse = "files"`. It lists up to 500 entries of one directory,
largest first: type, allocated size, last modified (UTC) and name. A directory's row counts only
its own blocks; `du` gives what is in it.

```
$ huta data ls shop prod uploads/tmp-import
shop/prod data: 1.8 GiB of 2.0 GiB used (91 %), inodes 12 % · browse files
uploads/tmp-import/: 52 entries

type   allocated  modified          name
   f   140.0 MiB  2026-10-31 23:10  batch-2026-10.zip
   f    38.1 MiB  2026-09-30 23:05  batch-2026-09.zip
   d     4.0 KiB  2026-11-02 08:00  extracted/
   …

types: f file, d directory (its own blocks only; du for its contents), l symlink, p fifo, s socket, c/b device · times UTC
```

## What the operator allows: `browse`

The registry's `data.browse` says what these commands may show a box:

| `browse` | `du` | `ls` |
|---|---|---|
| `"dirs"` (default) | directory names, sizes and file counts, `--depth` up to 3; no file names | refused |
| `"files"` | the same, `--depth` up to 4, plus the 20 largest files | allowed |
| `"off"` | refused | refused |

The default leaves out file names because names can be users' data (`uploads/<email>/…`).
Redaction catches secrets, not personal data. Where directory names are users' too, the
operator sets `"off"`. If you need file names to act, ask the operator for `"files"` on that
target, and say why.

## What you get, and what you don't

- The walk runs on the host as **the app's own user**, inside the volume. A child process gives
  up root before it reads any name, opens the directory you name without following any symlink
  or leaving the volume (`openat2`), and never opens a file. So you can see no more than the
  app itself could.
- Names pass the same gate as logs: secret values, values a box set, and the project's
  `log_drop` strings are redacted. A name that contains a `log_drop` string shows as
  `‹name withheld (log_drop)›`. Control, format and bidi characters show as `\u…`
  (`evil‮gpj.exe`), so a name can't fake a line or reverse the text around it.
- A walk stops at 200 000 entries or 20 seconds. Then the answer starts with `AT LEAST: …`, and
  every number is a lower bound. Name a smaller directory to get exact numbers.
- An answer is at most 64 KiB. Every read is recorded on the host (`data-du`, `data-ls`) with
  your box, the number of entries and the time taken, never the names. A refused or timed-out
  read is recorded too, with only its outcome (`refused (busy)`, `refused (timeout)`, …).
- One data read per target at a time: a second one at the same moment is refused (`try
  again`).
- No file contents, ever. A sanitized copy of the data is `huta snapshot`
  ([Rules](rules.md#data-snapshots)).

## 5. Cleanable directories

Declare in `app.toml` which directories hold only disposable things
([Contract](contract.md#state)):

```toml
[state]
kind = "data"
cleanable = ["cache/", "tmp/", "logs/"]
```

The release that adds them shows `🧹 cleanable: +cache/ +tmp/ +logs/; a box may empty these
directories of the live volume at any time, without a tap` in its plan, and the owner approves
it like any change that isn't code-only. From the moment that release is live, any granted box
may empty them with `huta data rm` and `huta data prune`, at once.

- Only the **live** release counts. A directory you add in a release that isn't live yet isn't
  cleanable; one you drop stops being cleanable when that release goes live.
- Paths match by whole parts: `cache/` covers `cache/thumbs/x.jpg`, never `cache-old/`.
- Up to 20 directories, none inside another, each ending in `/`; parts of `A-Z a-z 0-9 . _ -`.
- No backup copy is taken first: the repo said these are disposable. Your app must cope with
  them, or anything in them, vanishing at any moment ([Runtime](runtime.md#cleanable-directories)).
  Don't put users' files, a database or a queue there.
- The operator can turn it off per target (registry `data.maint = false`).

## 6. `huta data rm`: empty a directory, remove files

```
huta data rm <project> <target> PATH… [--dry-run]
```

Up to 100 paths, each relative to the data path, each inside a cleanable directory.

- A cleanable directory itself (`cache/`) is **emptied and kept**: everything in it goes, the
  directory stays.
- Any other directory (`cache/thumbs/`) is removed with everything in it.
- A file, symlink, fifo or socket is removed as itself. A symlink is never followed: removing
  `cache/link` removes the link, never what it points to.
- A path that isn't there is no error (`N of the paths were not there`), so running the same
  command twice is safe.

Run it with `--dry-run` first. It walks the same way and removes nothing:

```
$ huta data rm shop prod cache/thumbs/ --dry-run
shop/prod data rm --dry-run: cache/thumbs/
DRY RUN: nothing was removed
would remove: 38 012 files and 41 directories, 398.0 MiB allocated
note: run it again without --dry-run to remove them

$ huta data rm shop prod cache/thumbs/
shop/prod data rm: cache/thumbs/
removed: 38 012 files and 41 directories, 398.0 MiB unlinked
free space: 190.2 MiB → 588.1 MiB (+397.9 MiB)
```

## 7. `huta data prune`: remove what is old

```
huta data prune <project> <target> DIR --older-than 14d [--name GLOB] [--dry-run]
```

Removes the **regular files and symlinks** below `DIR` (a cleanable directory or one inside
it) whose last modification (mtime) is older than `--older-than`, then the directories below
`DIR` that are empty afterwards. `DIR` itself always stays. Fifos, sockets and devices are left
alone.

- `--older-than`: an age like `90m`, `36h` or `14d`, from 1 hour to 3650 days.
- `--name`: only names matching this pattern (`*.log`, `session-*`, `*.[0-9].gz`): shell-style
  `*`, `?` and `[…]`, matched against the name alone (no `/`), case-sensitive, at most 64
  characters. Quote it so your shell doesn't expand it.

```
$ huta data prune shop prod logs/ --older-than 14d --name '*.log' --dry-run
shop/prod data prune --dry-run: logs/, older than 14d, names '*.log'
DRY RUN: nothing was removed
would remove: 640 files and 3 directories, 58.2 MiB allocated
note: run it again without --dry-run to remove them

$ huta data prune shop prod logs/ --older-than 14d --name '*.log'
shop/prod data prune: logs/, older than 14d, names '*.log'
removed: 640 files and 3 directories, 58.2 MiB unlinked
free space: 588.1 MiB → 646.3 MiB (+58.2 MiB)
```

## 8. What `rm` and `prune` answer, and what they don't do

- **"unlinked" and "free space" are separate numbers.** "unlinked" is the allocated size of
  what was removed. "free space" is what the volume reports before and after. They differ when:
  - **a running process still holds a deleted file open** (a log your app writes to, a temp file
    it never closed). Its blocks come back only when the process closes it or ends. When
    unlinked is more than twice the gain and over 64 MiB, the answer says `note: some deleted
    files are still open by a running process; their room comes back when it restarts (the
    next release, or the operator's huta restart)`. Fix the app (close files, reopen logs on
    rotation) and release it, or ask the owner for a restart.
  - **a file has other hard links** outside what you removed: `note: N files have other hard
    links: their room comes back only when the last link goes`.
  - the app wrote meanwhile.
- **It works as the app's own user, inside the volume.** The host runs it in a child process
  that gives up root first and resolves every path from the cleanable directory without
  following any symlink or leaving the volume. So it can't remove what the app couldn't, and a
  symlink in `cache/` pointing at `/etc` or at `uploads/` is removed as a link, nothing more.
  A path whose first part is `lost+found` is refused (for the operator too), and
  `cleanable = ["lost+found/"]` is refused in `app.toml`.
- **The same path twice, or a path inside another one you named, is dropped**, so
  `rm cache/ cache/thumbs/` counts and removes `cache/` once.
- **Don't move directories out of a cleanable directory while it is cleaned.** Before each
  removal the host checks that every directory it went down through is still where it was;
  a directory your app renamed away (built in `tmp/`, moved to `uploads/`) is left alone and
  counted as `moved`. A tiny window between that check and the removal remains, so the app
  must not move directories out of a cleanable directory. Files moved out are safe: a file is
  removed by its name in its directory, so once moved it isn't found.
- **Errors are counted, not fatal**: `errors: 3 permission (the app's user can't remove
  them)`, `symlink`, `not a directory`, `other filesystem`, `changed` (replaced while it was
  removed), `not empty` (written into meanwhile), `moved` (a directory was renamed while it
  was emptied; left alone). The rest goes on.
- **Budget**: one call from a box removes up to 500 000 entries and works up to 20 s (the
  operator's on the host: 120 s). Then it says `stopped at the budget (500 000 removals or 20
  s); run it again to go on` (the client adds a line on stderr). Run the same command again:
  what is gone isn't found again, so the next run goes on. Entries `prune` keeps cost only
  time, so a run makes progress as long as walking past them fits in the 20 s; for a directory
  with millions of entries, name a smaller one. When a run was killed or the host restarted,
  part is removed, and the same command finishes it.
- **One at a time, never during a release.** It takes the target's lock (a release, backup,
  restore, import or job holds it) and then the data lock, without waiting: a busy target
  answers `busy: …; try again`. It is also refused while a release was interrupted, a data
  import was interrupted or a backup copy is being rotated.
- **The owner is told.** A run that unlinked something sends one Telegram message, where
  release messages go: `🧹 box dev unlinked 3.1 GiB in shop/prod cache/ (1 240 files, free
  space +3.0 GiB)`. Both numbers, since a file still open keeps its blocks. A run the host had
  to kill says `🧹 box dev cleaned in shop/prod cache/: interrupted (timeout), totals
  unknown`. At most one message per target per 10 minutes; runs in between are summed into the
  next one (`… (1 300 files, free space +3.1 GiB, 3 runs)`). A `--dry-run` or a run that
  removed nothing sends none.
- **It is recorded**: events `data-rm` / `data-prune` on the host, a start before anything is
  removed and an end with your box, the counts, bytes and time. They name the cleanable
  directory, never your paths.
- **Not undoable.** There is no copy. That is why only declared directories qualify, and why
  `--dry-run` comes first.

## 9. Deletes outside cleanable: the owner's tap and an undo

When **every** path of a `huta data rm` or `huta data prune` lies outside the live release's
`cleanable` directories, nothing is deleted at once. The host lists exactly what the request
covers and asks the owner. Same commands, same path rules:

```
huta data rm <project> <target> PATH… [--dry-run]
huta data prune <project> <target> DIR --older-than 14d [--name GLOB] [--dry-run]
huta data runs <project> <target>          # the plans and their outcomes, newest first
```

A request that mixes paths in and out of `cleanable` is refused whole (`a request can't mix
them`): send the cleanable ones and the others as two requests. The operator can turn these
plans off per target (registry `data.rm = false`); `data.maint` doesn't affect them.

### The request

`--dry-run` first: the same walk, no plan.

```
$ huta data rm shop prod uploads/tmp-import/ --dry-run
shop/prod data rm --dry-run: uploads/tmp-import/
DRY RUN: no plan was made
outside the live release's cleanable directories: 1 240 files and 3 directories, 3.1 GiB allocated
without --dry-run this asks the owner to delete them (one tap in Telegram); on approval the site stops, the files are copied aside and deleted, and the site starts again

$ huta data rm shop prod uploads/tmp-import/
shop/prod data rm: uploads/tmp-import/
PLANNED: plan 7c1e09a2 asks the owner to delete 1 240 files and 3 directories, 3.1 GiB allocated: they are outside the live release's cleanable directories
manifest sha256 5be0f1c2a9d4…
the owner approves it in Telegram within 30 minutes (or huta approve 7c1e09a2 on the host); see it with huta data runs shop prod
on approval the site stops, every listed file that is unchanged is copied aside (the operator can put them back for 7 days: huta data undo), deleted, and the site starts again
(plan 7c1e09a2: nothing is deleted until the owner approves it; huta data runs shop prod shows its outcome)
```

The last line is the client's, on stderr. What the host did for that answer:

- It walked the paths as the app's user, confined to the volume (as `du` does), and wrote a
  **manifest**: every entry it would delete, with its exact path, type, device, inode, size and
  modification time (to the nanosecond). `rm DIR/` covers the directory and everything in it;
  `prune DIR` covers the files and symlinks below `DIR` that are old enough (and match
  `--name`), and the directories below that end up empty, never `DIR` itself. A directory is
  listed only when everything in it is: a fifo, socket or device is never listed (`note: N
  entries are not files, symlinks or directories …`), so its directory stays.
- At most **20 000 entries** per plan; more is refused (`narrow it`): name a deeper path, or
  use `prune` with `--older-than` / `--name`. The walk has 20 s.
- The manifest is a root-only file on the host. Its sha256 is in the plan, so what the owner
  approves is exactly that list.
- One open delete plan per target. A second request is refused, naming the open one, until
  the owner decides or it expires (30 minutes).

### What the owner sees

One Telegram message, warning first, with ✅/❌ buttons, valid 30 minutes:

```
🗑 DATA DELETE shop → prod  ·  7c1e09a2
⚠️ DATA DELETE shop → prod: 1 240 files, 3.1 GiB, largest uploads/tmp-import/batch-2026-10.zip, uploads/tmp-import/batch-2026-09.zip, uploads/tmp-import/extracted/a.bin, …; manifest 5be0f1c2a9d4; the site stops for the delete; the files are copied aside first (undo: huta data undo 7c1e09a2)
asked by box dev (pull): rm uploads/tmp-import/ · and 3 directories left empty
uploads/tmp-import/batch-2026-10.zip · 140.0 MiB
uploads/tmp-import/batch-2026-09.zip · 38.1 MiB
…                                                  (up to 10 paths, largest first)
… and 1 230 more (the manifest lists all)
⏳ waiting for approval · until 14:32
sudo huta approve 7c1e09a2
[✅ Delete (copied aside first)]  [❌ Reject]
```

Names pass the same gate as in `du` (secrets redacted, `log_drop` withheld, control and bidi
characters as `\u…`), whatever `browse` says: the owner must see what goes. `huta approve
<id>` on the host works too; `huta reject <id>` or ❌ ends it.

### What happens on approve

Approving checks the plan again: the same release is live, `data.rm` still allows it, your
box is still granted the project and still reaches the host the way it asked (pull: the
configured container; push: still enrolled), the host has `[backup]`, and the manifest file still has its
hash. Anything changed: the plan is superseded (`… ; ask for the delete again`). Then the delete
runs in its own unit on the host, and the approval answers at once:

1. It waits for a running job, backup or release of the target to end (up to 30 minutes), and
   records that a delete is in progress (a phase, so an interruption is recovered).
2. **The site stops**: every container of the target, so nothing writes while files are
   checked, copied and deleted. Visitors get a 502 for the length of the copy and the delete,
   seconds for most plans. If the operator had stopped the target (`huta stop`), it stays
   stopped afterwards.
3. It checks the backup disk has room for the copy (the bytes plus 5 % and 256 MiB).
4. **It copies every listed file and symlink that still matches the manifest** (type, device,
   inode, size, mtime) aside, into the host's backup directory, as the app's user, paths kept,
   each copy written to disk (fsync) before anything is deleted.
5. **It deletes only what was copied and still matches**, as the app's user, with the same
   checks as `rm` in cleanable (no symlink followed, never leaving the volume, the directories
   above still where they were); a file whose copy isn't there is never deleted. Directories go
   last, and only when empty.
6. It starts the site again, checks `/healthz`, and records the outcome.

A file the app rewrote between your request and the approval no longer matches, so it is left
on the volume and counted as `changed and skipped`, and so is a new file in a listed directory
(the directory then stays). One case matches anyway: the same inode rewritten in place with the
same size and the same mtime. Don't rely on the check for files the app rewrites that way.

The plan's message is edited with the outcome, and `huta data runs` shows it:

```
$ huta data runs shop prod
shop/prod deletes outside cleanable (plans, newest first):
7c1e09a2  11-30 14:02  applied      box dev (pull)  rm uploads/tmp-import/: 1 240 files, 3.1 GiB
    deleted 1 238 files and 3 directories (3.1 GiB unlinked, free space +3.1 GiB); 2 changed and skipped, 0 missing; undo: huta data undo 7c1e09a2 (until 12-07 14:05)
    undo copy kept until 12-07 14:05 (the operator: huta data undo 7c1e09a2)

rm/prune events (recent, newest first; outside cleanable: dry runs and refusals):
11-30 13:50  data-rm     box dev (pull): end (done) rm in cache/ (1 paths): 38012 files, 41 dirs, 417333248 bytes unlinked, 3.2 s
```

### Outcomes

| State | What it means |
|---|---|
| `planned` | waiting for the owner (30 minutes); nothing changed |
| `approved` | the unit runs: the site is stopped, files are copied and deleted |
| `applied` | done: `deleted N files …; M changed and skipped, K missing; undo: …` (a note when the site didn't report healthy after the start, or stays stopped by `huta stop`). Also when huta was interrupted **after the delete had completed** (while it started the site or recorded the outcome): the counts were recorded first, and the outcome ends `… (finished by reconcile)` |
| `failed` | **nothing was deleted**: something failed before the first delete (no room for the copy, a job kept the target busy for 30 minutes, the release changed, an interruption); its partial copy is removed and the site starts again. Ask again if it still makes sense |
| `needs-human` | huta was interrupted (or failed) **while deleting**: after the first delete and before all of them were done, so part is deleted, and the undo copy holds every file that matched. The site starts again. Tell the owner; the operator decides whether to `huta data undo` |
| `rejected` / `superseded` | the owner said no, it expired, or the plan no longer held at approval |

A delete is never resumed after an interruption: `huta reconcile` (or the unit's own clean-up)
settles it by how far it got, and starts the site. Before the first delete: `failed`, nothing
deleted, the partial copy removed. During the deletes: `needs-human`. After the last delete:
`applied … (finished by reconcile)`. If a process the host had to kill may still be working on
the volume (a backup froze it), the site stays stopped until that process is gone.

### Undo

`huta data undo <id>` is the operator's, on the host (ask the owner): with the site stopped
again, it puts each copied file back where **nothing has that name now** (never replacing a
file the app wrote since), with its mode and mtime, owned by the app's user, and lists what it
skipped. Running it again is safe: it skips what is back. The copies are kept **7 days** after
the delete, then removed (an event says so); `huta data runs` shows until when.

### When to prefer cleanable

A plan needs the owner's tap, stops the site, and holds a copy of what it deletes on the host
for a week. For files the app makes again and again (caches, temp files, exports, logs), declare
their directory `cleanable` in a release instead ([step 5](#5-cleanable-directories)): then a
box empties it at once, with no tap and no stop. Use a plan for one-off leftovers (a stuck
import, an old upload batch), and fix the code that left them.

## 10. `[[maint]]`: the repo's own code on the live volume

Freeing room often needs the app's own logic: compress logs older than a week, `VACUUM` an
SQLite database, recompress images, drop expired sessions from a file store. Write that as a
command in your image and declare it in `app.toml` ([Contract](contract.md#maint)):

```toml
[state]
kind = "data"

[[maint]]                                   # at most 10
name = "compact"                            # ^[a-z][a-z0-9-]{0,30}$, unique
cmd = ["node", "scripts/compact.js", "--older-than", "30d"]   # argv, no shell
timeout = "10m"                             # default 10m, at most 30m
room = "200m"                               # free space it needs (default 5 % of the volume)

[[maint]]
name = "vacuum"
cmd = ["/usr/bin/sqlite3", "/data/app.db", "VACUUM;"]
timeout = "20m"
room = "1500m"                              # VACUUM's workspace: the database (1.2 GiB) + slack

[[maint]]
name = "expire"
cmd = ["python", "/app/expire.py", "--older-than", "90d"]
room = "0"                                  # only deletes: needs no free room
```

`room` is what the command needs free **while it runs**, in the worst case. SQLite's `VACUUM`
builds a complete new copy of the database (plus its journal) before it replaces the old one,
so its room must cover at least the database's current size, with slack for growth: size it
from `huta data du` and raise it in a release as the database grows. `"0"` is only for a
command that frees as it goes and writes nothing new (deleting expired files).

### What the owner approves

The release that adds or changes a `[[maint]]` shows each one in its plan, with the whole
command:

```
🛠 maint compact (new, dad5d37709c8): a box may run it on the live data at any time, without a tap; the site stops while it runs. Runs node scripts/compact.js --older-than 30d; at most 10 min, needs 200.0 MiB free; no network, no secrets; a copy is pinned first (undo for 7 days)
```

Such a release is never code-only: the owner taps it like any infra change, and a one-tap ↩️
rollback offer never covers it. That tap is the approval of the command itself. From the moment
that release is live, any granted box may run it, as often as the operator's cap allows,
without asking again. A removed entry shows `🛠 maint compact removed`; an unchanged one shows
nothing.

### Running it

```
huta maint <project> <target>                 # the live release's [[maint]] and recent runs
huta maint <project> <target> <name> [--wait] # run one: answered at once with a run id
huta maint <project> <target> --result <id>   # one run's outcome
```

```
$ huta maint shop prod
shop/prod maint of the live release 04bd9984 (3f9c2a7e51d0):
  compact: node scripts/compact.js --older-than 30d
      at most 10 min, needs 200.0 MiB free
  vacuum: /usr/bin/sqlite3 /data/app.db 'VACUUM;'
      at most 20 min, needs none free
boxes may run them (data.maint); 0 of 12 runs used in the last 24 hours; output stays on the host (data.output is off)

shop/prod maint runs (newest first):
(none)

$ huta maint shop prod compact
shop/prod maint compact: run 92fa18ca started in its own unit
it stops the site, pins a copy of the volume (undo for 7 days), runs node scripts/compact.js --older-than 30d with no network and no secrets (at most 10 min), then starts the site again
outcome: huta maint shop prod --result 92fa18ca (its output stays on the host: the registry's data.output is off)

$ huta maint shop prod --result 92fa18ca
shop/prod maint compact run 92fa18ca (box dev (pull), 2026-11-30 14:02): applied
exit 0 after 41 s, free space +612.4 MiB; output 3 lines kept 24 h (huta data result 92fa18ca); undo: huta data undo 92fa18ca (until 12-07 14:03)
output: kept on the host only (the registry's data.output is off); the operator reads it with huta data result 92fa18ca
```

`--wait` polls until the run ends (every 10 s) and prints that result; its exit status is 0
only for `applied`. `--result` while the run goes on says `still running: the site is stopped
until it ends`. `huta data runs` lists maint runs too.

### What the host does

The request is checked and answered at once; the work runs in its own unit on the host:

1. It waits for a running job, backup or release of the target to end (up to 30 minutes), then
   checks again: the same release is live, the entry is unchanged, the grant and your box's
   transport still hold, the live image passes the same checks as a release's.
2. **The site stops**: every container of the target, so nothing writes while the command
   runs. That is also so on a target whose data allows two writers at once: a unix socket on
   the volume would reach the app, which has the secrets and the network. Visitors get a 502
   until the site starts again. If the operator had stopped the target (`huta stop`), it stays
   stopped afterwards.
3. **A copy is pinned**: one pass of the backup copy while nothing writes (no freeze needed),
   comparing every file's **content** with the last backup (so a file changed in place with
   the same size and time is copied, not linked from the old backup), then a hard-linked
   recovery point kept **7 days**. If that copy fails, the run is `failed`, nothing ran, and
   the site starts again.
4. **One container runs your command**, `huta-maint_<project>_<target>`:
   - the live release's image (the component's: by default the public one), with its
     `ENTRYPOINT` replaced by `cmd[0]` and the rest of `cmd` as arguments, so exactly your argv
     runs;
   - the app's uid, a read-only root, `/tmp` as tmpfs, no capabilities, no new privileges, the
     target's memory, CPU and process limits;
   - the image's `HEALTHCHECK` turned off (`--no-healthcheck`): nothing runs but your argv;
   - **no network** (`--network none`: no DNS, no egress proxy, no other container);
   - **no secrets**: only the registry's non-secret `env` and `RELEASE_SHA`, `HUTA_PROJECT`,
     `HUTA_TARGET`, `HUTA_MAINT` (the entry's name). No `DATABASE_URL`, no API keys, no box
     env values ([Runtime](runtime.md#maint));
   - the **live** volume read-write at the component's data path;
   - at most `timeout`.
5. **It exits by itself** (0 or not): the host first confirms the container is gone (the
   end of the `docker` client alone is not enough: a client killed or a daemon lost would
   look the same while the command still runs). Then the site starts again (and `/healthz` is
   checked), and the run is `applied` with its exit code, its time and the change in free
   space. A non-zero exit is still `applied`: your command ran, and the exit code says how it
   went. If the container's end can't be confirmed (still running, Docker not answering, the
   client killed by a signal, Docker's own error 125), it is killed and removed and the run is
   `needs-human`, as for a timeout.
6. **It times out**: the container is killed and removed, and its absence is checked. The run
   is `needs-human` and **the site stays stopped**, because a command cut off mid-way may have
   left the data half done. The owner gets a Telegram message with the two ways on:
   `huta start <p> <t>` (keep what the maint did) or `huta data undo <id>` (the volume back to
   the pinned copy, then the site starts). Both are the operator's. If the operator had
   stopped the target (`huta stop`) before the run, that stop stays the operator's: neither
   the run nor an undo starts it.

The owner gets one plain Telegram message for every run, where release messages go:

```
🛠 maint compact on shop/prod (box dev, run 92fa18ca): applied: exit 0 after 41 s, free space +612.4 MiB; output 3 lines kept 24 h (huta data result 92fa18ca); undo: huta data undo 92fa18ca (until 12-07 14:03)
⚠️ 🛠 maint vacuum on shop/prod (box dev, run e62538c6) needs a human: killed after its 20 min timeout; the site stays STOPPED. Keep what the maint did: huta start shop prod. Or put the data back as it was before it: huta data undo e62538c6 (then it starts)
```

Events on the host: `maint-run` (accepted), `maint-start` (before anything changes),
`restore-point`, `maint-end` (the outcome), `maint-refused` (a refusal, with its reason).

### The output

Your command's stdout and stderr, at most 256 KiB, pass the same gate as logs (secret values,
values a box set, `log_drop` lines) and are kept on the host, root-only, for **24 hours**: the
operator reads them with `huta data result <id>`. They reach your box **only** where the
operator set the registry's `data.output = true`. The output is a read of the data (a script
that prints file names or records prints users' data), and the gate catches secrets, not
personal data. Without it, the box gets the exit code, the time, the change in free space and
the outcome. So **print counts, not records**: `compressed 412 files, 3.1 GiB → 0.8 GiB`, never
a list of what it touched.

### Outcomes

| State | What it means |
|---|---|
| `approved` | the run goes on: the site is stopped |
| `applied` | your command exited by itself: `exit N after S s, free space ±X; …; undo: huta data undo <id> (until …)`. The site started again (a note when it didn't report healthy, or stays stopped by `huta stop`). Also when huta was interrupted **after the exit was recorded** (`… (finished by reconcile)`) |
| `failed` | **nothing ran**: the request did not start, the target stayed busy for 30 minutes, the release or the entry changed, the image failed its checks, the copy failed, or huta was interrupted before the container started. The site starts again. Run it again if it still makes sense |
| `needs-human` | the command was **cut off**: its timeout, huta was interrupted while it ran (the container was killed when huta came back), or the container's end could not be confirmed (`the docker client ended (exit N) but the end of the maint container could not be confirmed; it was killed`). The site stays stopped until the operator chooses `huta start` or `huta data undo`. Tell the owner what the command does and whether it is safe to keep a half-done run |

A maint is **never run again** by huta after an interruption. `huta reconcile` (or the unit's
own clean-up) settles it by how far it got: before the container, `failed`; with the container
started and no exit recorded, the container is killed and removed, `needs-human`, the site
stopped; with the exit recorded (only ever after the container was confirmed gone), `applied`,
unless a maint container of the target is there again, which is killed and makes it
`needs-human`.

### Undo

`huta data undo <id>` is the operator's, on the host (ask the owner): it puts the whole volume
back to the copy pinned before the run, comparing content (so a file the maint rewrote with
the same size and time is put back too), with the site stopped meanwhile, then starts it
(unless the operator had stopped it with `huta stop`). Every
write since the copy is lost, the app's too (the site was stopped during the run, so for an
`applied` run that is what the maint changed, plus what the app wrote after it started again).
An interrupted undo keeps the site stopped once its restore had begun; run it again. The
recovery point is kept 7 days after the run, then removed (an event says so).

### Writing a good maint

- **Idempotent.** Running it twice must be as good as once: compress only what isn't compressed
  yet, skip what is done. A box may run it again after a timeout or a failure.
- **It may be killed at any moment** (its timeout, a restart). Write new files beside the old
  ones and `rename` them into place; delete the old one only after the new one is complete; let
  SQLite do its own transactions. Then a killed run leaves the data whole, and the operator can
  `huta start` without a second thought.
- **It needs free room.** gzip writes the new file before it removes the old one; `VACUUM`
  needs room about the size of the database. Set `room` to what it needs in the worst case
  (`"0"` only for a command that frees as it goes, like deleting expired files). On a volume
  above 98 % of its blocks huta refuses to start it unless `room` fits the free space, and
  above 98 % of its inodes unless `room = "0"` (any new file needs an inode): free room first
  ([steps 5–9](#5-cleanable-directories)) or grow the volume
  ([step 11](#11-the-volume-is-too-small-ask-to-grow-it)).
- **No network, no secrets.** It can't call an API, fetch a model or reach your database
  server; it works on the files of the volume with what is in the image. Don't read a secret
  from the env: it isn't there.
- **Fit the timeout.** At most 30 minutes. For a long job, make each run do a bounded batch
  (the oldest N files) and print what is left, then run it again.
- **Print counts, not records**, and print them as it goes: a run cut off at its timeout still
  leaves what it printed for the operator.
- **Exit non-zero when it failed**, so the outcome says so.
- `cmd[0]` is a command name found in the image's `PATH` (`node`, `python`) or an absolute path
  in the image (`/app/bin/compact`), never a relative path or anything under the data path: the
  volume holds what the app wrote, and a maint runs code from the image only.
- Test it on a copy first: `huta snapshot` gives you a sanitized copy for your box, and a
  `[[diag]]` runs read-only on the last backup copy.

### Limits

- The registry's `data.maint` (default on) allows box runs, as it allows `rm` and `prune` in
  cleanable directories. `data.maint_per_day` (default 12, 1..100) caps runs per target in 24
  hours, **failures included**. The operator on the host is not capped.
- One data operation per target at a time: a run is refused while another maint run or an
  approved delete is being applied, and the target lock makes releases, backups and jobs wait
  for it.
- There is no `huta data exec` and no shell: only what a release declares runs.

## 11. The volume is too small: ask to grow it

```
huta data grow <project> <target> <size>
```

`<size>` is the new size of the whole volume, like `12g` or `1536m` (not the amount to add). It
asks the owner; nothing changes until the owner approves. On approval the host grows the volume
**online**: the site keeps running, no release is needed, and the app sees the larger
filesystem at once. A volume **never shrinks**, so ask for what the data needs for the next
months, with the `du` figures as your reason.

### The request

```
$ huta data grow shop prod 12g
shop/prod data grow 12g
PLANNED: plan 4c1d9e2a asks the owner to grow the volume 2 GiB → 12 GiB (it can't be shrunk later)
host disk: 252 GiB free, needs 22 GiB with the 10 GiB reserve
the owner approves it in Telegram within 30 minutes (or huta approve 4c1d9e2a on the host); see it with huta data runs shop prod
on approval the volume grows online: the site keeps running
(plan 4c1d9e2a: the volume grows only when the owner approves it; huta data runs shop prod shows its outcome)
```

Before it makes the plan the host checks: the target has a data volume and it is mounted; the
registry's `data.grow` is on (the default); `<size>` is at least 64 MiB larger than the volume
is now; it is at
most the registry's `data.grow_max` (default 64 GiB, never above 512 GiB); the host disk can hold
it (below); no other grow plan of the target is waiting or being applied; and the target had
fewer than 3 grow requests in the last 24 hours (failed and rejected ones count). Any refusal
is in the [table below](#refusals).

### What the owner sees

One Telegram message (where release messages go), with one button to grow and one to reject:

```
💾 DATA GROW shop → prod  ·  4c1d9e2a
2 GiB → 12 GiB (cannot be shrunk later)
used 1.8 of 2.0 GiB
host disk: 252 GiB free, needs 22 GiB with the 10 GiB reserve
asked by box dev (pull)
the volume grows online: the site keeps running
⏳ waiting for approval · until 14:32
sudo huta approve 4c1d9e2a
[✅ Grow]  [❌ Reject]
```

The plan expires after 30 minutes (then ask again). Tell the owner why you asked: what `du`
showed and how fast it grows. The operator can also approve it on the host with
`huta approve <id>`, or ask for a growth there with the same `huta data grow` command.

### What happens on approve

1. The host checks the plan again (`data.grow`, `data.grow_max`, your box's grant) and the
   disk again: a disk that filled since the request fails the plan with the reason, and nothing
   changes.
2. It records the approved size on the host, **before** anything changes on the disk. From then
   on the volume's size is the larger of the registry's `data.size` and this approved size: every
   later release and `huta data ensure` keep it. The registry file stays the operator's: huta
   never rewrites it.
3. It grows the image file, the loop device and the ext4 filesystem, online.
4. The plan becomes `applied` and the owner gets `💾 shop/prod data grown to 12 GiB`.

Before the plan becomes `applied` the host checks that the filesystem really has the new
size; any failure ends the plan `failed` with the reason. If the host is interrupted during the
growth (a restart, a crash), the next monitor tick (each minute), or the next release, starts a
recovery of its own on the host (a systemd unit that may run up to 50 minutes, one per target)
that finishes it: each step looks at what is really there, so nothing is done twice; the plan
then ends `applied … (finished after an interruption)`. `huta status` shows the new size in its `data:` line, and `huta data runs` lists
grow plans and their outcomes after the delete plans and maint runs:

```
shop/prod grow plans (newest first):
4c1d9e2a  12-03 14:02  applied      box dev (pull)  2 GiB → 12 GiB
    data volume grown to 12g
```

### The disk and the reserve

Data volumes are sparse files on the host's disk: a 12 GiB volume takes on disk only what the
app wrote. So the host could promise more volume space than the disk has, and when the volumes
filled up, every volume and the host itself would run out of space together. To avoid that, huta
grows (or creates) a volume only if the disk could hold **every** huta volume on it full, and
still keep a **reserve** free.

The reserve is for everything else on that disk that keeps writing: the images of the next
releases (a docker pull is 1–4 GB per image), the build cache, the logs (huta's own up to 2 GiB
by default, plus journald), OS updates, and backup copies when they share the disk. Those don't
grow with the size of the disk but with what the host runs, so the reserve is a fixed amount,
not a percentage. The default is **10 GiB**: a couple of releases' images, the logs and an OS
update, about twice over. The operator sets it for the host with `[disk] reserve` in
`huta.toml` (a small VPS might use `"4g"`, a busy build host more). The filesystem's own 5 %
kept for root comes on top: huta counts only what ordinary writes can use.

"needs 22 GiB" in the plan is that rule: the 12 GiB the volume may hold, minus what it already
uses, plus what the other volumes on the disk may still fill, plus the reserve. The host checks
the reserve again on approval and in every release that grows the volume, and its monitor tells
the owner when a disk falls under the reserve or the volumes could fill more than it has. When
the disk can't hold your size, ask for less, or free room in the data (steps 5–10); freeing
space on the host is the operator's job.

### In a release

When the operator raises `data.size` in the registry instead, the next release grows the
volume, and its plan says so in a line of its own, so the owner sees it before the tap:

```
💾 data volume grows 2 GiB → 6 GiB (cannot be shrunk later)
```

The disk is checked when the plan is made: a release whose growth the disk can't hold is refused
at `huta submit` with `not enough disk for a 6g volume: …`, before anyone approves it.

## What to do next

1. **Is it the app's own leftovers?** Caches, temp files, old logs, stale imports. If they sit
   in a `cleanable` directory, `huta data prune` or `huta data rm` frees the room now (step 7 or
   6). If they don't, the same commands ask the owner to delete them (step 9), and for the
   future declare the directory `cleanable` in a release (when it really holds only
   disposable things) or add a cleanup to the app or a `[[jobs]]` entry
   ([Runtime](runtime.md#jobs)); a job runs in the live image with the data mounted, so it can
   delete under the data path. Then fix the code that leaves them: delete temp files when done,
   rotate logs, cap the cache.
2. **Can it shrink?** Compress old logs, `VACUUM` an SQLite database, recompress images. That
   is code too: a `[[maint]]` a box runs on demand ([step 10](#10-maint-the-repos-own-code-on-the-live-volume)),
   a job, or a step in the app. Most shrinking needs free room first: gzip writes the new file
   before it removes the old one, and `VACUUM` needs room the size of the database. On a full
   disk, free room (step 1) or grow the volume (step 3) first.
3. **Is it real growth?** Ask the owner to grow the volume: `huta data grow <p> <t> <size>`
   ([step 11](#11-the-volume-is-too-small-ask-to-grow-it)), with what `du` showed as the reason
   when you tell the owner. A volume never shrinks, so ask for what the next months need, not
   ten times that. The warning says how far the host disk allows.
4. **A deleted file can keep its room.** A process that still holds a deleted file open keeps
   its blocks until it ends. If use doesn't drop after a cleanup (the answer's open-files
   note), the next release (or the operator's `huta restart`) gives the room back.
5. **The release itself fails on a full disk.** A new release can't free room if it can't pass
   `/healthz`: make `/healthz` cope with a full disk (read-only checks), or grow the volume
   first (`huta data grow`: it doesn't need a release).

## Refusals

| Answer | What to do |
|---|---|
| `no project '<p>' for box <box>` | your box isn't granted that project; ask the operator |
| `<p>/<t> has no data volume (no data in the host registry)` | the target has no data volume: nothing to read |
| `browse is off for <p>/<t> (the registry's data.browse); ask the operator` | the operator turned `du`/`ls` off for this target; ask for `"dirs"`, and say why |
| `huta data ls needs browse = "files" for <p>/<t> …` | file names aren't allowed here; use `huta data du`, or ask the operator for `"files"` |
| `--depth must be 1..3 for <p>/<t> (browse = "dirs")` | use a smaller `--depth`, or name a directory to start lower |
| `the data volume of <p>/<t> is not mounted; ask the operator …` | tell the owner; the operator runs `huta data ensure` |
| `a data operation of <p>/<t> is running; try again` | another read (yours or another box's) is running; try again in a few seconds |
| `the data volume of <p>/<t> did not answer in 25 s (a backup may have it frozen); try again in a minute` | a backup holds the volume for a moment; try again |
| `<dir>: no such directory` / `not a directory` | check the path with `huta data du` one level up |
| `<dir>: the directory is or passes through a symlink; refused` | the walk never follows a symlink; name the real directory |
| `bad dir: …` | the path broke the rules: relative to the data path, no leading `/`, no `.` or `..`, no empty component, at most 1024 bytes |
| `this host's kernel has no openat2 …` | the host can't confine the walk safely (Linux 5.6 or later needed); tell the operator |

`huta data rm` and `huta data prune`:

| Answer | What to do |
|---|---|
| `<path> is not in a cleanable directory of the live release (cleanable: cache/, logs/) and the other paths are: a request can't mix them (deletes outside cleanable need the owner's tap); send them apart. Nothing was removed` | some paths are in cleanable directories and some aren't. Send the cleanable ones in one request (removed at once) and the others in another (a plan, step 9). Check the spelling first: `cache/` doesn't cover `cache-old/` |
| `nothing is live for <p>/<t>: cleanable directories come from the live release` | release first |
| `maint is off for <p>/<t> (the registry's data.maint); ask the operator` | the operator doesn't allow box deletes on this target; ask, and say why |
| `busy: a release, backup or job of <p>/<t> is running; try again` | wait for it to finish (`huta status`, `huta jobs`), then run the same command again |
| `a data operation of <p>/<t> is running; try again` | another `du`, `ls`, `rm` or `prune` of the target runs; try again in a few seconds |
| `a release of <p>/<t> was interrupted; the operator runs huta reconcile <p> <t> first` | tell the owner |
| `a data import of <p>/<t> was interrupted; the operator runs huta data import again first` | tell the owner |
| `a backup copy of <p>/<t> is being rotated or pinned; try again in a minute` | try again |
| `the data volume of <p>/<t> did not finish in 25 s (a backup may have it frozen); part may be removed: run it again to go on` | run the same command again; the owner was told |
| `<path>: lost+found is the filesystem's own; huta data never touches it` | leave `lost+found` alone |
| `huta data prune needs --older-than (like 14d)` / `--older-than must be 1h..3650d` | give an age in that range |
| `--name is a pattern for one name …` | no `/`, at most 64 characters; it matches the name only |
| `huta data rm needs a path below the top of the volume` / `bad path: …` | name a path inside a cleanable directory, by the path rules above |

Deletes outside cleanable (step 9):

| Answer | What to do |
|---|---|
| `deletes outside the cleanable directories are off for <p>/<t> (the registry's data.rm); ask the operator` | the operator doesn't allow delete plans on this target; ask, and say why |
| `nowhere to copy the files aside; ask the operator` | the host has no `[backup]` directory, so there is no undo: no plan. Tell the owner |
| `the backup directory has N free, too little to copy M aside; ask the operator` | the host's backup disk can't hold the copy; narrow the request, or ask the operator for room |
| `a delete plan of <p>/<t> is open: <id> waits for the owner (…)` / `… is being applied` | one at a time: wait for the owner's answer, the outcome (`huta data runs`), or 30 minutes |
| `the request covers more than 20 000 entries; narrow it (a deeper path, or prune with --older-than or --name)` | split it: name deeper directories, or prune by age or name, in several plans one after another |
| `the walk took longer than 20 s; narrow it …` | the same: a smaller directory |
| `nothing to delete: none of the paths exist` / `nothing to delete: nothing there matches` | check the paths with `huta data du`; for `prune`, the age or `--name`; fifos, sockets and devices are never deleted |
| `nothing is live for <p>/<t>: a delete plan is checked against the live release` | release first |
| `a release or data operation of <p>/<t> was interrupted; the operator runs huta reconcile <p> <t> first` | tell the owner |
| at approval: `a release went live since the delete was planned; ask for the delete again` (also: `the manifest changed since planning`, `box <box> is no longer granted <p>`, `… turned off (data.rm) since planning`) | the plan is superseded; run the request again if it still makes sense |

`huta data grow` (step 11):

| Answer | What to do |
|---|---|
| `<p>/<t> has no data volume` | the target has no data volume: the operator gives it one in the registry |
| `growing the data volume of <p>/<t> with huta data grow is off (the registry's data.grow); ask the operator` | the operator grows this target's volume only by hand; ask, with the `du` figures |
| `size '<size>': a size like 4g or 1536m, at most 512g` | give the new total size with `m` or `g` |
| `<p>/<t> data is 2 GiB already; ask for a larger size (volumes never shrink)` | `<size>` is the new total, not an increment: ask for more than the volume has |
| `<p>/<t> data is 2 GiB; ask for at least 2112m (a growth adds at least 64 MiB)` | ask for at least that much |
| `another volume or snapshot is being admitted on this host (the admission lock); try again in a minute` (in a `failed` outcome, with `; nothing changed`) | another growth or snapshot was checking the same disk; ask again |
| `12g is above the 8 GiB this target may grow to with huta data grow (the registry's data.grow_max); ask the operator` | ask for at most that, or ask the operator to raise `data.grow_max` or `data.size` |
| `the host disk can't hold a 70g volume: 30 GiB free, 80 GiB needed (every volume full, plus the 10 GiB reserve); free space on the host or ask the operator` | ask for less (the warning's "can grow it to" is the most), free room in the data instead (steps 5–10), or tell the owner the host disk needs room |
| `the data volume of <p>/<t> is not mounted; ask the operator (huta data ensure <p> <t>)` | tell the owner |
| `a grow plan of <p>/<t> is open: <id> waits for the owner (…)` / `… is being applied` | one at a time: wait for the owner's answer or the outcome (`huta data runs`), or 30 minutes |
| `<p>/<t> had 3 grow requests in the last 24 hours (at most 3, failed and rejected ones count); try again later or ask the operator` | wait; ask the owner what was wrong with the earlier ones |
| `a data operation of <p>/<t> is running; try again` | try again in a few seconds |
| `box <box> is not the configured pull container; ask the operator` (or `is no longer enrolled`) | your box no longer reaches the host the way it asked |
| outcome `failed`: `not enough disk for a 12g volume: …; nothing changed` (also `huta data grow was turned off (data.grow) since planning`, `the registry's data.grow_max is … now`) | the disk or the registry changed after you asked; nothing changed. Ask again if it still makes sense |
| outcome `failed`: `…; the approved size 12g is recorded, so the next huta data ensure <p> <t> (or release) finishes the growth` | the growth started but a step failed (the volume was unmounted, a tool failed, `the filesystem is 2 GiB after resize2fs, not 12 GiB`); the next release or the operator's `huta data ensure` completes it. Tell the owner |
| `huta submit`: `not enough disk for a 6g volume: …` | the release would grow the volume and the disk can't hold it; tell the owner (the operator lowers `data.size` or frees disk) |

`huta maint` (step 10):

| Answer | What to do |
|---|---|
| `the live release of <p>/<t> has no maint '<name>' (it has: …)` | check the name with `huta maint <p> <t>`; a new entry works once its release is live |
| `maint is off for <p>/<t> (the registry's data.maint); ask the operator` | the operator doesn't allow box maint on this target; ask, and say why |
| `nowhere to pin a recovery point before the maint (no [backup] on the host); ask the operator` | the host has no backup directory, so there is no undo: no run. Tell the owner |
| `nothing is live for <p>/<t>: [[maint]] comes from the live release` | release first |
| `the data volume of <p>/<t> is 99 % full (12.0 MiB free) and maint <name> needs 100.0 MiB free (its room); free room first …` | free room in cleanable directories (steps 5–7) or with a delete plan (step 9), or grow the volume (`huta data grow`, step 11); then run it again |
| `the data volume of <p>/<t> has 99 % of its inodes used (812 free) and maint <name> needs room to write; remove files first …` | too many files, not too many bytes: remove files (prune a cleanable cache, a delete plan), or grow the volume (`huta data grow`: a larger ext4 volume has more inodes). A maint that only deletes may say `room = "0"` in a release |
| `<p>/<t> had 12 maint runs in the last 24 hours, the most the registry allows (data.maint_per_day = 12, failures included); try later or ask the operator` | wait; look at `huta maint <p> <t>` for why the earlier runs failed before you try again |
| `a maint run of <p>/<t> is being applied (<id>); one data operation at a time …` / `an approved delete of <p>/<t> is being applied …` | wait for its outcome (`huta maint <p> <t> --result <id>`, `huta data runs`) |
| `busy: a release, backup or job of <p>/<t> is running; try again` | wait for it, then run the same command again |
| `a data operation of <p>/<t> is running; try again` | another `du`, `ls`, `rm` or `prune` runs; try again in a few seconds |
| `a release or data operation of <p>/<t> was interrupted; the operator runs huta reconcile <p> <t> first` | tell the owner |
| `a data import of <p>/<t> was interrupted; …` / `a backup copy of <p>/<t> is being rotated or pinned; try again in a minute` | tell the owner / try again |
| `the data volume of <p>/<t> did not answer in 5 s (a backup may have it frozen); try again in a minute` | try again |
| `box <box> is not the configured pull container; ask the operator` (or `is no longer enrolled`) | your box no longer reaches the host the way it asked; ask the operator |
| `maint <name> of <p>/<t> did not start: …; nothing ran (run <id>)` | the host couldn't start the unit (another data operation's unit may still run); try again in a minute, tell the owner if it repeats |
| in the outcome, `failed`: `the live release's maint <name> changed`, `a release went live since the maint was asked for`, `the copy before the maint failed: …`, `the live image: …` | nothing ran; ask again if it still makes sense (the copy failing: tell the owner) |
| `no maint run <id> of <p>/<t>` | the id is wrong, or the run is another target's |

## Not planned

A one-off command of your choosing on the live data (`huta data exec`, D5 in the plan) is
deferred: a command a box picks, approved by one press, is arbitrary code on the live data,
and its output is a read path. Until then a `[[maint]]` in a release does the same job. There
will never be a shell in the live container.
