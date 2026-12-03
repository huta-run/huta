# Approval

Production waits for a human. You cannot approve, and nothing you send through huta can
approve (see the known limit below for what the operator accepts with buttons).

There are two ways for the owner to approve a plan, and both run the same checks:

- **one tap in Telegram** (available when the operator has turned the buttons on): **✅ Deploy**
  or **❌ Reject** on the release's message in the configured Telegram topic (**✅ Send** for a
  [data snapshot](#data-snapshots), **✅ Delete (copied aside first)** for a
  [data delete](#data-deletes-outside-cleanable), **✅ Grow** for a
  [data volume growth](#growing-a-data-volume));
- **the host's command line** (always works, and is the fallback):
  `sudo huta approve <release>` or `sudo huta reject <release>`.

## One tap in Telegram

There is **one message per release, in one place**: the release's history message in the
configured Telegram chat or forum topic (`[telegram] history_chat` / `history_thread`).

1. For every new plan (a submit over either transport, a CLI submit, or a rollback) the host
   posts the release's history message and attaches two inline buttons to it, ✅ Deploy and
   ❌ Reject. huta sends and edits it itself through the Bot API; no chat assistant writes it.
   (The chat gateway's bot account can see it; see the known limit below.)
2. Each button carries its own capability string as `callback_data`: `huta:a:<22 chars>` for
   Deploy, `huta:r:<22 chars>` for Reject. That is 128 random bits each, single use, expiring
   with the plan (30 minutes). The host stores only their SHA-256 hashes. The strings are part of
   the message's keyboard: chat apps don't show them, but the bot account and any API client
   in the chat can read them, which is why only the owner's id is accepted.
3. A press reaches the chat gateway that polls the bot. A small deterministic relay plugin
   (`huta-press`, no LLM, never logs the data) claims the `huta` namespace, so the press never
   reaches a chat agent as text. It passes `{v, data, from_id, chat_id, message_id}` to the
   host's local press socket. The host accepts only connections from the configured relay
   user.
4. The host checks that the presser is the owner (`owner_id`), that the press came from the
   configured chat (`history_chat`, or the owner's own chat), that the secret matches an open
   plan and is unused (it is consumed atomically), that the press came from the same chat as
   that plan's message, and that the plan has not expired. A press after the 30 minutes marks
   the release `superseded`.
5. **Deploy** then runs `huta approve <release> --via telegram` as its own transient systemd
   unit, with exactly the command-line checks below (still planned, prod unchanged, sha on
   `main`, CI). **Reject** rejects the plan.
6. The message is edited as the release moves (deploying, live, not activated, needs a human,
   rejected), and the buttons are removed once the plan is decided.
7. If huta refused the press, the plugin replies in the chat with the reason:
   `this button is no longer valid`, `only the owner can approve`,
   `this button doesn't belong to this chat`, `not a huta button`,
   `this plan expired; submit again`. If huta could not be reached:
   `huta is unavailable; use sudo huta approve on the host`. Otherwise it says nothing; the
   gateway answers the button press itself, so there is no pop-up notice.

A CLI approve or reject, and an approve attempt that finds the plan expired, retire the
buttons: the keyboard is taken off the message and the strings stop working.

What this protects against: only the owner's Telegram id is accepted, and the press must come
from the same chat and the same message that carried the button. A lookalike button posted by
another bot or member can't approve anything, a used or expired string does nothing, and a
Reject string can't approve.

What it does **not** protect against (known limit): huta trusts the relay to report who
pressed. The secret strings are in the message's keyboard, which the bot account and every
chat client can see, and the relay may keep incoming updates on disk. So anything that runs as
the relay's Unix user (for example an AI agent of the chat bot with a shell) can read a Deploy
string and send a forged press with the owner's id. Use buttons only where that user runs
nothing you don't trust as much as an approver. Planned: a receiver that only huta controls (its
own bot token, readable by root only), so presses don't pass through the chat agent at all.
For a [data snapshot](#data-snapshots) the same limit means: a forged ✅ Send press can send
one artifact that is already prepared, validated and bound by its hash, and only to the box
that asked for it. Nothing else. For a [data delete](#data-deletes-outside-cleanable): a forged
press can delete only the entries of that plan's manifest, bound by its hash, and only after
they were copied aside (the operator's `huta data undo` puts them back for 7 days).

Operator setup (not something you do): `[telegram] history_chat` (and `history_thread`),
`owner_id`, `relay_user` and `buttons = true` in the host's `huta.toml`. Install the relay plugin
from the huta repo's [`openclaw-plugin/`](https://github.com/huta-run/huta/tree/main/openclaw-plugin) (see its README). Add the gateway's user to the
`huta-press` group and restart that user's systemd manager so the new group applies (a plain
service restart keeps the old groups). The buttons stay off until `buttons = true`, because an
unclaimed press would reach the chat agent as text, secret included.

## On the host's command line

1. Your `huta submit` produces a plan with a release id, and the owner is told (see
   [Notifications](#notifications)), including the line `sudo huta approve <release>`.
2. The owner reads it (`sudo huta show <release>`) and runs `sudo huta approve <release>` or
   `sudo huta reject <release>`.
3. Under the target's lock, `huta approve` checks everything again before acting (a button
   Deploy runs the same command):
   - the release is still `planned`;
   - it is less than **30 minutes** old (otherwise: state `superseded`,
     `plan expired; submit again`);
   - what is live is still what the plan was made against (otherwise: `superseded`,
     `prod changed since this plan was made; submit again`);
   - the effective config (host registry plus manifest) is unchanged (otherwise:
     `superseded`, `host config changed since this plan was made; submit again`);
   - the sha is still on `main` and CI is still green;
   - the certificate for the target is valid.
4. Then the `web` recipe runs: start the idle slot (no traffic) → `/healthz` must report the
   sha → the smoke checks pass on that slot over loopback → switch the vhost in one validated,
   graceful reload → the public `/healthz` and smoke checks pass through Cloudflare (otherwise
   traffic goes back to the old slot: `rolled-back`) → keep the old slot running for the
   target's `drain` seconds (default 10) → stop it. A target whose data allows one writer at a
   time stops the old slot first and copies the data before the new slot starts (a few
   seconds of 502; see [Runtime](runtime.md#one-writer-or-two-at-once)). Long requests,
   streams and websockets on the old slot can be cut.
5. The approved release ends in `live`, `nothing-activated`, `rolled-back` or `needs-human`.
   If it fails before the switch on a first deploy, the site keeps answering 503
   `not released yet`.

The log records how it was approved: `approved with the Telegram button` or
`approved on the host by <the sudo user>` (or `on the host (as root)`).

There is no automatic replan. After `superseded`, run `huta submit <target>` again.
Expiry is applied on an approve attempt: until then an old plan still shows `planned`.

The host registry accepts only `approve = "always"`: every release waits for a human.
Unattended releases are *planned*.

## What a plan shows

```
plan 1a2b3c4d · myapp → prod · state planned
  9f8e7d6c5b4a → 0123456789ab   image huta/myapp:0123456789ab-4f2c9a1b0e7d
  3 commits ahead of the live 9f8e7d6c5b4a
  image id sha256:4f2c9a1b0e7d...
  hosts: myapp.example.org · uid 20001 · slots [18300, 18301] · limits {...}
  egress: none
  class: code-only
  checks: on origin/main ✓ · CI green · built by dev
  plan hash 0f1e2d3c4b5a6978 · expires 14:32
```

- from → to: the live sha (or `(nothing live)`) and the new sha, and how they relate on GitHub:
  `N commits ahead of the live …`, `the same commit as the live … (a redeploy)`, or a warning:
  `⚠️ DOWNGRADE: goes back N commits from the live …`, `⚠️ NOT BASED ON LIVE: drops N commits
  of the live … and adds M`, `⚠️ can't compare: the live … is not in the repo (it moved, or its
  history was replaced)`, `⚠️ can't compare: shares no history with the live …`, or
  `⚠️ couldn't compare with the live …: <error>` when GitHub couldn't be asked. huta only warns;
  whether going back is right is the approver's call. A rollback always starts that line with
  `rollback: ` and never warns, whatever the comparison shows;
- the image name and immutable image id the host imported;
- the effective runtime config, decided by the host: env and secret names, egress, upstreams,
  the data volume (size, mount, one writer or concurrent, backup schedule, last backup), jobs,
  smoke checks, adopt, access log;
- `class`: `code-only` (only the image changes) or `infra` with the reasons;
- checks done; the plan hash; when it expires.

The Telegram message is shorter: project → target, release id, short shas, class, where it came
from, main and CI, the ⚠️ line when the plan goes back or isn't based on live (and the rollback
line), the state, and the expiry.

A rollback (`huta rollback <project> <target>`) is planned the same way, with
`· rollback to <release>` in the first line, and needs the same approval (buttons included).

## Data snapshots

A box's `huta snapshot request` ([commands.md](commands.md)) becomes a plan of its own once
the host has prepared the file: the repo's sanitize command ran on the last backup copy, then
its `check`, and the result passed validation (plain files and directories only, safe names,
size caps, no secret or canary value found). The owner approves **that exact file**, every
time, on every target.

The history message is titled `📦 DATA SNAPSHOT` and carries **✅ Send** / **❌ Reject** (or
`sudo huta approve <id>` / `sudo huta reject <id>`). Its lines are huta's own facts: the box
and its transport, the release and sha whose command made it, the backup copy's age (⚠️ past
24 hours), size, file count, sha256, how long the host keeps it (`keep`), and
`sanitized by the repo's command; huta did not inspect the content`. The box's reason comes
last, escaped, as `box says: …`, so it can't pose as a huta line.

- The plan expires 30 minutes after the file is ready; then the file is deleted (state
  `expired`).
- Approval re-checks, under the snapshot's own lock (never the target's lock, and it never
  touches the live release): the registry still allows the target snapshots with the same
  `keep`, the box is still allowed (in the project's `boxes`, still the configured pull
  container or still enrolled), the secret files the scan used are unchanged, and the file's
  sha256 and size still match. If anything changed, the plan is superseded and the file
  deleted; the box asks again.
- Send delivers the file to the box that asked (pull: its outbox) and deletes the host's own
  copy; the outbox copy is deleted after `keep`. Reject deletes the file.
- The message is edited as the snapshot moves: delivered, rejected, expired, and
  `🗑 deleted from the host` at the end.
- A forged press can send only this artifact to this box (see the known limit above).

## Data deletes outside cleanable

A box's `huta data rm` or `huta data prune` whose paths all lie outside the live release's
`[state] cleanable` directories ([A full data volume](data.md#9-deletes-outside-cleanable-the-owners-tap-and-an-undo))
becomes a plan of kind `data-rm`. The host walked the paths first, as the app's user, and wrote
a manifest of every entry (path, type, device, inode, size, mtime; at most 20 000); the plan
holds its sha256. One open delete plan per target.

The history message is titled `🗑 DATA DELETE` and carries **✅ Delete (copied aside first)** /
**❌ Reject** (or `sudo huta approve <id>` / `sudo huta reject <id>`; no `--confirm-data-loss`,
since there is an undo). Its first line is the warning:

```
⚠️ DATA DELETE shop → prod: 1 240 files, 3.1 GiB, largest uploads/tmp-import/batch-2026-10.zip, …; manifest 5be0f1c2a9d4; the site stops for the delete; the files are copied aside first (undo: huta data undo 7c1e09a2)
```

then the box that asked and its request, and up to 10 paths, largest first, each through the
log gate (secrets redacted, `log_drop` withheld, control and bidi characters as `\u…`) and
HTML-escaped.

- The plan expires after 30 minutes, as any plan.
- Approval re-checks, under the target lock: the same release is live, the registry's
  `data.rm` still allows it, the box is still in the project's `boxes` and still reaches the
  host over the transport it asked on (pull: the configured container; push: still enrolled,
  as for snapshots), the host has
  `[backup]`, and the manifest file still has its hash. If anything changed, the plan is
  superseded and the box asks again.
- Then the delete runs in its own systemd unit (`huta-dataop_<p>_<t>`), so the approval
  answers at once: the site stops, every entry that still matches is copied aside into the
  host's backup directory, only those are deleted, and the site starts again. The message is
  edited with the outcome: `✅ applied — deleted N files …; undo: huta data undo <id> (until
  …)`, `failed` (nothing was deleted) or `needs-human` (interrupted or failed while deleting;
  the undo copy holds every matched file). A crash after the delete completed (while the site
  starts or the outcome is written) still ends `applied`, marked `(finished by reconcile)`.
  The unit checks the plan, the box and its transport once more before it stops the site.

## Growing a data volume

A box's (or the operator's) `huta data grow <project> <target> <size>`
([A full data volume](data.md#11-the-volume-is-too-small-ask-to-grow-it)) becomes a plan of kind
`data-grow`. One open grow plan per target, at most 3 requests per target in 24 hours. The
history message is titled `💾 DATA GROW` and carries **✅ Grow** / **❌ Reject** (or
`sudo huta approve <id>` / `sudo huta reject <id>`):

```
💾 DATA GROW shop → prod  ·  4c1d9e2a
2 GiB → 12 GiB (cannot be shrunk later)
used 1.8 of 2.0 GiB
host disk: 252 GiB free, needs 22 GiB with the 10 GiB reserve
asked by box dev (pull)
the volume grows online: the site keeps running
```

"needs" is every huta volume on that disk full plus the host's reserve (`[disk] reserve`,
10 GiB by default): what the disk must hold for this growth to be safe.

- The plan expires after 30 minutes, as any plan.
- Approval re-checks, under the target lock and the data lock: the registry's `data.grow` and
  `data.grow_max`, the box's grant and transport, and the disk's room. If any fails, the plan
  is `failed` with the reason and nothing changed.
- Then, in the approving process (the button's approval unit, allowed 45 minutes; or `huta
  approve` on the command line), the approved size is recorded on the host before anything
  changes, and the image file, the loop device and the ext4 filesystem grow online; the
  filesystem's new size is checked. The site keeps running. The message is edited to
  `✅ applied — data volume grown to 12g` and the owner gets `💾 shop/prod data grown to 12 GiB`.
- Interrupted (a restart, a crash), the next monitor tick or reconcile starts a recovery unit
  for the target (up to 50 minutes), which finishes it and marks it `(finished after an
  interruption)`. Any failure ends the plan `failed` with the reason; one after the size was
  recorded says so, and the next release or `huta data ensure` completes it.

A release that would grow the volume (the operator raised `data.size`) shows it in its plan:
`💾 data volume grows 2 GiB → 6 GiB (cannot be shrunk later)`, and is refused at submit when
the disk can't hold it.

## Maint commands in a release

A release whose `app.toml` adds or changes a `[[maint]]` ([Contract](contract.md#maint)) lists
each one in its plan on a 🛠 line with the whole command, shell-quoted (control and bidi
characters as `\u…`), and a digest, so two different commands never look alike even when the
Telegram message has to be cut:

```
🛠 maint compact (new, dad5d37709c8): a box may run it on the live data at any time, without a tap; the site stops while it runs. Runs node scripts/compact.js --older-than 30d; at most 10 min, needs 200.0 MiB free; no network, no secrets; a copy is pinned first (undo for 7 days)
```

A removed one shows `🛠 maint compact removed`. Such a plan is `infra`: it always waits for
the owner's tap, and an offered one-tap ↩️ rollback never covers it. **This tap is the only
approval the command gets**: once that release is live, a granted box runs it on the live data
whenever it likes (`huta maint`), up to the registry's `data.maint_per_day`, with no further
message to approve. So read the command as you would a migration. Each run then sends the owner
a plain notice (`🛠 maint compact on shop/prod (box dev, run 92fa18ca): applied: …`); a run cut
off at its timeout sends `⚠️ 🛠 maint … needs a human: …; the site stays STOPPED`, with the two
ways on (`huta start <p> <t>` or `huta data undo <id>`).

## Notifications

Configured by the operator, all available:

- **Telegram history** (`[telegram] history_chat, history_thread, token_json, token_keys` in the
  host's `huta.toml`): the host keeps **one message per release** in a chat or forum topic and
  edits it as the release moves: waiting for approval (with `sudo huta approve <release>` and
  the expiry time), approved / deploying, live (with links to the hosts and the slot), not
  activated / needs a human / rejected / expired (with the reason), and replaced when a newer
  release goes live. With buttons turned on, this same message carries ✅ Deploy / ❌ Reject
  while the plan waits (above).
- **Watch window** (targets with `watch` in the registry): after a release goes live, the
  host watches it for a while (15 minutes by default) and adds a line to its history message:
  `👀 watching until 14:32`, then `✓ quiet for 15 min`, or `⚠️ <reasons>` as soon as something
  is wrong (new Bugsink issues, a jump in error events, the public health failing three times
  in a row, a container restarting, OOM-killed or stopped), or `❔ watch unknown: <why>` when
  a source didn't answer through the window. A `⚠️` or `❔` verdict also sends a reply to the
  message, which notifies. `sudo huta watch <release>` shows the details.
- **↩️ Roll back** (with buttons turned on): while the watch is open and for 2 hours after it,
  the live release's message also carries `↩️ Roll back` (unless the live release is itself a
  rollback, or there is nothing to go back to). One press by the owner plans a rollback to the
  release before it, fixed when the button was shown, and approves it at once when the target
  keeps no one-writer data or database and the plan is code-only with nothing else to warn
  about; otherwise the plan waits with its own ✅ / ❌ buttons. A press is single-use. When the
  old code can't run any more (the release is no longer live, or its schema moved on), the
  reply says why and points to `huta rollback` / `huta restore`.
- **Fallback** `platform.notify` (an argv that gets a plain-text message on stdin when a plan
  waits), used only when no Telegram history is configured.

A failure to notify never affects a release.
