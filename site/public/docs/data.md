# A full data volume

A target with `state.kind = "data"` has its own filesystem of a fixed size: the operator's
`data.size` in the host registry ([Runtime](runtime.md#data)). When it fills, every write fails
with "no space left" (`ENOSPC`), and an app that can't answer `/healthz` on a full disk can't
get a new release live either. This page is what to do from a dev box: see it coming, find what
fills it, and get room back.

What you can do today: read the warning, read `huta status`, and run `huta data du` and
`huta data ls`, which are read-only. In the directories your `app.toml` declares `cleanable`
(caches, temp files, old logs), `huta data rm` and `huta data prune` free room at once, with no
tap. Anything else is code in a release (a cleanup in the app or in a `[[jobs]]`), or the
operator grows the volume. Deleting elsewhere from a box (with the owner's tap and an undo) and
running the repo's own maintenance code on the live volume are *planned* (see
[Planned](#planned)).

## 1. The warning

`huta monitor tick` runs every minute on the host and looks at each mounted data volume. When
blocks **or** inodes reach the registry's `data.warn` (default 85 %), and again at 95 % and
99 %, the owner gets one Telegram message, where release messages go:

```
💾 shop/prod data 91% used (1.8 of 2 GiB, inodes 12%); in cleanable dirs: 0.4 GiB (huta data rm|prune); the host disk can grow it to 6 GiB (data.size, huta data ensure)
```

- Each level is said **once**. It is said again only after use has fallen 5 points below it
  and then climbed back (85 % fires again after use was under 80 %).
- Blocks and inodes are separate. Many small files can fill the inodes while plenty of space
  is left: `inodes 97%` means "too many files", not "too many bytes".
- "in cleanable dirs: N GiB" is how much of the use sits in the live release's `cleanable`
  directories, from the last `huta data du` of the whole volume (yours, another box's or the
  operator's), if that ran within a day and no `rm` or `prune` ran since. Without such a `du`
  the clause is left out: the warning itself never walks the volume.
- "the host disk can grow it to N GiB" is how far the operator could grow `data.size` today,
  with every other volume full and a reserve kept. "the host disk has no room to grow it" means
  growing isn't an option: room must come from the data.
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

## What to do next

1. **Is it the app's own leftovers?** Caches, temp files, old logs, stale imports. If they sit
   in a `cleanable` directory, `huta data prune` or `huta data rm` frees the room now (step 7 or
   6). If they don't, declare the directory `cleanable` in a release (when it really holds only
   disposable things) or add a cleanup to the app or a `[[jobs]]` entry
   ([Runtime](runtime.md#jobs)); a job runs in the live image with the data mounted, so it can
   delete under the data path. Then fix the code that leaves them: delete temp files when done,
   rotate logs, cap the cache.
2. **Can it shrink?** Compress old logs, `VACUUM` an SQLite database, recompress images. That
   is code too: a job or a step in the app. Most shrinking needs free room first: gzip writes
   the new file before it removes the old one, and `VACUUM` needs room the size of the database.
   On a full disk, free room (step 1) or grow the volume (step 3) first.
3. **Is it real growth?** Tell the owner what `du` showed and ask the operator to raise
   `data.size` in the registry (never shrink). The next release or `huta data ensure` applies it.
   The warning says how far the host disk allows.
4. **A deleted file can keep its room.** A process that still holds a deleted file open keeps
   its blocks until it ends. If use doesn't drop after a cleanup (the answer's open-files
   note), the next release (or the operator's `huta restart`) gives the room back.
5. **The release itself fails on a full disk.** A new release can't free room if it can't pass
   `/healthz`: make `/healthz` cope with a full disk (read-only checks), or ask the operator to
   grow the volume first.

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
| `<path> is not in a cleanable directory of the live release (cleanable: cache/, logs/); deletes elsewhere need the owner (planned: D3)` | the path is outside every cleanable directory of the **live** release. Nothing was removed, also not the other paths of the same request (`; nothing was removed`). Check the spelling (`cache/` doesn't cover `cache-old/`), declare the directory in a release, or ask the owner |
| `… (the live release declares no [state] cleanable directories) …` | the live release has no `cleanable`: add it to `app.toml` and release it |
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

## Planned

From the plan for this feature (not available yet):

- **Deletes elsewhere** (D3): `huta data rm` outside `cleanable` makes a plan the owner approves
  with one tap. The files are copied aside first, and the operator can put them back with
  `huta data undo`.
- **`[[maint]]`** (D4): the repo's own maintenance command (compress, `VACUUM`) run on the live
  volume with `huta maint`, with the site stopped, a recovery point pinned, and no network or
  secrets.
- A one-off command on the live data (D5) is deferred, and there will never be a shell.

Until these exist, freeing room outside `cleanable` is code in a release (step 1) or the
operator's work.
