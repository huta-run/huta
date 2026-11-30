# A full data volume

A target with `state.kind = "data"` has its own filesystem of a fixed size: the operator's
`data.size` in the host registry ([Runtime](runtime.md#data)). When it fills, every write fails
with "no space left" (`ENOSPC`), and an app that can't answer `/healthz` on a full disk can't
get a new release live either. This page is what to do from a dev box: see it coming, find what
fills it, and get room back.

What you can do today: read the warning, read `huta status`, and run `huta data du` and
`huta data ls`, which are read-only. To free room you change the app (a cleanup in code or in a
`[[jobs]]`) or ask the operator to grow the volume. Deleting from a box and running the repo's
own maintenance code on the live volume are *planned* (see [Planned](#planned)).

## 1. The warning

`huta monitor tick` runs every minute on the host and looks at each mounted data volume. When
blocks **or** inodes reach the registry's `data.warn` (default 85 %), and again at 95 % and
99 %, the owner gets one Telegram message, where release messages go:

```
💾 shop/prod data 91% used (1.8 of 2 GiB, inodes 12%); the host disk can grow it to 6 GiB (data.size, huta data ensure)
```

- Each level is said **once**. It is said again only after use has fallen 5 points below it
  and then climbed back (85 % fires again after use was under 80 %).
- Blocks and inodes are separate. Many small files can fill the inodes while plenty of space
  is left: `inodes 97%` means "too many files", not "too many bytes".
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

 allocated    apparent     files  directory
   1.1 GiB     1.1 GiB      9102  uploads/
 904.2 MiB   900.8 MiB      9050  uploads/originals/
 410.5 MiB   352.0 MiB     38400  cache/
 398.0 MiB   340.1 MiB     38012  cache/thumbs/
 220.3 MiB   220.1 MiB         2  db/
 180.0 MiB   180.0 MiB        52  uploads/tmp-import/
  64.0 MiB    63.9 MiB       706  logs/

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

## What to do next

1. **Is it the app's own leftovers?** Caches, temp files, old logs, stale imports. Fix the
   code that leaves them: delete temp files when done, rotate logs, cap the cache. To clear
   what is there now, add a cleanup to the app or a `[[jobs]]` entry
   ([Runtime](runtime.md#jobs)) and release it. A job runs in the live image with the data
   mounted, so it can delete under the data path.
2. **Can it shrink?** Compress old logs, `VACUUM` an SQLite database, recompress images. That
   is code too: a job or a step in the app. Most shrinking needs free room first: gzip writes
   the new file before it removes the old one, and `VACUUM` needs room the size of the database.
   On a full disk, free room (step 1) or grow the volume (step 3) first.
3. **Is it real growth?** Tell the owner what `du` showed and ask the operator to raise
   `data.size` in the registry (never shrink). The next release or `huta data ensure` applies it.
   The warning says how far the host disk allows.
4. **A deleted file can keep its room.** A process that still holds a deleted file open keeps
   its blocks until it ends. If use doesn't drop after a cleanup, the next release (or the
   operator's `huta restart`) gives the room back.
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

## Planned

From the plan for this feature (not available yet):

- **Cleanable directories** (D2): `cleanable = ["cache/", "tmp/", "logs/"]` under `[state]`
  in `app.toml`, so `huta data rm` and `huta data prune --older-than 14d` can empty those
  directories at once, without a tap. `du` would mark them, and the warning would say how much
  of the use they hold.
- **Deletes elsewhere** (D3): `huta data rm` outside `cleanable` makes a plan the owner approves
  with one tap. The files are copied aside first, and the operator can put them back with
  `huta data undo`.
- **`[[maint]]`** (D4): the repo's own maintenance command (compress, `VACUUM`) run on the live
  volume with `huta maint`, with the site stopped, a recovery point pinned, and no network or
  secrets.
- A one-off command on the live data (D5) is deferred, and there will never be a shell.

Until these exist, freeing room is code in a release (step 1) or the operator's work.
