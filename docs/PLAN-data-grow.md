# Plan: the disk reserve, and growing a data volume with one tap

Status: **built** (2026-12-03: R1, R2, R3; code in `data.py`, `datagrow.py`, `datause.py`,
`snapprep.py`, `cli.py`; tests in `tests/test_data_grow.py` and `DataGrowCrash`). Follows [PLAN-data-files.md](PLAN-data-files.md) (D1–D4 built).
Codex, grok and agy reviewed the reserve question; their findings are folded in below.

## Why

1. **The reserve is an unexplained number.** Creating or growing a data volume (or a snapshot
   scratch image) is refused unless the disk could hold every huta image full plus
   `RESERVE = 20 GiB` (`data.py:28`, from DESIGN-v1 with no derivation). It is checked once, at
   growth; nothing guards it afterwards, while docker, logs and backups keep eating the disk.
   Every sparse image then hits ENOSPC at once, and the host with them.
2. **The images are counted on the wrong disk.** `_outstanding` (`data.py:152`) and
   `snapprep.room_check` (`snapprep.py:338`) add up every image under the state dir without
   checking it lives on the filesystem whose free space they compare against.
3. **Growth is operator-only and invisible in the plan.** Only a registry edit plus `huta data
   ensure` or a release grows a volume. A box agent that sees the volume filling can only tell a
   human to edit `/etc/huta/projects.d/<p>.toml`. A release that grows shows only
   `changed: data`, and its room is checked only when it runs, after the owner approved it.

## What the reserve is for (the text the docs will carry)

Data images are sparse: a 12 GiB image takes on disk only what the app wrote. huta grows one
only if the disk could hold **every** huta image full and still keep the reserve free for
everything else on that disk that keeps writing: the images of the next releases (docker pulls
1–4 GB per image), the build cache, logs (`[logs] max_total`, 2 GiB by default), journald, OS
updates, backup copies when they share the disk. Those don't grow with the disk's size but with
what the host runs, so the reserve is a fixed amount, not a percentage. Default **10 GiB**: a
couple of releases' images, the logs, an OS update, about twice over. The operator sets it with
`[disk] reserve` in `huta.toml` (a small VPS: `"4g"`; a busy build host: more). ext4 already
keeps 5 % for root on top of it (huta measures `f_bavail`, which excludes it).

## R1. The reserve: configurable, on the right disk, watched

- `huta.toml`: `[disk] reserve = "10g"` (size, `1g`..`500g`; default 10 GiB). One value for
  the host. Parsed into `Platform`.
- One shared function in `data.py`, `room(platform, path, exclude=None) -> Room` (free bytes,
  the reserve, what every huta image **on the same filesystem as `path`** (by `st_dev`) may
  still allocate, deduplicated by (dev, inode)). `_check_room`, `max_size` and
  `snapprep.room_check` all use it; the duplicated loop in snapprep goes.
- The monitor tick (in `datause.warn_tick`'s pass, no `[monitoring]` needed, same state file
  and rearm rules) checks the filesystem of the state dir, and of `[backup] dir` when it is a
  different filesystem:
  - **free < reserve** → `🟥 host disk <path>: 7.9 GiB free, under the 10 GiB reserve huta keeps
    for releases, logs and backups. Free space on this disk (docker image/builder prune, old
    logs); huta grows no volume until then.`
  - **free < what the images may still allocate + reserve** (overcommit) → `⚠️ host disk
    <path>: 28 GiB free; huta's data volumes may still grow into 22 GiB and the reserve is
    10 GiB. If they fill, every volume and the host run out of space together. Free space on
    this disk or move something off it.`
  One message per filesystem per condition, rearmed when it clears with 1 GiB of slack. Event
  `host-disk`. Never deletes or stops anything.
- `huta status` (host) prints one `disk` line per such filesystem when either condition holds.
- The fill warning's "the host disk can grow it to N GiB" (`datause.py:815`) keeps its meaning,
  now from `room()`.

Not now (recorded as later): counting future backup growth on a shared disk (one extra copy
of the not-yet-copied data per volume: `--link-dest` links unchanged files); a retried snapshot
prepare charging its existing scratch image twice. (Built after review: one host-wide admission
lock, `data.admission`, held from the room check until the commitment is durable, and `room()`
counting each volume's grow file, so two concurrent growths can't spend the same reserve; an
interrupted growth recovered in its own unit, not in the monitor tick.)

## R2. Growing a volume with one tap (`huta data grow`)

A box (or the operator) asks; the owner approves in Telegram; huta grows it online.

- **Request**: `huta data grow <p> <t> <size>` (client on a box, and host). Refused when:
  the target has no data volume; the registry's `data.grow = false`; `<size>` isn't larger than
  the volume's current size; it is above `data.grow_max` (registry, a size; default 64 GiB;
  never above the registry cap of 512 GiB); the disk can't hold it (`room()`, as `ensure`
  would refuse: the message says how much is free and how much it needs); a `data-grow` plan of
  this target is already waiting (the new request replaces nothing: reject or approve the
  waiting one first).
- **Plan**: a row in `plans` of kind `data-grow`: target, from (current volume size), to,
  requester, the disk figures at request time. Telegram card `💾 DATA GROW <p>/<t>`:
  `2 GiB → 12 GiB (cannot be shrunk later)`, `used 1.0 of 1.9 GiB`, `host disk: 252 GiB free,
  needs 33 GiB with the 10 GiB reserve`, `asked by box dev (pull)`. Button `✅ Grow`. The plan
  is bound like the others (hash of the rendered fields; the usual expiry and Reject).
- **Approve** (Telegram or `huta approve <id>` on the host): under the target lock, then
  `_data-<t>` (wait=0); the room is checked again (refused → the plan fails with the reason, the
  owner is told); the approved size is written to `<state>/data/<p>/<t>.grow.json`
  (`{"bytes": …, "plan": id, "at": …}`, root 0600, written atomically) **before** the image
  grows; then the shared grow steps (truncate, `losetup -c`, `resize2fs`, the same code as
  `ensure`). The site keeps running. Plan → `applied`; event `data-grow`; the owner gets
  `💾 <p>/<t> data grown to 12 GiB`.
- **The size that counts** is `max(registry data.size, the approved grow file)`:
  `data.size_bytes(platform, t)`, used by `ensure`, the room check, `huta data status`, the
  release path. The registry stays the operator's file: huta never rewrites it.
  `huta data status` says `12g (grown by plan <id> on <date>; the registry says 2g)`. If the
  operator later sets the registry above it, the file no longer matters (left in place, harmless;
  `ensure` removes it when the registry is at or above it).
- **Crash**: the grow file is written before any image change, and every grow step checks what
  is really there, so the next `ensure` (each release, `huta data ensure`, and the monitor's
  sweep) finishes an interrupted growth. The sweep also settles an `approved` `data-grow` row
  whose process is gone: if the volume is at the size, `applied`; otherwise it runs the grow
  steps (idempotent) under the same locks, then `applied` or `failed` with the reason. No
  phase file is needed (no step leaves the site in a state the release flow must know about).
- **Rate**: at most one waiting `data-grow` plan per target; at most 3 grow requests per
  target per 24 h (failed and rejected ones count).

## R3. Growth in a release plan

- When `ensure` would grow the volume (the size that counts > the image's size), the release
  plan gets a change line `💾 data volume grows 2 GiB → 12 GiB (cannot be shrunk later)` and
  the room is checked when the plan is made: a release whose growth the disk can't hold is
  refused before anyone approves it, with the same message as `ensure`. This is in the plan's
  change lines only, not in `effective`, so `tests/golden/` doesn't change.

## Docs (same commits)

- `site/public/docs/data.md`: a new section "The volume is too small: ask to grow it", with
  `huta data grow`, what the owner sees, the reserve explained (the paragraph above), the
  refusals table rows; steps that today say "ask the operator to grow `data.size`" say
  `huta data grow` instead.
- `site/public/docs/runtime.md` (Data): what the size is, who sets it at onboarding (the
  operator's `data.size`; small sites usually get 1–2 GiB), and that a project expecting more
  says so in its server request and, later, asks with `huta data grow`.
- `site/public/docs/start.md` / the onboarding text (wherever a repo lists "what we need from
  the server"): state the expected data size and growth.
- `site/public/host.md`: `[disk] reserve`, the host-disk warnings, `data.grow` / `grow_max`.
- `site/public/docs/commands.md`, `approval.md`, `rules.md`, `faq.md` as they apply;
  `docs/ARCHITECTURE.md` (the data volume, the plan kind, crash handling, the monitor);
  `docs/DESIGN-v1.md:270` gets a note that the 20 GiB rule is replaced; llms index line and
  `llms-full` regenerated.

## Tests

R1: reserve parsing and default; `room()` ignores images on another filesystem (fake st_dev)
and counts hard-linked images once; snapprep uses it; both host-disk messages, once each,
rearm. R2: request refusals (each row of the table), plan card text, approve grows (fake host),
re-check on approve, the grow file and the size that counts, Reject, expiry, rate limit,
crash after each grow step (test_crash: `DataGrowCrash`, the sweep finishes it). R3: the plan
line and the plan-time refusal; goldens unchanged.
