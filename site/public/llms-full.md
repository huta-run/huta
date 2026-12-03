# huta

> huta releases projects to one server you own. An agent or person builds a container image on a dev box and asks for a release; the host verifies the commit (on `main`, and CI green when the target requires it), reads `deploy/app.toml` from git at that sha, checks the image's labels, user and platform, writes a plan, and waits for a human to approve. Then it starts the new release on an idle slot, checks that `/healthz` reports the sha, switches the vhost in one graceful reload, and stops the old slot after a short drain (long requests, streams and websockets can be cut). Status: v2. Available: the `web` recipe (one HTTP container, or several components per target, below), with what the host's operator grants per target: secrets and settings as environment variables (a dev box can send a secret's value; it goes live with the next release the owner approves); outbound HTTPS through an allowlisting proxy by hostname, and named host services (upstreams), with no DNS or other route out; a data volume of a fixed size mounted at one path, with consistent backups shipped off the server; scheduled jobs in the live release's image, optionally also run after each release; smoke checks on the new slot before the switch and public checks after it, with an automatic switch back; adopting a live site's vhost at the first release. Two transports (pull: a dev box on the same host with a shared inbox; push: any dev box over an ssh forced command plus a registry on the host), approval by the owner with one tap (✅ Deploy / ❌ Reject buttons on the release's Telegram history message, single-use secrets) or with `huta approve` on the host's command line (the fallback), and a Telegram history message per release, edited as it moves. Read-only debug access from a box: `huta status` (releases, and each slot's state, memory, pids and cpu against the limits, health now, data, backups, egress connections), `huta log`, `huta jobs`, `huta logs` (the target's container output, redacted by the host, kept 7 days, including a slot that never became healthy), `huta egress-log` (what the egress proxy refused), `huta traffic` (requests per minute by status class, each 5xx), `huta crashes` (Bugsink issues), `huta diag` (a `[[diag]]` from app.toml, run without network or secrets against the last backup copy), and `huta data du|ls` (what fills the data volume: directory sizes and file counts, and file names where the operator allows them; the owner gets a Telegram warning at 85, 95 and 99 % of blocks or inodes). Freeing room from a box: `huta data rm|prune` empty the directories the live release's `app.toml` declares `[state] cleanable` (caches, temp files, old logs), at once and without a tap, as the app's user and confined to the volume; the owner gets a `🧹` notice. Anywhere else in the volume the same commands make a plan the owner approves with one tap (`🗑 DATA DELETE`, a manifest of every entry bound by its hash): the site stops briefly, the entries that still match are copied aside on the host, then deleted, and the operator can put them back with `huta data undo` for 7 days; `huta data runs` shows the plans and their outcomes. Shrinking with the app's own logic: `huta maint` runs a `[[maint]]` the live release's `app.toml` declares (the owner approved its command with that release, shown in full on a 🛠 plan line) on the live data volume, with no tap: the site stops, a copy is pinned as a recovery point for 7 days (`huta data undo`), one container runs the command in the live image with no network and no secrets, and the site starts again; a run cut off at its timeout leaves the site stopped for the operator; its output stays on the host unless the operator allows it. Growing a data volume: `huta data grow` asks the owner (one tap, `💾 DATA GROW`); on approval the host grows it online while the site runs, never shrinks it, and only while the host disk could hold every volume full plus a reserve (10 GiB by default, `[disk] reserve`); the owner is also told when a host disk falls under that reserve. Also available (v2): several containers per target (a web, an API, workers; one slot is the whole set), schema migrations that run exclusive with a pinned restore point and restore plans to go back, gateways (a public hostname for a service huta doesn't run), and Postgres per target (huta runs it: pinned image, own volume and networks, app and migrate roles, dumps, planned upgrades). and publishing to Cloudflare Pages and Workers as a step of a release (files copied out of the image without running it, a pinned wrangler with egress to Cloudflare only). Migrations can also run online (the old release serving) when the repo, the host and the old release's runs_on all allow it. Monitoring hooks, in part: a Bugsink project and Matomo site per target, made by the host, and their variables (`SENTRY_DSN`, `SENTRY_RELEASE`, `SENTRY_ENVIRONMENT`, `MATOMO_SITE_ID`) when app.toml asks (`[monitor] env`). Data snapshots: `huta snapshot request` gets a copy of a target's data made by the repo's own `[[snapshot]]` sanitize command from the last backup copy (no network or secrets), validated by the host (plain files, size caps, no secret value found), approved by the owner file by file (✅ Send / ❌ Reject on a `📦 DATA SNAPSHOT` message, or `huta approve`), delivered to the box's outbox on the pull transport and deleted after the registry's `keep`. Planned, not available: unattended releases, snapshot delivery over push and snapshots of Postgres targets, monitoring's job checks (available: the per-minute probe of each site, a watch window after each release, and a ↩️ roll-back button on the release's Telegram message), plain-HTTP egress.

If you are an agent running on an empty server and asked to **set it up as a huta host**, follow https://huta.run/host.md step by step (it diagnoses the server first, then asks the human before each change). If you are an agent asked to **install the huta client** on a machine, follow https://huta.run/install.md step by step (it tells you what to ask the human and what to confirm before touching the server). If you are an agent asked to deploy a project with huta, read the start page first, check its prerequisites, then follow it in order. Everything is also in one file: https://huta.run/llms-full.md

This index is served as https://huta.run/llms.md; `/llms.txt` and `/llms-full.txt` are the same content under the llms.txt-convention names.

## Docs

- [Set up a host](https://huta.run/host.md): for an agent on an empty VPS: read-only diagnosis, what to ask, Docker, Caddy, Tailscale, firewall with a timed undo, installing huta, the two tokens, egress, registry and ssh for dev boxes, optional Telegram and backups (the disk reserve, host-disk warnings, `data.grow`), verify
- [Install the client](https://huta.run/install.md): for an agent asked to set up a dev box: what to ask, what to confirm, `huta enroll` on the server, `install-client.sh --settings`
- [Start here](https://huta.run/docs/start.md): prerequisites to check first, then the checklist: what to add to the repo, how to test, build and submit, what you cannot do, what to tell the human
- [Contract](https://huta.run/docs/contract.md): every `deploy/app.toml` key (`[state]` with `cleanable`, `data`, `concurrent_safe`, `[[smoke]]`, `[[jobs]]`, `[[snapshot]]`, `[[maint]]`) and what huta refuses, the TOML top-level-keys pitfall, enforced image rules vs recommended patterns, `/healthz`, the host registry fields the operator fills in
- [Runtime](https://huta.run/docs/runtime.md): what the app gets at run time and how to write it: secrets and env, egress through `HTTPS_PROXY` (no DNS), upstreams, the data volume (its size: set by the operator at onboarding, grown later with `huta data grow`; one writer vs concurrent, per-slot files, backups, cleanable directories that may vanish at any time, what a `[[maint]]` run gets), jobs, smoke checks and automatic revert, the headers the app receives (`CF-Connecting-IP`)
- [A full data volume](https://huta.run/docs/data.md): the warning at 85 % (blocks or inodes), the `huta status` data line, `huta data du` and `huta data ls` with real output, what the registry's `browse` allows, `[state] cleanable` directories and `huta data rm` / `huta data prune` (no tap, `--dry-run` first, freed vs unlinked and files still open, the owner's 🧹 notice), deletes elsewhere as a plan the owner approves (what the owner sees, the site stops briefly, the copy aside, outcomes, `huta data undo`, `huta data runs`, when to prefer cleanable), `[[maint]]` and `huta maint` (the repo's own shrinking code on the live volume: what the owner approves, what the host does, the output, outcomes, undo, how to write a good one), `huta data grow` (ask the owner to grow the volume with one tap: the request, what the owner sees, online growth, the disk reserve explained, growth in a release plan), what to do next (cleanup in code or a job, real growth), the refusals
- [Moving a live site](https://huta.run/docs/moving.md): taking over a site that already runs on the server: what to move into the image, data import, secrets import, adopting the old vhost at the first release
- [Dockerfile patterns](https://huta.run/docs/dockerfile.md): copy-paste Dockerfiles for a tiny static site and a small HTTP service, and a local test
- [Commands](https://huta.run/docs/commands.md): `huta pack / submit / status / log / jobs / logs / egress-log / traffic / crashes / diag / data / maint / snapshot / login`, `client.toml`, host commands, what each prints, release states and the three outcomes
- [Transports](https://huta.run/docs/transports.md): pull and push, setup for each (push: one host user `huta-<box>` per box), the request format, single-use request ids, snapshots in the outbox
- [Approval](https://huta.run/docs/approval.md): one-tap Deploy / Reject buttons in Telegram and the CLI fallback, the checks both run, what a plan shows, 30-minute expiry, data snapshot plans (✅ Send), data delete plans (✅ Delete, copied aside first), data grow plans (✅ Grow, online), 🛠 maint commands in a release (the only approval they get), notifications
- [Rules](https://huta.run/docs/rules.md): releases are commits on main, secrets only on the host (never in the repo or image; a box may send a value with `huta secret set`, or set one target's own env with `huta env`, staged until an approved release), scheduled jobs policy, debug access (status, log, jobs, logs, egress-log, traffic, crashes, diag and data du/ls), freeing room in cleanable directories (data rm/prune) and elsewhere with the owner's tap, growing the volume with the owner's tap (data grow), `huta maint` (no tap, site stopped, counts not records), data snapshots (what to write, what huta promises and can't), only the owner approves, when to ask a human
- [FAQ](https://huta.run/docs/faq.md): exact refusal messages and Telegram button replies, and what to do about each

## Optional

- [Everything in one file](https://huta.run/llms-full.md): this index and all pages above, concatenated (alias: `/llms-full.txt`)
- [Landing page](https://huta.run/): the human overview


---

<!-- https://huta.run/host.md -->

# Set up a huta host

> For an agent running **on an empty server** and asked something like **"set this server up
> for huta, https://huta.run/host.md"**. The human installed you on a fresh VPS so you can do
> this for them. Follow the steps in order. Steps marked **ASK** need the human. Steps marked
> **CONFIRM** change the server: show the exact commands, say what they do, and wait for a
> clear yes. Never paste a token into chat or a command line: the human types each one at a
> hidden prompt.

What you're setting up: this server becomes a **huta host**. It runs projects as containers
behind Caddy and Cloudflare, and releases them only after the owner approves. Dev boxes (a
laptop, a build machine) reach it over Tailscale; each is set up later with
[install.md](https://huta.run/install.md).

What this guide sets up: the push transport (dev boxes over ssh and a registry), approval with
`sudo huta approve` on the host, and optionally Telegram history messages. Not here: the pull
transport (a dev container on this same host, see
[transports.md](https://huta.run/docs/transports.md)) and one-tap Telegram buttons (they need a
chat gateway plugin, see [approval.md](https://huta.run/docs/approval.md)).

## Ground rules

- **Never lock the human out.** Before any change to ssh or the firewall, ask the human to keep a
  second ssh session open, apply the change with a timed undo (shown below), test a new login,
  and only then cancel the undo.
- Before editing a file under `/etc`, copy it next to itself as `<file>.bak-huta-<date>`.
- Never `flush ruleset` in nftables: it would also delete Docker's and Tailscale's rules.
- Never print a secret. To check one exists: `sudo test -s <file> && echo set`.
- Never use `StrictHostKeyChecking=no`, `curl | sh` from a site you weren't told to use, or
  `insecure-registries`.
- If a check fails and the fix isn't in this guide, stop and tell the human what you found.

## 1. Diagnose (read-only)

Run this block. It changes nothing (`sudo -n` fails instead of asking for a password):

```sh
echo "== os";      . /etc/os-release; echo "$PRETTY_NAME"; uname -r; uname -m
echo "== virt";    systemd-detect-virt || true
echo "== me";      id; sudo -n true && echo "sudo ok" || echo "NO passwordless sudo"
echo "== size";    nproc; free -h | sed -n 2p; df -h / | tail -1
echo "== cgroup";  stat -fc %T /sys/fs/cgroup
echo "== loop";    sudo -n losetup -f 2>&1
echo "== tools";   for c in python3 git openssl nft docker caddy tailscale fsfreeze mkfs.ext4 resize2fs; do printf '%-10s %s\n' "$c" "$(command -v $c || echo MISSING)"; done
python3 -c 'import sys; print("python", sys.version.split()[0], "ok" if sys.version_info >= (3, 11) else "TOO OLD")'
docker version --format 'docker {{.Server.Version}}' 2>&1; docker compose version 2>&1
echo "== ports";   sudo -n ss -ltnup | awk 'NR==1 || /LISTEN|UNCONN/' | head -40
echo "== firewall"; sudo -n nft list tables 2>&1; command -v ufw >/dev/null && sudo -n ufw status 2>&1 | head -1; systemctl is-active firewalld 2>/dev/null
echo "== ssh";     sudo -n sshd -T 2>/dev/null | grep -Ei '^(port|permitrootlogin|passwordauthentication|allowusers|allowgroups) '
grep -n '^Include' /etc/ssh/sshd_config
echo "== addr";    ip -4 -br addr | grep -v '^lo'; ip -6 -br addr | grep -v '^lo'
echo "== huta";    ls -la /etc/huta /opt/huta 2>&1 | head
```

Read the result against this table. **Blockers** stop the setup; tell the human.

| Check | Needs | If not |
|---|---|---|
| os | Debian 12/13 or Ubuntu 22.04/24.04 (systemd, apt) | other distros work in principle; say this guide assumes apt and ask before going on |
| arch | `x86_64` | **blocker**: huta runs `linux/amd64` images only |
| virt | `kvm`, `xen`, `vmware`, `microsoft`, `none` | `openvz`, `lxc`: **blocker** (no own kernel: Docker, nftables and loop devices don't work properly) |
| sudo | `sudo ok`, or you are root | ask the human to run you as a user with passwordless sudo |
| size | 2 GB RAM and 20 GB free at least | small sites fit in 1 GB; say it's tight |
| cgroup | `cgroup2fs` | **blocker** (status and limits read cgroup v2) |
| loop | prints `/dev/loopN` | data volumes won't work; projects without `data` still do. Tell the human |
| python | 3.11 or newer | Debian 12 / Ubuntu 24.04 have it; Ubuntu 22.04 needs a newer Python: ask |
| ufw / firewalld | not active | ask before replacing it with nftables (step 4) |
| ssh | keys only (`passwordauthentication no`) | not a blocker; recommend it in the report |
| huta | nothing there | if `/etc/huta` exists, this host is already set up: stop and ask what they want |

Note the ssh `port`, any `allowusers` line, the public IPv4 address (`<ipv4>`) and whether the
server has IPv6 (`<ipv6>`).

## 2. ASK: what you need, in one message

1. **Domains.** Which domains will sites live on? Each must be a zone on the human's Cloudflare
   account (huta only serves sites through Cloudflare, proxied, "orange"). These become
   `<zones>`.
2. **A name for this host**, short, lower case (for example `web1`). This is `<host>`.
3. **Tailscale.** Do they have a tailnet? Dev boxes reach the host over it. If not, they need
   a free account at tailscale.com first.
4. **Which huta to install**: the public repository https://github.com/huta-run/huta (the
   default), or their own fork or copy.
5. **Optional, Telegram:** do they want a message per release in a Telegram chat? Then they need
   a bot (from @BotFather) that can post there, and the chat's id.
6. **Optional, backups:** will any project keep data (a SQLite file, uploads)? Then where should
   copies go off this server (another server, S3, a NAS)? You can set this up later.

## 3. Base packages (CONFIRM)

```sh
sudo apt-get update
sudo apt-get install -y python3 git openssl nftables e2fsprogs util-linux curl ca-certificates gnupg
```

**Docker** (from Docker's own apt repository; the distro's `docker.io` is often too old):

```sh
sudo install -m 0755 -d /etc/apt/keyrings
. /etc/os-release
curl -fsSL "https://download.docker.com/linux/$ID/gpg" | sudo gpg --dearmor -o /etc/apt/keyrings/docker.gpg
echo "deb [arch=amd64 signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/$ID $VERSION_CODENAME stable" | sudo tee /etc/apt/sources.list.d/docker.list
sudo apt-get update && sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin
```

Then `/etc/docker/daemon.json` (write it with your file tool, then `sudo systemctl restart
docker`):

```json
{ "log-driver": "json-file", "log-opts": { "max-size": "10m", "max-file": "3" }, "live-restore": true }
```

**Caddy** (the stock package is enough: huta brings its own certificates):

```sh
curl -fsSL https://dl.cloudsmith.io/public/caddy/stable/gpg.key | sudo gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -fsSL https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt | sudo tee /etc/apt/sources.list.d/caddy-stable.list
sudo apt-get update && sudo apt-get install -y caddy
```

Replace `/etc/caddy/Caddyfile` (back up the package's one first) with:

```
# Sites are one file each in Caddyfile.d. huta writes its own there (they start with
# "# managed-by: huta"); add hand-written ones beside them, never edit huta's.
import /etc/caddy/Caddyfile.d/*.caddy
```

```sh
sudo install -d -m 0755 /etc/caddy/Caddyfile.d
sudo install -d -m 0755 -o caddy -g caddy /var/log/caddy
sudo caddy validate --config /etc/caddy/Caddyfile && sudo systemctl reload caddy
```

**Tailscale:**

```sh
curl -fsSL https://tailscale.com/install.sh | sudo sh
sudo tailscale up
```

`tailscale up` prints a login URL: give it to the human and wait until they've logged in.
Then `tailscale ip -4` (the host's tailnet address) and `tailscale status --self --json | python3
-c 'import json,sys; print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))'` (its tailnet
name, `<host>.<tailnet>.ts.net`, call it `<tsname>`). Ask the human to check that **MagicDNS** and
**HTTPS certificates** are on in the Tailscale admin console (DNS page): the registry uses them.

## 4. Firewall (CONFIRM, timed undo)

The firewall lets in ssh, the web ports and Tailscale, and drops everything else. Docker and
Tailscale keep their own tables; this file only resets its own.

`/etc/nftables.conf` (replace `22` with the ssh port from step 1):

```
#!/usr/sbin/nft -f
# Resets only our tables: never `flush ruleset` (Docker and Tailscale have their own).
table inet filter
delete table inet filter
table inet filter {
	chain input {
		type filter hook input priority filter; policy drop;
		ct state established,related accept
		ct state invalid drop
		iif "lo" accept
		iifname "tailscale0" accept
		meta l4proto { icmp, ipv6-icmp } accept
		tcp dport 22 accept comment "ssh"
		tcp dport { 80, 443 } accept comment "caddy (huta vhosts also refuse non-Cloudflare peers)"
		udp dport 41641 accept comment "tailscale direct"
		iifname "dp-*" tcp dport 4880-4899 accept comment "huta egress daemon"
	}
	chain forward {
		type filter hook forward priority filter; policy accept;
	}
}
include "/etc/nftables.d/*.nft"
```

`/etc/nftables.d/80-huta-egress.nft`: the guard table from the repo's
`systemd/nftables-huta-egress.nft.example`, **only the `table inet huta_guard` part** (the
`inet filter` accept is already above).

If ufw or firewalld is active, ask before disabling it (`sudo ufw disable` /
`sudo systemctl disable --now firewalld`); two firewalls fight.

Apply with an undo that fires in 5 minutes unless you cancel it:

```sh
sudo install -d -m 0755 /etc/nftables.d
sudo nft -c -f /etc/nftables.conf
sudo systemd-run --unit=huta-fw-undo --on-active=5min /usr/sbin/nft delete table inet filter
sudo nft -f /etc/nftables.conf && sudo systemctl enable nftables
```

Ask the human to open a **new** ssh session. Only when it works:
`sudo systemctl stop huta-fw-undo.timer`. If it doesn't, wait: the rules go away by themselves.

## 5. Install huta (CONFIRM)

```sh
sudo install -d -m 0755 /opt/src && sudo chown "$USER" /opt/src
git clone https://github.com/huta-run/huta /opt/src/huta && cd /opt/src/huta
git log -1 --format='%h %s'
```

Tell the human which commit this is. huta runs as root and is never updated by itself: it's
installed from a checkout the owner has seen. Then:

```sh
sudo bash install.sh            # prints "installed huta <rev>"
sudo install -d -m 0755 /etc/huta /etc/huta/projects.d
sudo install -d -m 0700 /etc/huta/secrets /etc/huta/secrets/_platform
```

### Two tokens (the human types them)

**GitHub, read-only.** huta checks for itself that a commit is on `main` and that CI passed.
Ask the human to create a fine-grained token: github.com → Settings → Developer settings →
Personal access tokens → Fine-grained → Generate. Resource owner: the account or org that owns
the projects. Repository access: the project repos (or all). Permissions: **Contents: Read**,
**Actions: Read** (Metadata: Read comes with them). Nothing else.

**Cloudflare.** dash.cloudflare.com → My Profile → API Tokens → Create Token → Custom token.
Five permissions, all **Zone**: Zone · Read, DNS · Edit, SSL and Certificates · Edit, Zone
Settings · Edit, Config Rules · Edit. Zone resources: the `<zones>` from step 2. Client IP
filtering (recommended): `<ipv4>`, and `<ipv6>` if the server has one (it may call the API over
IPv6).

The human runs each line in **their own** ssh session, not through you:

```sh
sudo bash -c 'umask 077; IFS= read -rs -p "GitHub token: " t; echo; printf %s "$t" > /etc/huta/secrets/_platform/GITHUB_TOKEN'
sudo bash -c 'umask 077; IFS= read -rs -p "Cloudflare token: " t; echo; printf %s "$t" > /etc/huta/secrets/_platform/CLOUDFLARE_API_TOKEN'
```

Check without printing them:

```sh
sudo bash -c 'curl -fsS -H "Authorization: Bearer $(cat /etc/huta/secrets/_platform/GITHUB_TOKEN)" https://api.github.com/rate_limit >/dev/null && echo github ok'
sudo bash -c 'curl -fsS -H "Authorization: Bearer $(cat /etc/huta/secrets/_platform/CLOUDFLARE_API_TOKEN)" https://api.cloudflare.com/client/v4/user/tokens/verify | grep -o "\"status\":\"[a-z]*\""'
```

The second must print `"status":"active"`.

### `/etc/huta/huta.toml`

Write it with your file tool (root-owned, 0644), using the values gathered so far:

```toml
schema = 1

[platform]
host = "<host>"
public_ipv4 = "<ipv4>"          # new DNS records that `huta edge --apply` creates point here

[cloudflare]
zones = ["example.org"]         # <zones>: huta refuses any Cloudflare call outside this list

[transport.push]
registry_local = "127.0.0.1:5000"
registry_public = "<tsname>:4882"
ssh_host = "<tsname>"
ssh_port = 22                   # the ssh port from step 1
registry_project = "huta-registry"
```

Every key is in [transports.md](https://huta.run/docs/transports.md) and
[contract.md](https://huta.run/docs/contract.md#host-side-registry-the-operator-writes-this).
Then `sudo huta check` must end with `registry ok`.

## 6. Egress (CONFIRM)

huta containers have no DNS and no route out; the egress daemon is their only way out, and only
to the hostnames a target allows.

```sh
sudo huta egress sync                     # writes the (empty) policy and prints it
sudo systemctl enable --now huta-egress
sudo nft list table inet huta_guard >/dev/null && echo guard ok
```

## 7. Push transport: registry and ssh (CONFIRM, timed undo for ssh)

**Registry.** `/opt/huta-registry/compose.yaml`:

```yaml
# Image registry for huta's push transport. Loopback only; published to the tailnet by
# `tailscale serve`. Never remove `name:` (it prefixes the volume names).
name: huta-registry
services:
  registry:
    image: registry:2
    restart: unless-stopped
    ports: ["127.0.0.1:5000:5000"]
    environment:
      REGISTRY_AUTH: htpasswd
      REGISTRY_AUTH_HTPASSWD_REALM: huta
      REGISTRY_AUTH_HTPASSWD_PATH: /auth/htpasswd
      REGISTRY_STORAGE_DELETE_ENABLED: "true"
      REGISTRY_HTTP_RELATIVEURLS: "true"
    volumes:
      - /var/lib/huta/registry:/var/lib/registry
      - /etc/huta/registry/htpasswd:/auth/htpasswd:ro
    read_only: true
    tmpfs: [/tmp]
    security_opt: ["no-new-privileges:true"]
    cap_drop: [ALL]
    mem_limit: 512m
```

```sh
sudo install -d -m 0755 /etc/huta/registry /var/lib/huta/registry
sudo touch /etc/huta/registry/htpasswd
cd /opt/huta-registry && sudo docker compose up -d
sudo tailscale serve --bg --https=4882 http://127.0.0.1:5000
curl -sS -o /dev/null -w '%{http_code}\n' https://<tsname>:4882/v2/    # 401: up, and asks for a login
```

(Pin `registry:2` by digest once it runs: `docker inspect --format '{{index .RepoDigests 0}}'
registry:2`.) `huta enroll` fills `htpasswd` and restarts the registry.

**The request socket:**

```sh
sudo groupadd -f --system huta-push
sudo install -m 0755 -o root -g root systemd/huta-ssh /usr/local/sbin/huta-ssh
sudo install -m 0644 systemd/huta-push.socket 'systemd/huta-push@.service' /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now huta-push.socket
```

**sshd.** Copy `systemd/sshd-huta-push.conf.example` to `/etc/ssh/sshd_config.d/50-huta-push.conf`.
`/etc/ssh/sshd_config` must have `Include /etc/ssh/sshd_config.d/*.conf` (step 1 showed it). If
step 1 showed an `allowusers` line, add `huta-*@100.64.0.0/10` **to that line** (never a new
`AllowUsers` line listing only `huta-*`: it would lock everyone else out). Without one, leave
the example's line commented. Then:

```sh
sudo sshd -t
sudo sshd -T -C user=huta-test,addr=100.64.0.1,host=x | grep -i forcecommand   # /usr/local/sbin/huta-ssh
sudo systemd-run --unit=huta-ssh-undo --on-active=5min /bin/sh -c 'mv /etc/ssh/sshd_config.d/50-huta-push.conf /root/ && systemctl reload ssh'
sudo systemctl reload ssh
```

New ssh session from the human works → `sudo systemctl stop huta-ssh-undo.timer`.

## 8. Optional: Telegram history

With a bot token in a root-only JSON file, huta posts one message per release (waiting for
approval, live, failed) and edits it as the release moves. The human writes the token
(hidden prompt again):

```sh
sudo bash -c 'umask 077; IFS= read -rs -p "Bot token: " t; echo; printf "{\"bot\": {\"token\": \"%s\"}}\n" "$t" > /etc/huta/secrets/_platform/telegram.json'
```

```toml
[telegram]
history_chat = -1001234567890   # the chat id
# history_thread = 12           # a forum topic, if any
token_json = "/etc/huta/secrets/_platform/telegram.json"
token_keys = ["bot", "token"]
```

The owner then approves with `sudo huta approve <release>` (the message shows the command). Buttons
in the message need more: [approval.md](https://huta.run/docs/approval.md).

## 9. Optional: backups

Targets with a data volume need a `[backup]` section: huta makes a consistent copy in `dir`
and runs `ship` to send it off the server. `ship` is the operator's own command; it gets
`HUTA_BACKUP_DIR`, `HUTA_PROJECT`, `HUTA_TARGET` and exits 0 (sent), 75 (destination
unreachable, try later) or anything else (failed). Write it with the human for the destination
from step 2 (restic, rsync, rclone…), test it by hand, then:

```toml
[backup]
dir = "/var/backups/huta"
ship = ["/usr/local/sbin/huta-ship"]
```

Without it, skip: projects without `data` don't need it.

Data volumes are sparse files under the state dir (`/var/lib/huta`): a volume takes on disk only
what its app wrote. huta creates or grows one (a registry `data.size` raised, or a box's
`huta data grow` the owner approved) only if the disk could hold **every** huta volume on it
full and still keep a **reserve** free for the rest: the next releases' images (1–4 GB a pull),
the build cache, logs, journald, OS updates, backups on the same disk. That doesn't scale with
the disk's size, so it is a fixed amount, 10 GiB by default. Set it for this host if that
doesn't fit (a small VPS: `"4g"`; a busy build host: more; 1g..500g):

```toml
[disk]
reserve = "10g"
```

The monitor tick (every minute, with or without `[monitoring]`) watches the state dir's disk,
and the backup dir's when it is another one, and tells the owner once per condition (again
only after it cleared with 1 GiB to spare; event `host-disk`; it never deletes or stops
anything):

- `🟥 host disk <path>: 7.9 GiB free, under the 10 GiB reserve huta keeps for releases, logs
  and backups. …`: free space now (`docker image prune`, `docker builder prune`, old logs);
  huta grows no volume until then;
- `⚠️ host disk <path>: 28 GiB free; huta's data volumes may still grow into 22 GiB and the
  reserve is 10 GiB. …`: the volumes could fill more than the disk has; free space or move
  something off the disk.

`sudo huta status` prints a `disk` line for such a disk too. Per target, the registry's
`data.grow` (default `true`) lets a box ask the owner to grow the volume with
`huta data grow <project> <target> <size>` (a `💾 DATA GROW` plan, ✅ Grow, grown online), up to
`data.grow_max` (default `"64g"`). The approved size is kept in
`/var/lib/huta/data/<project>/<target>.grow.json`; your registry file is never rewritten, and
the volume's size is the larger of the two (`huta data status` says which).

Targets with their own Postgres (`postgres = { … }` in the registry) need `[backup]` too (the
dumps live there; `HUTA_TARGET` is then `<target>-pg`) and the images they may run, pinned by
digest (get one with `docker pull postgres:17` and `docker image inspect --format
'{{index .RepoDigests 0}}' postgres:17`):

```toml
[postgres.images]
"17" = "postgres@sha256:<64 hex>"
```

Targets that publish to Cloudflare (`external` in the registry) need the publisher image,
built from `systemd/wrangler.Dockerfile.example` and pinned by digest, and its token as a
platform secret (`/etc/huta/secrets/_platform/<NAME>`, root 0600):

```toml
[external]
wrangler = "<repo>@sha256:<64 hex>"
```

Targets with several components need the firewall fragment's `huta_intra` set (in
`systemd/nftables-huta-egress.nft.example`; load it again if yours predates it, then
`sudo huta egress sync`).

Data snapshots for dev boxes (optional; built for data volumes, delivered over pull; push
delivery and Postgres targets are planned): a box asks for a copy of a target's data made by
the repo's own sanitize command, and the owner approves each file (✅ Send). They need
`[backup]` (the copy is made from the last backup), and for a pull box the dev user's group as
the host sees it:

```toml
[transport.pull]
# … inbox, outbox, container, owner_uid as before
owner_gid = 1001000            # the dev user's group; delivered files are root:<gid> 0640
```

Then, per target, in the project's registry file (each key optional, the defaults shown):

```toml
snapshot = { max = "200m", keep = "24h", per_day = 4, scratch = "2g" }
# max_age = "7d"               refuse a backup copy older than this
# canaries = ["CANARY_EMAIL"]  secret files no target uses whose values must never appear
```

`huta-snapshot.timer` (hourly, installed and enabled by `install.sh`) expires plans, deletes
delivered copies after `keep` and cleans up after a crash. Leave `/var/lib/huta/snapshots/` and
the outbox's `snapshots/` out of the server's own backups.

Monitoring hooks (optional; built so far: the remote resources, the variables they give
containers (`[monitor]` in the contract), and a probe of each monitored site every minute
(`huta-monitor.timer`, installed and enabled by `install.sh`), and a watch window after each
release of targets with `watch`; job checks are planned):
if the human already runs healthchecks, Bugsink or Matomo, huta can make a check, a project or
a site per target that asks for it (`monitor = { … }` in the registry). Each table is
optional; leave out the services they don't run.

```toml
[monitoring]
prefix = "huta"
[monitoring.healthchecks]
url = "http://127.0.0.1:8000"          # its API, loopback http or https://<host>
ping = "https://hc.example.org/ping"   # its ping base
[monitoring.bugsink]                   # needs [crashes]
dsn_host = "bugs.example.org"          # the host in its DSNs (Bugsink's BASE_URL)
team = "<team uuid>"
[monitoring.matomo]
url = "http://127.0.0.1:8081"
host = "stats.example.org"
[monitoring.watch]                     # optional
window = "15m"                         # default for targets' watch windows, 5m..2h
```

The human sets the tokens (a healthchecks project's read-write API key, Bugsink's token,
a Matomo superuser token if huta should create sites): `sudo huta secret set _platform
HEALTHCHECKS_API_KEY` (and `BUGSINK_TOKEN`, `MATOMO_TOKEN`); the value is read without echo.
Check a target with `sudo huta monitor ensure <project> <target>`.

## 10. Verify

```sh
sudo huta check
systemctl is-active docker caddy nftables tailscaled huta-egress huta-logs.timer huta-push.socket
sudo docker compose -p huta-registry ps --format '{{.Service}} {{.State}}'
cat /opt/huta/REVISION
```

Everything `active`, the registry `running`, `huta check` ending in `registry ok`.

## 11. First project (if the human has one ready)

A project needs a host entry, `/etc/huta/projects.d/<project>.toml`
([contract.md](https://huta.run/docs/contract.md#host-side-registry-the-operator-writes-this)).
Pick a uid from 20001 up and two free loopback ports (for example 18300/18301), one hostname in
`<zones>`, and the box names that may deploy it in `boxes`. Then:

```sh
sudo huta check
sudo huta edge <project> prod            # dry run: what it would create
sudo huta edge <project> prod --apply    # plans: Origin CA certificate, vhost (503 "not released yet"), SSL rule, DNS record
sudo huta approve <id>                   # CONFIRM: applies that plan (or `huta edge … --now` at once)
```

The site now answers 503 `not released yet` until its first approved release.

## 12. Report to the human

Say what is installed and running, the huta revision, the zones, and what's left:

- **Each dev box:** run an agent there with "install the huta client, https://huta.run/install.md"
  (server: `<tsname>` or an ssh name for it). Every box must be on the tailnet.
- **Each project:** an entry in `projects.d` naming its boxes, then `huta edge`; the project's
  agent follows [start.md](https://huta.run/docs/start.md).
- **Approving:** `sudo huta approve <release>` on this server (or Telegram buttons, later).
- **Updating huta:** `git pull` in the checkout, review the diff, `sudo bash install.sh`. It
  refuses while a release or recovery is in progress (finish or `huta reconcile` first). Boxes'
  clients follow by themselves. A huta older than the one that last wrote `huta.db` refuses to
  start; to go back, restore the database copy from before the upgrade.
- Anything from step 1 they should fix (password ssh login, low memory, no loop devices).

## Troubleshooting

| You see | Meaning | Do |
|---|---|---|
| `huta check`: `… must be …` | a key in `huta.toml` has the wrong form | fix that key; the message names it |
| `caddy validate` fails on a huta vhost | a cert file missing or unreadable by the `caddy` group | `sudo huta edge <p> <t> --now` again |
| Cloudflare `Authentication error` | a permission row or a zone is missing from the token, or the IP filter lacks the address it calls from | edit the token (the value stays the same) |
| registry `curl` gives `000` or a TLS error | `tailscale serve` not running, or HTTPS certificates off in the tailnet | `tailscale serve status`; turn HTTPS on in the admin console |
| `huta enroll` fails restarting the registry | no single `registry` container in project `huta-registry` | `cd /opt/huta-registry && sudo docker compose up -d` |
| a box gets `Permission denied (publickey)` | it was enrolled with a non-tailnet address, or sshd's `AllowUsers` lacks `huta-*@100.64.0.0/10` | see [install.md](https://huta.run/install.md#troubleshooting) |
| containers can reach the internet directly | the guard table isn't loaded | `sudo nft list table inet huta_guard`; reload nftables |


---

<!-- https://huta.run/install.md -->

# Install the huta client

> For an agent asked something like **"install the huta client, https://huta.run/"**.
> Follow these steps in order. Steps marked **ASK** need the human. Never run a command on the
> deploy server without first showing the human the exact command and getting a clear yes.

What you're setting up: this machine becomes a **box** that can ask a huta host (the "deploy
server") for releases over the **push** transport: it builds images, pushes them to the
server's registry, and sends requests over ssh to a forced command. Prod still waits for the
owner's approval.

## 1. ASK: two facts, in one message

Ask the human:

1. **Which deploy server?** An ssh name you can already reach (for example a `Host` entry in
   `~/.ssh/config`), or "no access" if you can't ssh there.
2. **What should this box be called?** Suggest this machine's short hostname in lower case
   (letters, digits, dashes, starting with a letter, at most 27 characters), for example
   `laptop`.

Use the answers as `<server>` and `<box>` below.

## 2. Check this machine

```sh
python3 -c 'import sys; assert sys.version_info >= (3, 11)'   # Python 3.11+
docker version --format '{{.Server.Version}}'                  # Docker running
tailscale ip -4 | head -n 1                                    # this box's tailnet address
```

`tailscale ip -4` gives `<ip>`: the server pins this box's key to that address, so it must be
the address the server sees this box connect from (its tailnet address).

**`<ip>` must be this box's tailnet address: one address, the first line `tailscale ip -4`
prints.** Never use
a public-IP lookup service (ipify, ifconfig.me, a "what is my ip" page, the operator's own IP
service, and so on). The box reaches the server over the tailnet, the key is pinned to the
address the server sees, and with a public IP every login fails with
`Permission denied (publickey)`. If any check
fails, stop and tell the human what is missing. Make sure `~/.local/bin` is on `PATH` (the
client is installed there).

## 3. Get the client

**With server access:** the server hands out its own client, matching its version. This is
the first command on the server: **show it to the human and get a yes** (it changes nothing
there, but its output is code you'll run here):

```sh
mkdir -p ~/.huta-client-src && cd ~/.huta-client-src
ssh <server> sudo huta client-bundle | tar -xz
cd huta-client
```

If ssh says the server's host key is unknown and asks whether to trust it, **stop**: show the
human the fingerprint and continue only once they confirm it is the server's (for example
against `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` run on the server). Everything after
this, including the host key huta pins, comes over this connection. Never pass
`StrictHostKeyChecking=no`. If `sudo` asks for a password or is refused, go to **without server
access**.

**Without server access:** clone the public repository
(`git clone https://github.com/huta-run/huta`) and `cd` into it. Its client must match the
server's huta version closely enough; if the server runs an older huta, ask the human for the
bundle from someone who can run `sudo huta client-bundle` there instead.

## 4. Make this box's key

```sh
./install-client.sh --box <box> --keygen-only
```

It prints one line, `ssh-ed25519 AAAA… huta-push@<box>`: the **public** key, safe to share. The
private key stays in `~/.ssh/id_huta_push`. Never print or send the private key.

## 5. Enroll the box on the server (CONFIRM first)

The server command is:

```sh
mkdir -p ~/.config
ssh <server> "sudo huta enroll <box> --from <ip> --pubkey '<the public key line>'" > ~/.config/huta-enroll.json
```

Keep the `>` outside the quotes (the JSON must land here, not on the server). The box name and
the key line must contain no quotes or `;`: they come from steps 1 and 4, so they don't, unless
something is wrong.

Before running it, **show it to the human and ask for a yes**, and say what it does on the
server:

- creates the user `huta-<box>`, which can only run huta's request command (no shell, no sudo:
  the key itself is restricted to that command);
- lets that user log in only with this key, only from `<ip>`;
- creates this box's registry login (its password reaches only this box, through step 7);
- restarts the server's registry for a few seconds.

It's safe to run again: it replaces the key, and a new key also gets a new registry login
(run `huta login` again after).

**Without server access:** give the human that same command without the `ssh <server>` part,
so they can run it on the server as root (or hand it to the server's agent), and ask them to
paste the one-line JSON it prints back to you. Save that as `~/.config/huta-enroll.json`.

The JSON looks like
`{"box": "…", "ssh": "huta-<box>@…", "port": …, "registry": "…", "host_key": "ssh-ed25519 …"}`.
If the server answers `no [transport.push] in huta.toml` or `ssh_host is not set`, push isn't
set up on that server yet: stop and tell the human.

## 6. Install with the server's settings

```sh
./install-client.sh --box <box> --settings ~/.config/huta-enroll.json
```

This writes `~/.config/huta/client.toml` and pins the server's ssh host key in
`~/.config/huta/known_hosts`, so huta's own connections can't be redirected. (The pin came over
your ssh to the server, which is why step 3 checks that connection's host key.)

## 7. Log in and test

```sh
huta login                       # the box's registry login, fetched over ssh, given to docker on stdin
huta status <project> <target>   # any project the server hosts; proves ssh + identity work
```

`huta login` prints `logged in to <registry> as <box>`. If you don't know a project, ask the
human for one, or skip the status check.

You install once: from then on the client keeps itself at the server's version (it updates
itself after a command when the server has moved on, and says so). To get only a notice instead,
add `auto_update = false` at the top of `~/.config/huta/client.toml`.

## 8. Report to the human

Say the box is enrolled, which server it talks to, that the client updates itself, and that the
operator still has to add the box to `boxes` in each project's registry entry it should deploy
(until then `huta status` answers `no project … for box <box>`). Then how to use it: from a project checkout,
`huta pack --app <path to deploy/app.toml>`, then `huta submit <target> --app <the same path>`
(both default to `deploy/app.toml`). Prod waits for the
owner's approval (one tap in Telegram, or `sudo huta approve` on the server). Point them to
[start.md](https://huta.run/docs/start.md) for preparing a project.

## Troubleshooting

| You see | Meaning | Do |
|---|---|---|
| `huta: no answer over ssh: … Permission denied (publickey)` from `huta login` | the key isn't enrolled, or `<ip>` was wrong | re-run step 5 with the address from `tailscale ip -4` |
| `Permission denied (publickey)` although the box was enrolled | the box was enrolled with its **public** IP (from a lookup service) instead of its tailnet address, so `from=` never matches | re-run step 5 with `--from "$(tailscale ip -4)"`; it replaces the key line |
| `Host key verification failed` | the pinned host key doesn't match | stop; tell the human (never disable host-key checking) |
| `docker push failed (did you run huta login?)` | no registry login on this machine | `huta login` |
| `docker login failed: … x509` or `… certificate` | Docker doesn't trust the registry's TLS certificate | stop and tell the human: Docker must trust that certificate (install its CA); don't switch to `insecure-registries` |
| `socket peer uid … is not a huta push user` / `box … is not allowed to push` | the box user is missing on the server | re-run step 5 |
| `settings are for box 'x', not 'y'` | wrong JSON for this box | use the JSON from enrolling this box |

To remove a box later, on the server: `sudo huta revoke <box>`.


---

<!-- https://huta.run/docs/start.md -->

# Start here: deploying a project with huta

You are an agent working on a project that deploys with huta. huta runs on the production
host. You work on a dev box. You build an image and **ask** for a release; the host checks
everything itself, writes a plan, and a human approves it. You never act on the host.

Status: huta is **v1**. Only what these pages call available works today. Anything marked
*planned* does not exist yet; do not try to use it.

In these pages `<project>` is your project's name and `<target>` is the deploy target the
operator gave you (often `prod`, but use the name you were given).

Index of all pages: [https://huta.run/llms.md](https://huta.run/llms.md). Everything in one
file: [https://huta.run/llms-full.md](https://huta.run/llms-full.md). (`/llms.txt` and
`/llms-full.txt` are the same content under the llms.txt-convention names.)

## 0. Check the prerequisites first

Do not start on the repo until all of these hold. If one fails, stop and tell the human which
one.

- **A non-root `huta` on your `PATH`.** Run `huta --help` as your normal user: it must list
  `pack submit status log login`. (As root, `huta` is the host CLI, not the client.)
- **Docker** that your user can run: `docker info` works without sudo.
- **A working `~/.config/huta/client.toml`** for one of the two transports:
  - **pull** (dev box on the same host): the operator set up the dev box (an Incus
    container on the host) and the shared inbox and outbox. `client.toml` has
    `transport = "pull"` and `[pull] inbox`, `outbox` with the paths the operator gave you
    (for example `/huta/inbox`, `/huta/outbox`). The inbox must exist and be writable by you.
  - **push** (any dev box):
    - Python 3.11+ (`python3 --version`) and `~/.local/bin` on your `PATH`;
    - the box is enrolled and the client installed: `install-client.sh --keygen-only`, then
      `sudo huta enroll <box> --from <ip> --pubkey '<key>'` on the host, then
      `install-client.sh --settings <the JSON it printed>`. If this is not done yet, follow
      [install.md](https://huta.run/install.md);
    - the host's registry has a certificate your Docker trusts, or your Docker daemon lists it
      under `insecure-registries`; otherwise `docker push` fails;
    - `huta login` printed `logged in to <registry> as <box>`.
- **The project is registered on the host** with a target for you (`huta status <project>
  <target>` answers instead of `no project ... for box <box>`). If not, you will write the
  registry request in step 5 and wait. The registry entry names the boxes that may use it
  (`boxes`): a project registered for another box answers the same way.
- **The operator has set up the host's firewall** so containers get no outbound network. huta
  relies on it; the manifest alone does not isolate anything.

Details: [transports.md](transports.md), [commands.md](commands.md).

## What huta can deploy

An HTTP service or a static site (the `web` recipe): one container, or several components per
target (a web front, an API, workers) that release together. The host can give it, when the
operator grants them in the host registry:

- **secrets and settings** as environment variables;
- **outbound HTTPS** to an allowlist of hostnames, and named host services (upstreams);
- **a data volume** of a fixed size, mounted at one path, backed up on a schedule (an SQLite
  file on it is fine);
- **scheduled jobs** that run in the same image;
- **smoke checks** before traffic moves, and an automatic switch back when the public checks
  fail;
- **its own Postgres**, run by huta, with an `app` role for the code and a `migrate` role for
  schema changes;
- **schema migrations** (`[migrate]`), exclusive by default, online when everyone allows it,
  with a pinned restore point and restore plans to go back;
- **publishing to Cloudflare** Pages or Workers as a step of the release.

What each means for your code: [Runtime](runtime.md) and [Contract](contract.md). Moving a site
that already runs on the server: [Moving a live site](moving.md). Not available: preflight
checks, plain-HTTP egress, a data volume and a database on one target together, unattended
releases. If the project needs one of those, tell the human.

## Checklist, in order

1. **Get the facts:** the project name (`^[a-z][a-z0-9-]{0,30}$`), the target name, the public
   hostname, whether the target requires CI (`require_ci`, on by default), and the manifest
   path the host registry names in `app_toml` (usually `deploy/app.toml`).
2. **Add an image** that meets the enforced rules: non-root `USER`, `linux/amd64` (`huta pack`
   always builds it, emulated on arm64 machines such as Apple Silicon Macs), and `GET /healthz`
   returning `{"ok":true,"sha":"<full 40-hex sha>"}`. The server must listen on **`0.0.0.0`**
   at the port in `app.toml`: a server bound to `127.0.0.1` inside the container never answers
   the host's check, and the release ends `nothing-activated` with
   `never reported <sha12>`. `huta pack` sets the labels. Copy a pattern from
   [dockerfile.md](dockerfile.md).
3. **Add the manifest** at the path the host registry names (`app_toml`; usually
   `deploy/app.toml`). Minimal valid file (top-level keys before the first `[table]`):

   ```toml
   schema = 1
   project = "myapp"
   order = ["web"]

   [images.web]
   dockerfile = "Dockerfile"   # relative to the repo root
   context = "."               # relative to the repo root

   [components.web]
   image = "web"
   kind = "http"
   port = 8080
   health = "/healthz"

   [state]
   kind = "none"
   ```
   Every key and what huta refuses: [contract.md](contract.md). The client's `--app` only
   chooses which file **it** reads to build; the host always reads the registry's `app_toml`
   from git at the sha. Use the same file for both.
4. **Add CI if the target requires it:** a GitHub Actions workflow whose top-level `name:` is
   exactly `ci`, triggered by `push` to `main`. The host looks at runs of that workflow for the
   exact sha (event `push`, branch `main`); the **newest** such run must be `completed` with
   conclusion `success`. Minimal `.github/workflows/ci.yml`:

   ```yaml
   name: ci
   on:
     push:
       branches: [main]
   jobs:
     build:
       runs-on: ubuntu-latest
       steps:
         - uses: actions/checkout@v4
         - run: docker build --build-arg RELEASE_SHA=${{ github.sha }} .
   ```
5. **If the project or target is new on the host,** write the registry request for the
   operator (exact file in [contract.md](contract.md#host-side-registry-the-operator-writes-this)).
   A target with a data volume says what it needs from the server: the size at first
   (`data.size`; small sites usually get 1–2 GiB) and how fast the data grows (uploads, a
   database, media). Later growth goes through `huta data grow`, one tap by the owner
   ([data.md](data.md#11-the-volume-is-too-small-ask-to-grow-it)).
   You cannot install it. Wait until the operator confirms it is installed and the edge is set
   up (`huta edge`).
6. **Commit everything that should ship.** `huta pack` refuses uncommitted changes to tracked
   files and builds only what is committed (from `git archive HEAD`; untracked and git-ignored
   files never reach the image, so anything the image needs must be committed or built in the
   Dockerfile).
7. **Test that commit locally, as the host will run it.** Take the sha in the repo, build from a
   clean export of the commit, like `huta pack` does:

   ```sh
   sha=$(git rev-parse HEAD)
   rm -rf /tmp/myapp-export && mkdir /tmp/myapp-export
   git archive HEAD | tar -x -C /tmp/myapp-export
   cd /tmp/myapp-export
   docker build --platform linux/amd64 --build-arg RELEASE_SHA="$sha" -t myapp-test .
   docker run --rm -d --name myapp-test -p 8080:8080 --read-only --tmpfs /tmp:size=16m \
     --cap-drop ALL --security-opt no-new-privileges --user 20001:20001 myapp-test
   curl -s localhost:8080/healthz      # must print {"ok":true,"sha":"<$sha>"}
   docker rm -f myapp-test
   cd -
   ```
   If it fails, fix, commit again, and repeat this step.
8. **Push to `main`.** The host reads the manifest from GitHub at that commit, not from your
   disk, and checks the sha is on `main`.
9. **Build:** `huta pack` (or `huta pack --app <path>`) in that checkout. It tags
   `huta-build/<project>:<sha12>`.
10. **Submit:** `huta submit <target>` (with the same `--app <path>` if you used one). It prints
    progress lines (`… …`) while the host imports the image, then the plan with a release id,
    or `refused: <reason>`. Fix refusals using [faq.md](faq.md). `huta submit <target>
    --follow` also waits for the approval and reports each step and the outcome.
11. **Tell the human** the release id and that it waits for approval (below). The owner
    approves within 30 minutes of planning: with the **✅ Deploy** button on the release's
    message in the configured Telegram topic (when the operator has turned buttons on), or with
    `sudo huta approve <release>` on the host. After 30
    minutes the release still shows `planned` until an approve attempt or a late button press
    marks it `superseded`;
    then submit again.
12. **Follow up:** `huta status <project> <target>` and `huta log <release>`. An approved
    release ends in one of three outcomes:
    - `live`: serving;
    - `nothing-activated`: traffic was never switched to it. If an earlier release was live,
      it still serves. **On a first deploy nothing was live, so the site still answers 503
      `not released yet`**;
    - `needs-human`: stop and hand over to the human.

## What you cannot do

- No shell, Docker or file access on the production host. You do not need them.
- No secrets in the repo, the image, commit messages or logs.
- No deploy without approval: every release waits for a human.
- No host-side files: you never write compose files, vhosts, systemd units or the host
  registry. The host generates them.
- No prod data from dev, and no logs beyond what the host gives you redacted: `huta status`,
  `huta log`, `huta jobs`, `huta logs`, `huta egress-log`, `huta traffic`, `huta crashes`,
  `huta diag` and `huta data du|ls` (what fills a data volume: sizes, and names where the
  operator allows them; [data.md](data.md)) exist. `huta data rm|prune` frees room at once in
  the directories the live release's `app.toml` declares `cleanable`, and elsewhere only as a
  plan the owner approves ([data.md](data.md#9-deletes-outside-cleanable-the-owners-tap-and-an-undo)).
  `huta maint` runs only the `[[maint]]` commands the live release declares, on the live
  volume, with the site stopped, a copy pinned first, and no network or secrets
  ([data.md](data.md#10-maint-the-repos-own-code-on-the-live-volume)). `huta snapshot request` gets a copy of a target's data only as the repo's
  `[[snapshot]]` command sanitized it, and only after the owner approves that file (pull
  transport; push is *planned*; see [rules.md](rules.md#data-snapshots)).
  Raw data export is the owner's step on the host (`sudo huta data export`).

## What to tell the human

After a successful submit, in this shape:

```
Release <release> for <project> → <target> is planned (commit <sha12>).
It waits for your approval for 30 minutes: tap Deploy on huta's message for this release
in the Telegram topic, or on the host run
  sudo huta show <release>
  sudo huta approve <release>
```

If the human says the button replied `huta is unavailable; use sudo huta approve on the host`
or `this button is no longer valid`, point them to the command line (or submit again if the
plan expired).

Also tell the human, without being asked, when:

- a prerequisite in step 0 is missing;
- the project needs something huta does not have (preflight checks, unattended releases):
  name the feature and say it is planned in huta, not available;
- the host registry needs a new or changed entry (env, secrets, egress, upstreams, data): give
  them the exact file (jobs and smoke checks live in `app.toml`; the owner sees them in the
  plan);
- a secret's name isn't in the registry yet: give the name (once it is, you can send the value
  yourself with `huta secret set <project> <NAME>`; if you don't have the value, say
  `sudo huta secret set <project> <NAME>`). A variable only the target's web container needs
  you can set yourself instead, with `huta env set` (the owner approves it in the plan);
- an outcome is `nothing-activated` on a first deploy (the site is still not released) or
  `needs-human`: give the release id and the `huta log <release>` output.

## Read next

- [contract.md](contract.md): `deploy/app.toml`, image rules, host registry fields
- [dockerfile.md](dockerfile.md): copy-paste Dockerfiles
- [commands.md](commands.md): every command, its output, release states
- [rules.md](rules.md): the rules for agents
- [faq.md](faq.md): refusals and what they mean


---

<!-- https://huta.run/docs/contract.md -->

# The contract: `deploy/app.toml`, the image, the host registry

Three pieces decide how a release runs:

| Piece | Who writes it | Where |
|---|---|---|
| `deploy/app.toml` | you (the repo) | the repo, read by the host **from GitHub at the release sha** |
| the image | you (built on dev) | `huta-build/<project>:<sha12>` in dev's Docker |
| the host registry | the operator | `/etc/huta/projects.d/<project>.toml` on the host, root-owned |

The repo asks, the host decides: users, ports, hostnames, limits, secrets, data size, egress and
policy come only from the host registry. Nothing in the repo can widen them. What the repo
declares (a data mount path, smoke checks, jobs) runs inside those limits.

What each runtime feature means for your app (proxy variables, per-slot files, how jobs run,
what is backed up) is in [Runtime](runtime.md). Moving a site that already runs somewhere:
[Moving a live site](moving.md).

## `deploy/app.toml`

Data only. Strict:

- **top level:** only the keys in the table below; anything else is refused;
- **`[components.<name>]`**, **`[images.<name>]`**, **`[state]`**, **`[build]`**,
  **`[[smoke]]`**, **`[[jobs]]`**, **`[[diag]]`**, **`[[snapshot]]`:** only their listed keys;
  anything else is refused;
- `preflight` is a known key but must be absent or empty (*planned*).

### TOML pitfall: top-level keys first

In TOML, every `key = value` after a `[table]` header belongs to that table. So this is wrong:

```toml
schema = 1
project = "myapp"

[components.web]
image = "web"
order = ["web"]     # WRONG: this is components.web.order
```

huta refuses it with:
`app.toml: components.web has unknown keys ['order'] (top-level keys must come before the first [table])`.
A misplaced `schema` or `project` is reported differently, because those are checked first:
`app.toml: schema must be 1` or `app.toml: project must be 'myapp'`. Put `schema`, `project`
and `order` at the top, before any `[...]` line.

### A stateless file

```toml
schema = 1
project = "myapp"
order = ["web"]

[images.web]
dockerfile = "Dockerfile"
context = "."

[components.web]
image = "web"
kind = "http"
port = 8080
health = "/healthz"

[state]
kind = "none"
```

### A file with data, checks and a job

```toml
schema = 1
project = "myapp"
order = ["web"]

[images.web]
dockerfile = "Dockerfile"

[components.web]
image = "web"
port = 8080
health = "/healthz"
data = "/data"              # the target's data volume is mounted here, read-write
concurrent_safe = false     # true only if two releases may write the same data at once

[state]
kind = "data"

[[smoke]]                   # run on the new slot before the switch, and publicly after it
path = "/"
status = 200
contains = "<title>myapp</title>"
headers = { "content-security-policy" = "frame-ancestors" }

[[smoke]]
path = "/"
request_headers = { accept = "text/markdown" }
headers = { "content-type" = "text/markdown" }
headers_absent = ["x-robots-tag"]   # the markdown twin must not be noindex

[[jobs]]
name = "rotate"
cmd = ["node", "jobs/rotate.mjs"]
schedule = "*-*-* 03:10:00"   # systemd OnCalendar
timeout = "10m"
```

### Top-level keys

| Key | Type | Notes |
|---|---|---|
| `schema` | int | required, must be `1` |
| `project` | string | required; must equal the project name in the host registry |
| `order` | array of strings | required; every component exactly once, no duplicates |
| `images` | table of tables | required; 1..8 `[images.<name>]` |
| `components` | table of tables | required; 1..8 components, exactly one of them the public HTTP one (below) |
| `state` | table | optional; `kind` (`"none"` default, or `"data"`), and with data `schema`, `runs_on` and `cleanable` (below) |
| `migrate` | table | optional; a migration this release runs before its code starts (below) |
| `external` | table of tables | optional; files to publish to Cloudflare Pages or Workers after the switch (below) |
| `build` | table | optional; only `test` (accepted; `huta pack` does not run it yet) |
| `smoke` | array of tables | optional; at most 20 checks (below) |
| `jobs` | array of tables | optional; at most 20 jobs (below) |
| `diag` | array of tables | optional; at most 20 diagnostics (below) |
| `snapshot` | array of tables | optional; 1..5 sanitize commands for data snapshots (below) |
| `maint` | array of tables | optional; at most 10 maintenance commands a box may run on the live data volume (below) |
| `monitor` | table | optional; `env`, the monitoring variables your app wants (below) |
| `preflight` | array of tables | must be absent or empty (*planned*) |

Any other top-level key: `app.toml: unknown top-level keys ['<key>']`.

### `[images.<name>]`

Name: `^[a-z][a-z0-9-]{0,30}$`. Only these keys:

| Key | Type | Default | Notes |
|---|---|---|---|
| `dockerfile` | string | required | path relative to the repo root |
| `context` | string | `"."` | build context, relative to the repo root |

### `[components.<name>]`

Name: `^[a-z][a-z0-9-]{0,30}$`. Only these keys:

| Key | Type | Default | Notes |
|---|---|---|---|
| `image` | string | | required: must name one of the `[images.<name>]` tables |
| `kind` | string | `"http"` | `"http"`, or `"worker"` (serves nothing: no `port`, `health` or `public`) |
| `public` | bool | `false` | the component the site routes to; needed only when there is more than one HTTP component |
| `cmd` | array of strings | | the command (argv, no shell) instead of the image's own; the image's entrypoint still applies |
| `port` | int | `8080` | 1..65535; the port your server listens on **inside** the container, on `0.0.0.0` |
| `health` | string | `"/healthz"` | must match `^/[A-Za-z0-9/_.-]*$` |
| `data` | string | | with `state.kind = "data"`: the absolute mount path, `^/[a-z0-9][a-z0-9/_.-]*$`, not a system directory (`/etc`, `/tmp`, `/usr`, …). Only components that name it get the volume; with `kind = "data"` at least one must, without it none may |
| `concurrent_safe` | bool | `false` | `true`: two releases may run on the same data at once. It only takes effect when the host allows it too (`data.concurrent` in the registry) |
| `upstream_api` | string | | must be absent or empty (*planned*) |

### Several components

A target can run up to 8 components from up to 8 images: a web front, an API, a worker.

```toml
order = ["web", "api", "worker"]          # start order

[images.web]
dockerfile = "web/Dockerfile"
[images.api]
dockerfile = "api/Dockerfile"

[components.web]
image = "web"
public = true                             # the site routes here
[components.api]
image = "api"
port = 8081
data = "/data"
[components.worker]
image = "api"
kind = "worker"
cmd = ["python", "-m", "app.worker"]
data = "/data"
```

- **A slot is the whole set.** Slot a is web + api + worker of one release, on its own network:
  the components reach each other by name (`http://api:8081`). The other slot's release can't
  reach them. The switch moves everything at once, so versions never mix.
- Only the public component is published (on the slot's loopback port, as with one component).
  Every other HTTP component must answer its `health` path with `ok` and the sha too; the host
  checks it on its slot address before the switch.
- **Workers are single.** A new release's workers start only after the switch and the public
  checks, once the old release's workers have stopped. They must still be running after the
  host's `worker_liveness` (default 10 s); otherwise the release goes back (when the old slot is
  still there) or ends `needs-human`.
- One writer is per volume: every component that mounts the data counts. Two releases overlap
  only if all of them are `concurrent_safe` and the host allows it.
- The host's secrets reach the public component; other components get only what the registry
  names for them (`[targets.<t>.components.<c>]`). Jobs and diagnostics take
  `component = "<name>"` (default: the public one) for their image and mount.
- `huta pack` builds every image (each labelled `run.huta.image=<name>`); the public
  component's image keeps the name `huta-build/<project>:<sha12>`, the others are
  `huta-build/<project>/<image>:<sha12>`. `huta submit` sends them all.

### `[state]`

`kind`: `"none"` (default), `"data"` or `"postgres"` (below). With `"data"` the host gives the target its own
filesystem (a fixed size, set by the operator), mounted at `components.<c>.data`, backed up on a
schedule. A plan whose app.toml asks for data while the host registry gives the target none is
refused: `app.toml mounts data at /data, but the host registry gives myapp/prod no data`.
With `"postgres"` the release uses the target's own database server (the host must grant
`postgres` in the registry):

- huta runs one Postgres per target, from an image the operator pins by digest, on its own
  volume and its own internal networks (no route out). Your containers reach it as
  `postgres:5432`, slot a and slot b each on their own network to it.
- Your components get `DATABASE_URL` (`postgresql://app:…@postgres:5432/app`). The `app` role
  may read and write rows but not change the schema: create and change tables in `[migrate]`,
  which gets the `migrate` role (it owns the schema) and reaches only the database.
- Releases without a migration overlap as usual (both slots on the database); a migration runs
  exclusive, with a dump pinned as its restore point, as for data.
- Backups are `pg_dump` files on the target's schedule, shipped like data copies.
- A data volume and a database on one target together are not supported yet.

With data, two optional keys version it:

```toml
[state]
kind = "data"
schema = 4            # the schema this release leaves the data at (1..1000000)
runs_on = [3, 4]      # schemas this code runs on; must include schema (default: [schema])
```

The host records the schema the data is at. At plan time: the same schema runs as usual; a
higher one needs `[migrate]`; a lower one is refused (going back is a restore, never a migration
down); a target whose data has a schema refuses a release that declares none. The first release
that declares a schema without `[migrate]` just starts the record.

With data, `cleanable` names the directories that hold only disposable things (caches, temp
files, old logs). A dev box may empty them on the live volume at any time, without a tap, with
`huta data rm` and `huta data prune` ([A full data volume](data.md#5-cleanable-directories)):

```toml
[state]
kind = "data"
cleanable = ["cache/", "tmp/", "logs/"]
```

- Up to 20 directories, each relative to the data path and ending in `/`. Each part is 1 to 64
  of `A-Z a-z 0-9 . _ -`; no `.`, `..`, empty part or leading `/`. `lost+found/` is refused.
- Each one at most once, and none inside another: `["cache/", "cache/thumbs/"]` is refused
  (keep `cache/`). Matching is by whole parts, so `cache/` never covers `cache-old/`.
- A directory that doesn't exist on the volume is no error.
- Only with `kind = "data"`. An empty list is the same as none.
- The plan lists a change against the live release as `🧹 cleanable: +cache/ −old/` (with "a box
  may empty these directories of the live volume at any time, without a tap" when one is
  added). Such a release is never code-only, so it always waits for the owner's tap.
- What a box may remove follows the **live** release: a directory you add becomes cleanable
  when that release is live, and one you drop stops being cleanable then.
- Your app must cope with these directories, or anything in them, vanishing at any moment
  ([Runtime](runtime.md#cleanable-directories)). Never put the only copy of anything there.

### `[migrate]`

```toml
[migrate]
image = "web"                                 # one of [images]
cmd = ["python", "manage.py", "migrate"]      # argv, no shell; the image's entrypoint applies
timeout = "10m"                               # default 10m, at most 6h
```

When a release raises the schema, huta runs it **exclusive**: every writer stops (the site
answers 502 until the switch), the data is copied and the copy is pinned as a restore point for
this release, then `cmd` runs once in its own container from that image: the target's limits and
data volume, **no network**, and only the secrets the operator lists in `migrate_secrets`. Its
environment also has `HUTA_SCHEMA_FROM` and `HUTA_SCHEMA_TO`. Exit 0 within `timeout` records the
new schema; then the new code starts and is checked as usual.

- The migration fails, or the new code fails its checks before the switch: the copy goes back,
  the schema is unchanged, the old release runs again: `nothing-activated`. Nothing is lost,
  because nothing but the migration wrote since the copy.
- huta dies mid-way: `huta reconcile` does the same (whether the migration committed doesn't
  matter: the copy goes back).
- The public checks fail after the switch: the new code keeps serving (`needs-human`), as for
  any one-writer release; going back means a restore.
- **Online** (`online = true`): the migration runs while the live release keeps serving, for
  changes its code tolerates (adding a column or a table). It needs all of: `online = true`
  here, `migrate_online = true` from the host, the live release's `runs_on` including the new
  schema, and releases allowed to overlap. Otherwise it runs exclusive. A reference copy is
  pinned (for a restore plan), but **nothing is restored automatically**, because the live
  release kept writing: a failed migration ends `needs-human` while the old release serves; a
  new release that fails its checks afterwards ends `nothing-activated` and the schema stays
  migrated (the old code runs on it).
- `check = ["python", "manage.py", "schema"]` (optional, argv): prints the data's schema
  number. huta runs it when an online migration's result is unknown (it failed, or huta died
  during it). Without it such a crash ends `needs-human`.

Going back across a schema: `huta rollback` refuses code whose `runs_on` doesn't include the
data's current schema. `huta restore <project> <target> --to <release>` plans putting back the
restore point pinned before the migration (huta keeps the newest `keep_releases`, at least 2),
loses every write since, and needs `--confirm-data-loss` or the Telegram button; huta checks the
point's fingerprint at approval. The target then stays stopped until the release of that code,
which is planned for you, is approved.

### `[external.<name>]`

Files your build put in one of the release's images, published to Cloudflare after the switch
and the public checks, as a step of the same release (one plan, one approval):

```toml
[external.site]
kind = "cloudflare-pages"          # static files
image = "web"
dir = "/out/site"                  # where they are inside the image

[external.edge]
kind = "cloudflare-worker"         # one prebuilt bundle (huta does not bundle)
image = "web"
dir = "/out/worker"
main = "index.js"                  # the bundle, inside dir
```

- The host copies `dir` out of the image **without running it** and refuses anything but
  regular files and directories (no links or devices), more than 20000 files, files over
  25 MiB or 512 MiB in all. The plan shows the file count and a content hash; publishing
  checks the hash again.
- Pages files are static: `_worker.js`, `functions/`, `wrangler.*` and `package.json` are code
  and refused (publish code as a worker).
- The operator decides where it goes (`[targets.<t>.external.<name>]`: the Pages project or
  Worker name, the account, the token, a Worker's routes and compatibility date). Your repo's
  `wrangler.toml` is never used.
- A failed publish leaves the site live and ends the release `needs-human`, naming the step.
  After a crash huta asks Cloudflare whether this commit's files are already there before
  sending them again. `huta external <p> <t> rollback <name>` plans going back to the previous
  deployment.

### `[[smoke]]`

HTTP checks, data only. Each check is a GET; redirects are not followed (a 3xx can be the
expected status); bodies are read up to 1 MiB; 10 s each.

| Key | Type | Default | Notes |
|---|---|---|---|
| `path` | string | required | starts with `/`; plain URL characters (query strings allowed) |
| `status` | int | `200` | the exact status expected |
| `contains` | string | | a substring the body must contain (at most 500 characters) |
| `headers` | table | | response header name → a substring its value must contain |
| `headers_absent` | array of strings | | response header names that must **not** be present (for example `["x-robots-tag"]` on a page that must stay indexable) |
| `request_headers` | table | | sent with the request; not `Host`, `Content-Length`, `Transfer-Encoding`, `Connection` or `X-Forwarded-*` |

When they run: on the new slot over loopback **before** the switch (with `Host:` the target's
first host and `X-Forwarded-Proto: https`; any failure ends the release `nothing-activated`
and nothing changed), and through Cloudflare at `https://<host>` **after** the switch (see
[Runtime](runtime.md#smoke-checks-and-automatic-revert) for what a failure does then).

### `[[jobs]]`

| Key | Type | Default | Notes |
|---|---|---|---|
| `name` | string | required | `^[a-z][a-z0-9-]{0,30}$`, unique |
| `cmd` | array of strings | required | the command (argv) run in your image; no shell unless you call one |
| `schedule` | string | required | a systemd OnCalendar expression (`hourly`, `*-*-* 03:10:00`, `Mon *-*-* 04:00`); checked with `systemd-analyze calendar` |
| `timeout` | string | `"10m"` | `90s`, `10m`, `2h`; at most `6h`; the job is killed after it |
| `after_release` | bool | `false` | also run once each time a release of this target goes live (a rollback included), after it has finished; the plan says so |

A job runs in the **live** release's image, with the same user, limits, environment, secrets,
data mount and egress as the web container. Details: [Runtime](runtime.md#jobs).

### `[[diag]]`

| Key | Type | Default | Notes |
|---|---|---|---|
| `name` | string | required | `^[a-z][a-z0-9-]{0,30}$`, unique |
| `cmd` | array of strings | required | the command (argv) run in your image |
| `timeout` | string | `"1m"` | `90s`, `5m`; at most `5m` |

A diagnostic a dev box runs by name with `huta diag <project> <target> <name>`: in the live
release's image, **without network or secrets**, with the data's **last backup copy** mounted
read-only at the data path. Its output (256 KiB at most) passes the host's log redaction.
Adding or changing one is a change the plan lists. Details: [Runtime](runtime.md#diagnostics).

```toml
[[diag]]
name = "db-check"
cmd = ["node", "scripts/db-check.js"]   # integrity check, migration version, row counts
timeout = "2m"
```

### `[[snapshot]]`

| Key | Type | Default | Notes |
|---|---|---|---|
| `name` | string | required | `^[a-z][a-z0-9-]{0,31}$`, unique; at most 5 snapshots |
| `cmd` | array of strings | required | the sanitize command (argv), run in your image |
| `check` | array of strings | | optional; run after `cmd` on its result; non-zero refuses the snapshot |
| `timeout` | string | `"10m"` | for `cmd`; at most `30m` (`check` has 5m) |
| `component` | string | the one that mounts the data | whose image and limits; with a database, the public component |

Only with `[state] kind = "data"` or `"postgres"`. A dev box asks for a copy of the target's
data made by this command (`huta snapshot request`, [commands.md](commands.md)), and the owner
approves the resulting file with one tap. The command runs in the image of the release that
was live when the box asked, on the last backup copy, mounted read-only at the component's
data path, without network or secrets (env: the component's non-secret `env`, `RELEASE_SHA`,
`HUTA_PROJECT`, `HUTA_TARGET`, `HUTA_SNAPSHOT`, `HUTA_SNAPSHOT_OUT=/snapshot`), and writes its
result to `/snapshot` (so the data path may not be or contain `/snapshot`). `check` then runs
with `/snapshot` read-only. The result may hold only regular files and directories with names
of `[A-Za-z0-9._-]` (no leading `-`), at most 16 levels deep and 100 000 entries, and must
contain no secret value of the project; packed, it must fit the host's `max`. Postgres
targets are *planned*: there the command will change a throwaway copy in place through
`DATABASE_URL`. huta does not know what personal data is: removing it is this command's job.
For SQLite, write the result with `VACUUM INTO` (deleted rows stay in a copied file's free
pages). Adding, changing or removing one is
shown in the release plan on its own 📦 line with the commands (on a target the host allows
snapshots for; elsewhere the section does nothing), and such a release always needs the
owner's tap.

```toml
[[snapshot]]
name = "db"
cmd = ["node", "tools/sanitize.mjs"]                 # writes /snapshot/db.sqlite
check = ["node", "tools/sanitize.mjs", "--verify"]   # optional
timeout = "10m"
```

### `[[maint]]`

| Key | Type | Default | Notes |
|---|---|---|---|
| `name` | string | required | `^[a-z][a-z0-9-]{0,30}$`, unique; at most 10 entries |
| `cmd` | array of strings | required | the command (argv, no shell), 1..64 strings of at most 1024 characters, no NUL; `cmd[0]` is a command name (looked up in the image's `PATH`) or an absolute path that is not under the component's data path |
| `timeout` | string | `"10m"` | `90s`, `10m`; at most `30m` |
| `room` | string | 5 % of the volume | free space the command needs on the volume, `"200m"`, `"2g"`; `"0"` for none |
| `component` | string | the public one | whose image and limits; it must mount the data (`data = "/data"`) |

Only with `[state] kind = "data"`. The repo's own maintenance code (compress old logs, `VACUUM`
a database, recompress images), run **on the live data volume** by name: `huta maint <project>
<target> <name>` from a granted box, with no tap. huta stops every container of the target,
pins a quiet copy of the volume as a recovery point (7 days), runs the command in the live
release's image with its `ENTRYPOINT` replaced by `cmd[0]`, the app's uid, read-only root,
`/tmp` tmpfs, the target's limits, the image's `HEALTHCHECK` off, **no network and no secrets** (env: the registry's
non-secret `env`, `RELEASE_SHA`, `HUTA_PROJECT`, `HUTA_TARGET`, `HUTA_MAINT`), the live volume
read-write at the component's data path, then starts the site again. A run that hits its
timeout leaves the site stopped for the operator. Above 98 % of the blocks a run is refused
unless `room` fits the free space, and above 98 % of the inodes unless `room = "0"`. Adding or changing one is shown in the release plan on its own 🛠 line
with the whole argv, and such a release always needs the owner's tap (never one-tap). Absent,
nothing in the plan changes. How to write one, the outcomes and the undo:
[A full data volume](data.md#10-maint-the-repos-own-code-on-the-live-volume).

```toml
[[maint]]
name = "compact"
cmd = ["node", "scripts/compact.js", "--older-than", "30d"]
timeout = "10m"                 # at most 30m
room = "200m"                   # what it needs free while it runs; "0" for none
```

### `[monitor]`

| Key | Type | Default | Notes |
|---|---|---|---|
| `env` | array of strings | `[]` | `"sentry"` (`SENTRY_DSN`, `SENTRY_RELEASE`, `SENTRY_ENVIRONMENT`), `"matomo"` (`MATOMO_SITE_ID`) |

Your app gets these only if the host also grants them (`monitor` on the target in the
registry), and only once the host has made the Bugsink project or Matomo site: the plan says
which are set and why any are not. Never require them to start; treat them as optional. With
`"sentry"`, the host lets the target reach the Bugsink host on port 443 through the egress proxy
(the SDK must honour `HTTPS_PROXY`; there is no DNS in the container). Details:
[Runtime](runtime.md#monitoring).

```toml
[monitor]
env = ["sentry"]
```

## The image

### Enforced (the host refuses the release otherwise)

| Rule | Exact requirement |
|---|---|
| name on dev | `huta-build/<project>:<first 12 hex of the sha>` (`huta pack` sets it) |
| label | `org.opencontainers.image.revision=<full 40-hex sha>`, equal to the submitted sha (`huta pack` sets it) |
| label | `run.huta.project=<project>` (`huta pack` sets it) |
| user | `USER` set and not `root`, `0` or empty |
| platform | `linux/amd64` (`huta pack` always builds it) |
| no `VOLUME` | the image declares no `VOLUME` (Docker would attach unbounded writable storage); persistent data is the data volume |
| pull archive | one image; `docker save` output within 15 min, at most 2 GiB logical size and 20000 entries, no sparse files or duplicate paths |
| push | pulled by the exact digest you pushed |
| listen | the server listens on `0.0.0.0` at the `app.toml` `port`. Bound to `127.0.0.1` inside the container it never answers the host, and the release ends `nothing-activated` with `never reported <sha12>` |
| `/healthz` | answers within 30 s of start with `{"ok":true,"sha":"<full sha>"}` (details below) |

### Recommended (patterns, not checked)

- `ARG RELEASE_SHA` used to stamp `/healthz` at build time (`huta pack` passes
  `--build-arg RELEASE_SHA=<sha>`), or read `RELEASE_SHA` from the environment at run time;
- a numeric `USER` such as `20001:20001`;
- `LABEL` lines for the two labels too, so a plain `docker build` matches;
- base images pinned by digest; multi-stage builds; a small final image.

### How the container runs (generated by the host, not configurable from the repo)

- as the project's uid from the host registry (`user: <uid>:<uid>`), **not** your `USER`.
  Make files readable by any user; do not depend on file ownership;
- read-only root filesystem; `/tmp` is a tmpfs (16 MB unless the operator sets `limits.tmp`);
  the data volume (if any) is the only other writable place;
- `cap_drop: ALL`, `no-new-privileges`;
- memory, CPU and pids limits from the host registry (defaults `256m`, `1`, `128`);
- environment: the host registry's `env` and `secrets`, then `RELEASE_SHA`, `HUTA_PROJECT`,
  `HUTA_TARGET`, `HUTA_SLOT` (`a` or `b`; `job` in a job, plus `HUTA_JOB`), and the egress
  variables when the target has egress ([Runtime](runtime.md#egress));
- **no DNS**: names don't resolve inside the container (Docker's resolver would otherwise be a
  way out). Outbound HTTPS goes through the egress proxy, which resolves names itself;
- the container port is published on a loopback port of the host only; the host's web server
  proxies to it;
- each target gets its own Docker bridge with **no route out**; the only thing it can reach is
  the host's egress daemon, and only for what the target is allowed;
- the old slot gets SIGTERM after the switch plus `drain` seconds, then is killed 10 s later.

### `/healthz`

After start, the host polls `http://127.0.0.1:<slot port><health>` for up to **30 s**. It passes
only when:

- the status is 2xx (redirects are **not** followed: a redirect fails);
- the body is at most 64 KiB of JSON;
- `ok` is JSON `true` and `sha` equals the full 40-hex release sha.

```json
{"ok":true,"sha":"0123456789abcdef0123456789abcdef01234567"}
```

Serve it with `Cache-Control: no-store`: after the switch the host fetches
`https://<host><health>` through Cloudflare and expects the new sha.

Keep it shallow: don't make it depend on an outside API, or that API's outage blocks releases.

### HTTP behaviour belongs in the image

The generated vhost does TLS, compression, a Cloudflare-only IP filter, and a `reverse_proxy` to
the live slot. Nothing else. Your headers (CSP, caching), redirects, rewrites and 404 pages go
in your own server's config inside the image. What the vhost passes to your app:
[Runtime](runtime.md#what-the-web-server-passes-to-your-app).

## Host side: registry (the operator writes this)

You cannot install it. When a project or target is new, give the operator this file, filled
in. File: `/etc/huta/projects.d/<project>.toml`.

```toml
schema = 1
project = "myapp"
repo = "example/myapp"           # GitHub owner/name; the host reads it with a read-only token
app_toml = "deploy/app.toml"     # path of the manifest in the repo
boxes = ["mybox"]                # dev boxes that may submit it and read its status, log, jobs, logs
uid = 20001                      # 20000..29999, unique across projects
log_drop = ["enter setup code"]  # optional: log lines holding one of these are never stored

[legacy.myapp-old]               # optional: a service of this project that huta doesn't run
unit = "myapp.service"           # its journal is readable with huta logs myapp myapp-old
env_file = "/opt/myapp/.env"     # its values are redacted too; unreadable: nothing is shown
crashes = 12                     # optional: its Bugsink project id (huta crashes)

[targets.prod]
hosts = ["myapp.example.org"]    # must be in a Cloudflare zone the host allows
cloudflare = "orange"            # "orange" only
slots = [18300, 18301]           # two free loopback ports, 1025..65535, unique on the host
limits = { memory = "256m", cpus = 1, pids = 128, tmp = "64m" }
approve = "always"
require_ci = true
keep_releases = 5
drain = 10                       # seconds the old slot keeps running after the switch

# Optional, as the project needs:
env = { PUBLIC_ORIGIN = "https://myapp.example.org" }   # not secret
secrets = ["API_TOKEN"]          # names; values set with `huta secret set` on the host
job_secrets = { watch = ["CHAT_TOKEN"] }   # secrets only that job gets, never the web container
egress = ["api.example.com:443", "*.cdn.example.net:443"]   # or "none" (default)
upstreams = ["vpn-exit"]         # named host services from huta.toml [upstreams.*]
data = { size = "2g", backup = "hourly", concurrent = false }   # + browse = "dirs", warn = 85, maint = true, rm = true, grow = true, grow_max = "64g"
access_log = true                # false: no access log for this site
logs = { days = 7, max = "200m", boxes = true, jobs = false }   # huta logs (these are the defaults)
crashes = 11                     # its Bugsink project id, for huta crashes (needs [crashes] in huta.toml)
adopt = "myapp.example.org.caddy"   # only when moving a live site (moving.md)
```

`boxes` names the dev boxes that may use this project: pull, the dev container's name; push,
the name the box was enrolled under. Any other box gets `no project '<name>' for box <box>`,
the same answer as for a project that doesn't exist, for submit, `status`, `log`, `jobs` and
`logs`.
Without `boxes`, only the host's own CLI can act on the project. Several projects on one box
see each other: the box is the unit huta can tell apart.

| Field | Type | Default | Checked |
|---|---|---|---|
| `schema` | int | | must be `1` |
| `project` | string | | must equal the file name |
| `repo` | string | | required |
| `app_toml` | string | | required |
| `uid` | int | | 20000..29999, unique across projects |
| `log_drop` | array | `[]` | up to 32 strings of 3..200 characters, matched case-insensitively; a log line holding one is never stored or shown (for values the app makes at run time, such as a pairing code) |
| `targets.<name>` | table | | name `^[a-z][a-z0-9-]{0,30}$`; **unknown keys refused** |
| `hosts` | array of strings | | valid hostnames, unique across the registry |
| `slots` | array of 2 ints | | 1025..65535, unique across the registry |
| `cloudflare` | string | `"orange"` | `"orange"` only (Origin CA certificate, Cloudflare-only filter); plain mode with ACME is *planned* |
| `approve` | string | `"always"` | `"always"` only; unattended releases are *planned* |
| `limits` | table | `{memory="256m", cpus=1, pids=128, tmp="16m"}` | only these four keys; `tmp` 1m..4g (it counts as memory) |
| `require_ci` | bool | `true` | the newest run of the GitHub Actions workflow named `ci` for the sha, on `push` to `main`, is completed with success |
| `keep_releases` | int | `5` | old images beyond this are untagged |
| `drain` | int | `10` | 0..300 seconds |
| `env` | table | `{}` | names `^[A-Z][A-Z0-9_]{0,63}$`, not `HUTA_*`, proxy or loader variables; one-line string values |
| `secrets` | array | `[]` | names as for `env`, not also in `env`; every secret must be set or the plan is refused |
| `job_secrets` | table | `{}` | job name → secret names given **only** to that job's runs (not to the web container); names as for `secrets`, not also in `env` or `secrets` |
| `egress` | `"none"` or array | `"none"` | entries `host:port`, `*.suffix:port`, `*:port` or a literal `ip:port` (`[v6]:port`) |
| `upstreams` | array | `[]` | names defined in `huta.toml` `[upstreams.<name>]` |
| `data` | table | | `size` 64m..512g (required), `backup` `hourly`/`daily`/`off`/an OnCalendar (default `daily`), `concurrent` bool (default `false`), `browse` what `huta data du|ls` may show a box: `"off"`, `"dirs"` (default: directory names, sizes and file counts, no file names) or `"files"` (also `ls` and the largest files), `warn` the percent of blocks or inodes that sends the owner the data warning (50..99, default 85; again at 95 and 99), `maint` whether a box may `huta data rm|prune` in the live release's `cleanable` directories (default `true`; `false` refuses with "maint is off"), `rm` whether a box may ask the owner to delete elsewhere in the volume, each delete a plan with a copy aside and an undo (default `true`; `false` refuses with "deletes outside the cleanable directories are off"); `maint` also decides whether a box may run the live release's `[[maint]]`; `maint_per_day` the most `[[maint]]` runs boxes may start per target in 24 hours, failures included (1..100, default 12; the operator on the host is not counted); `output` whether a `[[maint]]` run's output (through the log gate) reaches the box (default `false`: the box gets the exit code, duration, free-space change and outcome, the output stays on the host for 24 hours); `grow` whether a box (or the operator) may ask the owner to grow the volume with `huta data grow`, one tap, online (default `true`; `false` refuses with "growing the data volume … is off"); `grow_max` the largest size such a request may ask for (64m..512g, default `64g`). A growth the owner approved is kept on the host and the registry's `size` stays as written: the volume's size is the larger of the two ([A full data volume](data.md)). Keys left at their default don't appear in a plan. Needs `[backup]` in `huta.toml` (its directory holds the copies; `backup = "off"` only turns off the schedule and shipping) |
| `access_log` | bool | `true` | |
| `crashes` | int | | the target's Bugsink project id (`huta crashes`); with `monitor.errors` huta uses this project instead of making one |
| `monitor` | table | | `{ uptime, jobs, errors, analytics }` booleans: what huta wires the target into (needs `[monitoring]` in `huta.toml`; `errors` needs `[monitoring.bugsink]`, `jobs` `[monitoring.healthchecks]`; `jobs` is *planned*). With `errors`, a release that gets `SENTRY_DSN` may also reach the Bugsink host on 443 |
| `matomo` | int | | a Matomo site id to use instead of making one (needs `monitor.analytics`) |
| `watch` | table | | a watch window after each release (needs `monitor`): `window` (5m..2h, default the host's, 15m), `new_issues` (default 1; 0: off), `events` (default 10; 0: off), `factor` (default 3.0), `on_degraded` (`"notify"` only; `"rollback"` is *planned*) |
| `components.<name>.monitor_env` | bool | `false` | this component also gets the monitoring variables (the public one always does) |
| `snapshot` | table | | data snapshots for dev boxes (needs `data` or `postgres`; snapshots of `postgres` targets and delivery over push are *planned*; pull needs `[transport.pull] owner_gid` in `huta.toml`): `max` packed size (1m..2g, default `200m`), `keep` how long a delivered copy stays on the host (1m..7d, default `24h`), `per_day` accepted requests a day, failures included (1..24, default 4), `scratch` work space (64m..16g, at least `max`, default `2g`), `max_age` refuse an older backup copy (optional), `canaries` names of secret files no target uses whose values must never appear in a snapshot (ASCII, at least 8 characters, matched in any case; a missing one refuses every snapshot) |
| `legacy.<name>` | table | | project level: `unit` (`*.service`), `env_file` (absolute; required), `crashes` (optional); the name may not also be a target |
| `logs` | table | `{days=7, max="200m", boxes=true, jobs=false}` | `days` 1..90, `max` 16m..20g; `boxes`: the project's boxes may read the slots' logs; `jobs`: and the jobs' output |
| `adopt` | string | | a file name in Caddy's sites directory (`*.caddy`) |
| `health_timeout` | int | `30` | 5..900 seconds a new slot has to report healthy on `/healthz` |
| `migrate_secrets` | array | `[]` | secret names `[migrate]` gets (it gets no others) |
| `box_env` | bool | `true` | the project's boxes may set this target's own env: values in `secrets/<p>/.box/<target>/`, given to the public component only; a name the registry, huta or an operator secret already uses is refused, and a store that breaks a rule (say the registry took a name since, or `box_env = false` with values left) refuses plans and starts. Set from a box with `huta env` ([commands](commands.md)) |
| `migrate_online` | bool | `false` | `true` lets a release migrate online when it asks (`[migrate] online = true`), the live release runs on the new schema, and releases may overlap |
| `components.<name>` | table | | for a component of an app with several: `limits`, `env`, `secrets` (the target's own secrets reach only the public component) |
| `external.<name>` | table | | where an `[external.<name>]` goes: `name` (Pages project or Worker), `account` (32 hex), `token` (a platform secret name; Cloudflare tokens are account-wide), Workers also `routes` (like `example.org/api/*`, in an allowed zone, not another target's host) and `compatibility_date`. Needs `[external] wrangler` in `huta.toml` |
| `postgres` | table | | `version` (a name in `huta.toml` `[postgres.images]`), `size` (256m..2t), `backup` (`hourly`/`daily`/`off`/an OnCalendar, default `daily`), `limits` (default 1g memory, 2 cpus). Needs `[backup]` in `huta.toml`. A target named `<this>-pg` can't exist next to it |
| `worker_liveness` | int | `10` | 1..300 seconds a new worker must stay up after the switch |
| `edge` | table | `{}` | `body` (request body limit, 1m..64g) and `timeout` (upstream read/write timeout, like `90s`, `10m`, `2h`; at most 24h). Unset: nothing is added to the vhost |
| `kind` | string | `"app"` | `"gateway"`: a hostname huta proxies to a service it doesn't run (below) |

Before the first release the operator runs `huta edge <project> <target> --apply` (and approves the plan)
(certificate, vhost answering 503 `not released yet`, Cloudflare per-host SSL rule; with
`adopt`, only the certificate: the old site keeps serving). If a host has no address record (A,
AAAA or CNAME; MX, TXT and the like don't count) and no covering wildcard, `--apply` creates a
**proxied A record** to the host's
`platform.public_ipv4`. It never edits or deletes an existing record.

### Gateways: a hostname for a service huta doesn't run

A target with `kind = "gateway"` runs nothing. huta does its edge exactly as for an app (DNS
record, Origin CA certificate, strict SSL rule, a vhost with the Cloudflare-only filter and the
access log, plan and approval, journaled change, `huta traffic`) and proxies to an upstream the
operator names. It doesn't build, release, check or roll back that service.

```toml
[targets.media]
kind = "gateway"
hosts = ["media.example.org"]
gateway = { to = "100.64.0.5:8080", secret = "GATEWAY_KEY", header = "X-Gateway-Key" }
edge = { body = "1g", timeout = "10m" }
```

- `to` is an IP address and port in loopback, private (10/8, 172.16/12, 192.168/16), CGNAT
  (100.64/10) or ULA (fc00::/7) space. Names and public addresses are refused: the host never
  proxies to the internet.
- `secret` and `header` (together, optional): huta sends that header with the secret's value to
  the upstream. The value lives in its own file (`/etc/caddy/huta-secrets/<p>--<t>.caddy`,
  root and the `caddy` group only) that the vhost imports; the vhost itself never holds it.
  Values with quotes, braces, `$` or spaces are refused. Set it with `huta secret set`.
- A gateway accepts only `kind`, `hosts`, `gateway`, `edge`, `cloudflare` and `access_log`. A
  project of gateways only needs no `repo`, `app_toml` or `uid`.
- `huta edge <p> <t> --apply` (then `huta approve <id>`) creates or changes it. Release
  commands (`submit`, `status` of a target, `stop`, `logs`, jobs) refuse a gateway.


---

<!-- https://huta.run/docs/runtime.md -->

# Runtime: secrets, egress, data, jobs, checks

What your app gets at run time, and how to write it so it works on huta. The keys themselves
are in [Contract](contract.md). Everything here is decided by the operator's host registry; you
declare needs, the operator grants them.

## Secrets and environment

- Non-secret settings come from the target's `env` in the host registry; secrets from its
  `secrets` list. Both arrive as **environment variables**. Values are never in the repo, the
  image, a plan or a log line huta writes.
- The operator sets a secret on the host with `sudo huta secret set <project> <NAME>` (value
  from stdin), or copies named keys from an existing `.env` with
  `sudo huta secret import <project> NAME… --from <file>`. A plan lists secret **names** only;
  a missing secret refuses the plan (`secret API_TOKEN is not set: sudo huta secret set …`).
- **From a dev box**, for a name the host registry already lists for the project:
  `huta secret set <project> <NAME>` (value from stdin, not echoed on a terminal) or
  `huta secret import <project> NAME… --from <env file>`. The host **stages** the value: it is
  never answered, logged or shown, and it goes live only with the next release of a target
  that uses the name, **after the owner approves it**. That plan lists
  `🔑 new value for secret <NAME>, sent by a dev box …`. With no code change, submit the live
  commit again (a redeploy) to get such a plan. A staged value also counts as set, so a first
  release doesn't need the operator to set it first. A box can't add names (the operator does,
  in the registry), can't read values back, and can't touch other projects. If the value is
  sent again before approval, the plan can't be approved (`a secret value staged by a box
  changed since this plan was made`): submit again. A project's secrets are shared by its
  targets: once one target's release applies the value, the other targets' jobs get it at
  their next run, and their web containers at their next release or restart (the plan line
  names those targets); their plans made before that can't be approved (`a secret's live
  value changed since this plan was made`). Values go live **with the release or not at
  all**: if it ends `nothing-activated` or `rolled-back`, the old values are live again and
  the new ones staged again. While it runs, the project's jobs already read the new values.
- A box sends one line (up to 8192 characters, no control characters). A multi-line secret,
  such as a PEM key, is set by the operator on the host.
- **A target's own env, without the operator** (box env): `huta env set|import <project>
  <target>` stages variables the registry doesn't list, for that one target; they go live
  with the next release of it the owner approves (`huta env apply` plans one from the live
  release), and only its public component gets them (not jobs, `[migrate]` or other
  components). Names the registry or huta already use are refused. Good for a page password
  that changes often or a set of settings at project start; a value shared by several targets
  or given to a job is still a registry secret. See [commands](commands.md).
- Never pass a value as a command-line argument or paste it into chat: pipe it in
  (`printf %s "$VALUE" | huta secret set …`) or point `--from` at a file that is not in the repo.
- A secret only a job needs (a chat token for a watcher, say) goes in `job_secrets` for that
  job: its runs get it, the web container's environment never does. Ask for that instead of a
  target-wide secret whenever the web process doesn't need the value. It limits exposure to
  the running web process, not to your code: the job runs your image and could write the
  value to the data volume. When a release adds such a job or changes its command, the plan
  and the approval message show `🔑 job <name> gets <secrets> — <command>` (also when an
  existing job newly gets a secret). Such a job runs exactly its `cmd`: the image's
  `ENTRYPOINT` is replaced by `cmd[0]`, so give the full command (`["node", "jobs/watch.mjs"]`).
- A new value takes effect on the next release, or with `sudo huta restart <project> <target>`
  (recreates the live slot: a few seconds of 502).
- Trailing newlines and surrounding whitespace of a value are trimmed.
- Your app can read every secret it is given and could send it anywhere it can reach: egress
  rules limit where, not what.

**Ask the operator for:** each variable name and whether it is secret (they add names to the
registry) when a job, `[migrate]`, a non-public component or several targets need it; one
target's own variables you can set yourself with `huta env`. Values: send them yourself with
`huta secret set` / `huta env set` when you have them, or the operator sets them on the host.
Never in chat, the repo or a commit.

## Monitoring

If the repo asks (`[monitor] env` in `app.toml`) and the host grants (`monitor` on the target),
the public component (and components the registry marks `monitor_env`), and jobs that run in
them, get:

| Variable | Value |
|---|---|
| `SENTRY_DSN` | the target's own Bugsink project's DSN (a secret: redacted in logs) |
| `SENTRY_RELEASE` | the release's sha |
| `SENTRY_ENVIRONMENT` | the target's name (`prod`, `staging`) |
| `MATOMO_SITE_ID` | the target's Matomo site id |

- Each target has its own Bugsink project and Matomo site (staging never mixes with prod).
- The host makes them when it plans a release. If that fails (the service is down), the plan
  says which variables are not set and why, and the release goes ahead without them; they
  arrive with a later release. Your app must start without them.
- A value the host registry sets itself (`SENTRY_DSN` in `env` or `secrets`) wins.
- Events go out through the egress proxy to the Bugsink host on 443 (`HTTPS_PROXY` is set; no
  DNS). Most Sentry SDKs honour `HTTPS_PROXY`; check yours.
- Migrations and diagnostics never get these variables.
- With `watch` on the target, each release is watched after it goes live; new Bugsink issues
  and a jump in error events count against it ([Approval](approval.md#notifications)).
  Errors your app reports before a release don't: only those after the switch, against the
  rate before it.

## Egress

By default a target has **no way out**: no route to the internet, the LAN or the host, and no
DNS. Two kinds of exception exist, both granted by the operator.

### Allowlisted HTTPS (`egress = ["api.example.com:443", …]`)

A proxy on the host (the egress daemon) opens tunnels only to the listed `host:port` entries.
Your container gets:

```
HTTPS_PROXY=http://huta-egress:4880   https_proxy=…   HTTP_PROXY=…   http_proxy=…
NO_PROXY=localhost,127.0.0.1,huta-egress   ALL_PROXY=   NODE_USE_ENV_PROXY=1
```

- **Your HTTP client must use the proxy variables.** curl, Python `requests`/`httpx`/`urllib`,
  Go's `net/http`, Node ≥ 22.21 / 24 built-in `fetch` and `http(s)` (with
  `NODE_USE_ENV_PROXY=1`, set for you) do. Raw sockets, `aiohttp` without `trust_env=True`,
  and libraries with their own agent don't: those connections fail (there is no other route).
- Only `CONNECT` tunnels (HTTPS, or anything that tunnels). Plain `http://` requests are
  refused with 405.
- Names are resolved by the proxy. A name that resolves to a non-public address (loopback,
  private, link-local, CGNAT/tailnet) or to the host itself is refused, so an allowed name
  can't be pointed at the LAN. A literal `ip:port` entry (written by the operator) is the only
  way to reach a non-public address.
- Entries: `host:port`, `*.suffix:port` (any subdomain, not the bare suffix), `*:port` (any
  public host; the operator's explicit choice).
- Refusals are logged on the host (`journalctl -u huta-egress`) with the reason; your client
  sees `403` (not allowed), `502` (unreachable) or `405` (not CONNECT).
- Hostnames behind a CDN are fine: the check is by name, not by IP.

### Upstreams (`upstreams = ["vpn-exit"]`)

Named services the operator defines on the host (a SOCKS exit, a tailnet API, …). For each,
your container gets `HUTA_UPSTREAM_<NAME>=huta-egress:<port>` (name upper-cased, `-` → `_`),
and connects there exactly as it would to the original service. It is a plain TCP forward,
so an HTTP service behind an upstream is called as `http://huta-egress:<port>/…`; `huta-egress`
is in `NO_PROXY`, so proxy-aware clients dial it directly.

**An upstream is a capability of its own.** If it is a SOCKS or HTTP proxy, it can reach
whatever *it* can reach; the allowlist above doesn't apply to it. The plan shows each upstream.

### No DNS

Names don't resolve inside the container. Don't resolve hostnames yourself before connecting;
let the proxy-aware client send the name. Health checks and your own `/healthz` must not depend
on outside services.

## Data

With `state.kind = "data"` and `components.<c>.data = "/data"`, the target has its own
filesystem of a fixed size, mounted read-write at that path in the components that name it and
in every job that runs in one of them.

**Its size.** The operator sets it when the project is onboarded: `data.size` in the host
registry. Small sites usually get 1–2 GiB. The repo can't set or change it. If your project
expects more (uploads, a growing database, media), say so in the server request you send the
operator at onboarding: the size you need at first and how fast it grows ([Start
here](start.md)). Later, when the data really grows, a dev box asks the owner to grow it with
`huta data grow <project> <target> <size>`: one tap in Telegram, grown online while the site
runs, never shrunk ([A full data volume](data.md#11-the-volume-is-too-small-ask-to-grow-it)).
The host grows a volume only while its disk could hold every volume full plus a reserve
(10 GiB by default) for releases, logs and backups.

- It is owned by the project uid, mode 0700. It contains an empty `lost+found` (root's, leave it).
- When it is full, writes fail with "no space left". The owner gets a Telegram warning at the
  registry's `data.warn` (default 85 %) of blocks or inodes, and again at 95 and 99 %.
  `huta status` shows the use; `huta data du` and `huta data ls` show what fills it;
  `huta data grow` asks the owner for a larger volume (never smaller).
  [A full data volume](data.md) says what to do, step by step.
- Nothing else is writable except `/tmp` (tmpfs, lost on restart).

### Cleanable directories

`[state] cleanable = ["cache/", "tmp/", "logs/"]` ([Contract](contract.md#state)) tells the
host that these directories of the data volume hold nothing that matters. A dev box may then
empty them on the **live** volume, while your app runs, with no tap and no backup copy first
(`huta data rm`, `huta data prune`; [A full data volume](data.md#5-cleanable-directories)).
So write the app for that:

- Anything in them, or a whole subdirectory, can vanish at any moment, between two of your
  system calls. A cache miss must rebuild, not fail; a temp file you are still writing may lose
  its name (your open file keeps working, but you can't reopen it by name).
- The directory you declared stays (`rm cache/` empties it). Directories inside it may be
  removed, so create them again before you write (`mkdir -p` / `os.makedirs(…, exist_ok=True)`).
- Never keep the only copy of anything there: users' uploads, a database, a queue, state a
  restart needs.
- A file your process still has open keeps its room until you close it. Close temp files and
  rotate logs by reopening them, or the room comes back only at the next restart.
- `/healthz` must not depend on anything in them.
- Don't build a directory in a cleanable directory and then move it out (into `uploads/`):
  a cleanup running at that moment may already be inside it. Build it outside, or move single
  files (a file is removed by its name, so once moved it is safe).

### Maint

`[[maint]]` ([Contract](contract.md#maint)) declares maintenance commands a dev box may run
by name on the **live** data volume: `huta maint <project> <target> <name>`, with no tap (the
owner approved them with the release that lists them). Each run:

- **stops the site** first: every container of the target, also on a target whose data allows
  two writers. Visitors get a 502 until it ends. A target the operator stopped stays stopped;
- **pins a copy** of the volume (one rsync pass while nothing writes, then hard links), kept 7
  days as the run's recovery point (`huta data undo <id>`, the operator's). The copy uses the
  host's backup disk like a backup does;
- runs **one container**, `huta-maint_<project>_<target>`, in the **live** release's image (the
  component's; by default the public one): `cmd[0]` replaces the image's `ENTRYPOINT` and the
  rest of `cmd` are its arguments; the image's `HEALTHCHECK` is off; the project's uid,
  read-only root, `/tmp` tmpfs (`limits.tmp`), no capabilities, no new privileges, the
  target's memory, CPU and process limits;
- **no network** (`--network none`: no DNS, no egress proxy, no other container, no database
  server) and **no secrets**: the environment is only the registry's non-secret `env`,
  `RELEASE_SHA`, `HUTA_PROJECT`, `HUTA_TARGET` and `HUTA_MAINT` (the entry's name). No secret,
  no `job_secrets`, no box env values, no `DATABASE_URL`, no monitoring DSNs;
- the live volume is mounted **read-write** at the component's data path; the files are the
  app's own (same uid), as the app left them;
- at most the entry's `timeout` (default 10 minutes, at most 30). Its stdout and stderr go
  through the log gate and are kept on the host for 24 hours (the box sees them only with the
  registry's `data.output = true`); Docker keeps no log of it;
- when the command **exits by itself** (any exit code) and the host has confirmed the
  container is gone, the site starts again. When it **hits its timeout** (or huta stops while
  it runs, or its end can't be confirmed), the container is killed, the run is
  `needs-human` and the site **stays stopped** until the operator runs `huta start` (keep what
  it did) or `huta data undo <id>` (the copy back). So write it to survive being killed: new
  files beside the old, `rename` into place, transactions.

Above 98 % of the blocks a run is refused unless the entry's `room` (default 5 % of the volume)
fits the free space; above 98 % of the inodes, unless `room = "0"`. Boxes may start `data.maint_per_day` runs per target in 24 hours (default 12),
failures included. How to write a good one: [A full data
volume](data.md#writing-a-good-maint).

### Postgres

With `state.kind = "postgres"` (and `postgres = { … }` granted in the registry), every component
gets `DATABASE_URL=postgresql://app:…@postgres:5432/app`. The `app` role reads and writes rows;
it can't create or change tables. Schema changes go in `[migrate]`, whose container gets
`DATABASE_URL` for the `migrate` role (it owns the schema) and reaches only the database. Your
code should connect with that variable as given (it contains the password; never log it).

### Several components

Each component also gets `HUTA_COMPONENT=<its name>` and reaches the others of its slot by name
(`http://api:8081`); they are excluded from the egress proxy (`NO_PROXY`). Only the public
component receives the target's own secrets; others get what the registry names for them.

### One writer, or two at once

During a release the old and the new version can overlap. Which order huta uses:

| | concurrent (`concurrent_safe = true` in **both** the live and the new release's app.toml, **and** host `data.concurrent = true`) | one writer (the default) |
|---|---|---|
| order | new slot starts while the old serves; switch; old stops after `drain` | old slot **stops**, a quiet local copy of the data is taken, new slot starts, health, smoke, switch. A running job of the target makes the release end `nothing-activated` before anything stops (submit again later) |
| downtime | none | the site answers 502 from the stop until the switch (seconds) |
| both versions write the data | yes, during start-up checks and the drain | never |
| new slot fails before the switch | it stops; the old one kept serving | it stops, **the copy is restored**, the old slot starts again: `nothing-activated` |
| public checks fail after the switch | switched back automatically: `rolled-back` | stays live: `needs-human` (the new release has written data and served traffic; going back is a human decision, `huta rollback`) |

To be concurrent-safe, make the two versions never write the same file: name files per slot
(`HUTA_SLOT` is `a` or `b`), for example `events/2026-11-09.a.ndjson`, and read `*.ndjson*`.
SQLite with two processes on one file is not concurrent-safe across schema changes: leave it
one-writer.

### Backups

- On the operator's schedule (`data.backup`: `hourly`, `daily` or an OnCalendar), and before
  every concurrent release, huta makes a **consistent copy**: one `rsync` pass while the app
  runs, then the filesystem is frozen for a second pass that copies everything that differs,
  then thawed. Writers block for that moment (typically well under a second); reads continue.
  The copy is crash-consistent: an SQLite database in WAL mode opens from it as after a power
  cut. Keep the `-wal` file next to the database (huta copies it).
- A one-writer release copies while nothing runs (no freeze).
- A new copy replaces the previous one only when complete; the one before is kept too. Then the
  operator's ship command sends it off the server. `huta data status` shows when the last local
  copy and the last off-site copy were made; a plan shows it too.
- **Restore is manual**: the operator stops the target and restores from the copy or the
  off-site store. If huta itself is interrupted in the middle of a one-writer release, the next
  huta command on the target finishes the recovery: it stops the new slot, puts the
  pre-release copy back and starts the old slot. huta never restores data on its own, except the case above (a one-writer
  release that failed before its switch).
- Seeding from an existing server: the operator runs `huta data import` ([Moving a live site](moving.md)).
  Until an import has completed, nothing of the target starts (an interrupted import has to be
  run again).
- Getting data out: the owner runs `sudo huta data export <project> <target> [path…] > out.tar`
  on the host (a tar of the last copy). There is no agent-side export: ask the human, or
  publish what you need (for example an anonymised rollup written by a job).

## Jobs

- A job runs on its schedule in the **live** release's image (after a rollback, the old
  release's jobs), as the project uid, with the same limits, env, secrets, data mount and
  egress as the web container, plus `HUTA_SLOT=job`, `HUTA_JOB=<name>` and that job's own
  `job_secrets`.
- Scheduled work that belongs to the project runs here, not in CI: a watcher that checks the
  public site and alerts a chat is a job with its token in `job_secrets` and the chat API in
  `egress`.
- It runs **next to** the live web container. With one-writer data it holds the target's lock
  while it runs: a release waits (up to 5 minutes) for it, and it waits (up to 10 minutes) for a
  release. Write jobs that are safe to run while the app serves (for example rotate by renaming
  a file the app reopens).
- Killed after `timeout`. Exit status 0 is success; anything else fails the run, and host
  alerting sees the failed unit. Each run records its peak memory against the target's limit
  (sampled every 0.5–2 s, so a final spike or a very short job may not show), and
  `OUT OF MEMORY` when the kernel killed a process in it: the limit is per target, so a job
  that needs much more than the web container raises it for both. Output goes to the host's journal and to the target's logs
  (`huta logs --job <name>`, readable from a box only where the host sets `logs.jobs = true`),
  with known secret values replaced (best effort: don't print secrets).
- One run at a time per job; a run that would overlap the previous is skipped by systemd.
- `after_release = true` also runs the job once whenever a release of the target goes live
  (rollbacks too), for work that should match the new code at once, such as regenerating a
  published rollup. It starts after the release has finished and released the target's lock;
  its result is the job's, never the release's (a failure fails the job's unit, the release
  stays live). If the host dies between the switch and that start, the run is skipped and the
  schedule runs it next. Not on `huta restart`/`start`.
- `huta jobs <project> <target>` on dev (and `huta job list` on the host) shows the schedule,
  next run and the outcome of recent runs (exit status and duration, no output); the owner
  can run one now with `huta job run` on the host. Dev can't trigger a run.
- Adding, removing or changing a job is an infra change in the plan.

## Logs

Write logs to **stdout and stderr**, one event per line. The host keeps them for `huta logs`
(7 days and 200 MB per target unless the host registry says otherwise), across releases and
slot swaps, including a slot that never became healthy. There is no syslog socket and no log
file the host reads: a file under `/tmp` or the data volume stays yours.

Every line passes the host's redaction before it is stored: each secret value, its parts (list
entries, `k=v` values, every URL `user:pass@` inside it, wherever it sits) and their
URL-encoded, JSON-escaped and base64 forms become `‹redacted›`; lines with one of the project's
`log_drop` strings are dropped. Parts under 8 characters are not caught on their own, except in
URL form: `:pass@` and `user:pass@` at any length (from 3 characters), a bare `user:pass` from
6, and the base64 of `user:pass` (Basic auth). A value the app makes at run time is not a known
secret: redact in the app first, and name such lines in `log_drop`.

## Diagnostics

`[[diag]]` ([Contract](contract.md#diag)) declares checks a dev box may run by name:
`huta diag <project> <target> <name>`.

- They run in the **live** release's image, as the project's user, with the web container's
  limits, a read-only root and `/tmp`.
- **No network** (not even the egress proxy) and **no secrets**: only the registry's
  non-secret `env`, `RELEASE_SHA`, `HUTA_PROJECT`, `HUTA_TARGET`, `HUTA_DIAG`.
- With data, the **last backup copy** (not the live volume) is mounted **read-only** at the
  data path; the answer says how old it is. Without a backup yet, it runs without data and
  says so.
- **SQLite in WAL mode:** copy the database **and its `-wal` file** to `/tmp` and open the
  copy. On the read-only mount, `immutable=1` ignores the `-wal` (rows committed there are
  missing) and `mode=ro` can't create the `-shm` it needs. `/tmp` counts against the target's
  `limits.tmp`; a database larger than that needs a bigger `tmp` from the operator.
- Bounded: its `timeout` (at most 5 minutes), 256 KiB of output, one diag per target at a
  time. Output passes the same redaction as logs; every run is an event on the host.
- Good uses: an integrity check, the schema/migration version, row counts per table, a config
  sanity check. Print counts and states, not records.

## Smoke checks and automatic revert

`[[smoke]]` checks ([Contract](contract.md#smoke)) run twice:

1. **Before the switch**, on the new slot over loopback, with `Host:` the target's first host
   and `X-Forwarded-Proto: https`. A failure stops the new slot; nothing changed
   (`nothing-activated`).
2. **After the switch**, through Cloudflare at `https://<host>`, together with the public
   `/healthz` check, while the old slot still runs. A check that gets no answer at all (the
   name doesn't resolve yet, the connection fails) is tried again for up to 30 s, as the
   `/healthz` check is; a wrong status, header or body is not. A failure reverts automatically for
   concurrent targets (`rolled-back`, the old release serves again) and for an adopted site's
   first release (the old config serves again). For one-writer targets it ends `needs-human`
   (see the table above). A first release with nothing to go back to ends `needs-human` too.

Write checks that hold both on loopback and through Cloudflare: Cloudflare may add headers and
replace `Server`, and you shouldn't let it cache what a check looks at.

## What the web server passes to your app

- Every request header, unchanged, including `cf-*`. Hop-by-hop headers are dropped.
- **The visitor's address is `CF-Connecting-IP`.** Only Cloudflare can reach the site (other
  peers are dropped), and Cloudflare sets that header.
- `X-Forwarded-For` is the Cloudflare edge address that connected (huta's web server doesn't
  trust incoming forwarding headers); don't use it as the visitor.
  `X-Forwarded-Proto` is `https`, `X-Forwarded-Host` the requested host.
- Access logs: one file per host on the server, unless the operator sets `access_log = false`
  (then none). If your privacy notes depend on "no access logs", ask for that and check the
  plan says `access log off`.


---

<!-- https://huta.run/docs/data.md -->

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


---

<!-- https://huta.run/docs/moving.md -->

# Moving a live site onto huta

For a site that already serves its hostname from the same server some other way (its own vhost
file, a systemd unit, a cron job, a data directory). huta takes it over without a gap and
without risking the only copy: the old config keeps serving until huta's first release has
passed its checks, and goes back if the first public checks fail.

## What to prepare in the repo (you)

1. Everything in [Start here](start.md): a Dockerfile, `/healthz`, `deploy/app.toml`.
2. **Move the site's HTTP rules into the image.** huta's vhost only does TLS, compression,
   the Cloudflare filter and the proxy. Headers (CSP, caching), redirects, rewrites, content
   negotiation, static files: your own server inside the image (for example Caddy or nginx in
   front of your app, in the same container).
3. **Persistent state** → `state.kind = "data"`, one mount path (`data = "/data"`). Make your
   app's data directory configurable (an env var such as `DATA_DIR`) and point it there.
4. **Timers and cron jobs** → `[[jobs]]`, as commands in your image (a script, not a shell
   one-liner in a unit file).
5. **Secrets** → environment variables listed by name for the operator (values never in the
   repo). Once the names are in the registry, you can send the values yourself with
   `huta secret import <project> NAME… --from <old .env>` if you can read the old `.env`; the
   first release's plan lists them for the owner's approval.
6. **Outbound calls** → a list of `host:port` for the operator, and make your HTTP client use
   the proxy variables ([Runtime](runtime.md#egress)). Calls through an existing SOCKS or VPN
   exit → an upstream (`HUTA_UPSTREAM_<NAME>`).
7. **Checks** → `[[smoke]]` for what must be true before traffic moves: the canonical page, the
   headers you rely on, content negotiation, `noindex`, a 404.
8. If something checks the public site from outside (an uptime probe, a watcher), it can stay
   where it is; it doesn't need to run on the server.

Then write `docs/huta-migration.md` in the repo for the operator: env names (secret or not),
data path and size, egress list, upstreams, jobs, whether two releases may share the data, and
the old pieces to retire.

## What the operator does (on the host)

1. **Registry:** `/etc/huta/projects.d/<project>.toml` with the target's hosts, slots, `env`,
   `secrets`, `egress`, `upstreams`, `data`, `access_log`, and
   `adopt = "<the old vhost file>.caddy"` (a file in Caddy's sites directory that serves
   **only** this target's hosts; huta refuses one that serves others).
2. **Secrets:** `sudo huta secret import <project> NAME… --from /path/to/old/.env`, or
   `sudo huta secret set <project> NAME` for each (unless the agent already sent them from its
   box: `sudo huta secret list <project>` shows them as staged).
3. **Edge:** `sudo huta edge <project> <target> --apply`, then `sudo huta approve <id>`. With `adopt` it only gets the
   certificate: the old file keeps serving and the SSL mode is left alone.
4. **Data:** stop the old app's writes (stop its service and timers), then
   `sudo huta data import <project> <target> /old/data/dir`. That creates the volume, copies the
   files in, sets ownership to the project uid and takes the first backup. Anything the old app
   writes after the import is not carried over.
5. **First release:** the agent submits; the owner approves. huta starts the new slot, checks
   `/healthz` and the smoke checks on loopback while the old site still serves, then in **one
   validated reload** installs huta's vhost and takes the old file out (a copy is kept in
   huta's edge journal, `/var/lib/huta/edge/adopted/`), sets the per-host strict SSL rule, and
   runs the public checks. If they fail, the old file goes back and the old site serves again
   (`rolled-back`).
6. **Retire the old pieces** once the release is live: the old service and timers, the old
   deploy script. Keep the old data directory until the operator is satisfied with backups.

## Requirements and limits

- The old site must already serve a certificate Cloudflare accepts in strict mode (an Origin CA
  certificate or a public one): huta sets the strict rule at the switch, and the old site must
  keep working with it if huta switches back.
- Between the data import and the switch, the old app must not write (or its writes are lost).
- After a successful first release, going back to the old setup is a manual step: the saved
  file is in `/var/lib/huta/edge/adopted/`.


---

<!-- https://huta.run/docs/dockerfile.md -->

# Dockerfile patterns

**Enforced by the host:** a non-root `USER`, `linux/amd64`, the labels
`org.opencontainers.image.revision=<sha>` and `run.huta.project=<project>`, and `GET /healthz`
returning `{"ok":true,"sha":"<full sha>"}`. `huta pack` takes care of the platform (it always
builds `--platform linux/amd64 --provenance=false`, emulated on arm64 machines) and the labels.

**What the runtime needs:** the app must work with a read-only root filesystem (only `/tmp`
writable) and without outbound network.

**Recommended patterns** (not checked): `ARG RELEASE_SHA` to stamp `/healthz` (`huta pack` passes
`--build-arg RELEASE_SHA=<full sha>`), a numeric `USER`, `LABEL` lines for the two labels so a
plain `docker build` matches, base images pinned by digest (`image:tag@sha256:...`). The
digests below are the ones huta's own example uses.

## 1. Static site (about 14 MB)

A tiny static server ([static-web-server](https://static-web-server.net/) 2.33) plus your files
plus your own HTTP rules. `/healthz` is a file stamped at build time in a busybox stage.

Layout:

```
Dockerfile
sws.toml
site/            your built files (index.html, ...)
deploy/app.toml
```

`Dockerfile`:

```dockerfile
FROM busybox:1.36.1@sha256:73aaf090f3d85aa34ee199857f03fa3a95c8ede2ffd4cc2cdb5b94e566b11662 AS stamp
ARG RELEASE_SHA=unknown
RUN mkdir /out && printf '{"ok":true,"sha":"%s"}\n' "$RELEASE_SHA" > /out/healthz

FROM joseluisq/static-web-server:2.33.0@sha256:04def7ef00cfb0dd7fb869e68a76140ce79cc607f0d5773b873c8d69d4f6fdbf
ARG RELEASE_SHA=unknown
LABEL org.opencontainers.image.revision=$RELEASE_SHA \
      run.huta.project=myapp
COPY site/ /public/
COPY --from=stamp /out/healthz /public/healthz
COPY sws.toml /etc/sws.toml
ENV SERVER_CONFIG_FILE=/etc/sws.toml
USER 20001:20001
EXPOSE 8080
```

`sws.toml`:

```toml
[general]
host = "0.0.0.0"
port = 8080
root = "/public"
log-level = "info"
compression = true
cache-control-headers = true
directory-listing = false

[advanced]

[[advanced.headers]]
source = "**"
[advanced.headers.headers]
X-Content-Type-Options = "nosniff"
Referrer-Policy = "strict-origin-when-cross-origin"

[[advanced.headers]]
source = "/healthz"
[advanced.headers.headers]
Content-Type = "application/json"
Cache-Control = "no-store"
```

`deploy/app.toml`:

```toml
schema = 1
project = "myapp"
order = ["web"]

[images.web]
dockerfile = "Dockerfile"
context = "."

[components.web]
image = "web"
kind = "http"
port = 8080
health = "/healthz"

[state]
kind = "none"
```

If your site needs a build step (a bundler, a static-site generator), add a build stage before
`stamp` and `COPY --from=build /app/dist/ /public/` instead of `COPY site/`.

## 2. Small HTTP service (Python, standard library)

The host also sets `RELEASE_SHA` in the environment at run time (same value), so reading it
from the environment is correct both locally and on the host.

`Dockerfile`:

```dockerfile
# Pin this by digest: python:3.12-slim@sha256:<digest>
FROM python:3.12-slim
ARG RELEASE_SHA=unknown
ENV RELEASE_SHA=$RELEASE_SHA \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
LABEL org.opencontainers.image.revision=$RELEASE_SHA \
      run.huta.project=myapp
WORKDIR /app
COPY app.py /app/app.py
USER 20001:20001
EXPOSE 8080
CMD ["python", "/app/app.py"]
```

`app.py`:

```python
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SHA = os.environ.get("RELEASE_SHA", "unknown")


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/healthz":
            body = json.dumps({"ok": True, "sha": SHA}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
        else:
            body = b"hello\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
```

Install dependencies in a build stage (`pip install --target` or a venv copied in); nothing can
be installed at run time.

## Advice for any image

- Report `"ok": true` only when the service can serve. huta switches traffic to the new
  release only after `/healthz` passes, within 30 s of start.
- Write only to `/tmp` (16 MB, lost on restart). There is no persistent storage in v0.
- Make application files world-readable: the container runs as the project's uid from the
  host registry, which may differ from your `USER`.
- Handle SIGTERM. After the switch the old release keeps running for the target's `drain`
  seconds (default 10), then gets SIGTERM and 10 s more before it is killed. Long requests,
  streams and websockets on the old release can be cut.
- No secrets in build args, layers or files. Secrets reach the app as environment variables at
  run time ([Runtime](runtime.md#secrets-and-environment)).
- `huta pack` builds from `git archive HEAD`, not your working tree: only committed files
  exist in the build. Generated files (a built `dist/`, `node_modules`) must be produced by a
  build stage in the Dockerfile, not copied from your disk.
- Listen on `0.0.0.0` at the port in `app.toml`. A server bound to `127.0.0.1` inside the
  container is unreachable from the host's check; the release ends `nothing-activated` with
  `never reported <sha12>`.
- Test the committed state as the host will run it: take the sha in the repo, export the
  commit with `git archive` (like `huta pack`), build from the export:

  ```sh
  sha=$(git rev-parse HEAD)
  rm -rf /tmp/myapp-export && mkdir /tmp/myapp-export
  git archive HEAD | tar -x -C /tmp/myapp-export
  cd /tmp/myapp-export
  docker build --platform linux/amd64 --build-arg RELEASE_SHA="$sha" -t myapp-test .
  docker run --rm -d --name myapp-test -p 8080:8080 --read-only --tmpfs /tmp:size=16m \
    --cap-drop ALL --security-opt no-new-privileges --user 20001:20001 myapp-test
  curl -s localhost:8080/healthz      # must print {"ok":true,"sha":"<$sha>"}
  docker rm -f myapp-test
  cd -
  ```

  To prove the app starts without outbound network, run it once more with `--network none`
  (no port is reachable then; check the logs instead).


---

<!-- https://huta.run/docs/commands.md -->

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


---

<!-- https://huta.run/docs/transports.md -->

# Transports: how a request reaches the host

A transport carries two things from dev to the host: a small JSON request and the image. Both
transports are available, use the same request format and feed the same verify → plan →
approve → run path. The dev-side commands are the same (`huta pack / submit / status / log`);
the client picks the transport from `~/.config/huta/client.toml`. Who sent a request is never
read from the request itself.

| | pull | push |
|---|---|---|
| For | a dev box on the same host (v0: an Incus container) | any dev box with ssh to the host |
| Request | a file in a shared inbox directory | over ssh, one request per connection |
| Sender known from | the configured dev container | the box's own system user `huta-<box>` (kernel peer credentials) |
| Image | the host runs `docker save` inside the dev box | dev pushes to a registry on the host; the host pulls it **by digest** |
| Dev-side setup | the operator mounts the inbox/outbox into the dev box | `install-client.sh --keygen-only`, `sudo huta enroll` on the host, `install-client.sh --settings`, `huta login` ([install.md](https://huta.run/install.md)) |
| `--no-wait` | supported | ignored (push always waits) |

## Request format and rules (both)

One JSON object, at most 16 KiB:

```json
{"v": 1, "id": "<16 hex>", "op": "submit", "project": "myapp", "target": "<target>",
 "sha": "<40 hex>", "image": "huta-build/myapp:<12 hex>"}
{"v": 1, "id": "<16 hex>", "op": "submit", ..., "digest": "sha256:<64 hex>"}   (push)
{"v": 1, "id": "<16 hex>", "op": "status", "project": "myapp", "target": "<target>"}
{"v": 1, "id": "<16 hex>", "op": "log", "release": "<8 hex>"}
{"v": 1, "id": "<16 hex>", "op": "jobs", "project": "myapp", "target": "<target>"}
{"v": 1, "id": "<16 hex>", "op": "logs", "project": "myapp", "target": "<target>",
 "since": "1h", "until": "...", "grep": "...", "tail": 500, "slot": "live",
 "release": "<8 hex>", "job": "<name>"}                  (all but project and target optional)
{"v": 1, "id": "<16 hex>", "op": "egress-log", "project": "myapp", "target": "<target>"[, "since", "until"]}
{"v": 1, "id": "<16 hex>", "op": "traffic", "project": "myapp", "target": "<target>"[, "since", "until"]}
{"v": 1, "id": "<16 hex>", "op": "crashes", "project": "myapp", "target": "<target>"[, "since"]}
{"v": 1, "id": "<16 hex>", "op": "diag", "project": "myapp", "target": "<target>", "diag": "<name>"}
{"v": 1, "id": "<16 hex>", "op": "credentials"}                                (push only)
{"v": 1, "id": "<16 hex>", "op": "client"}                                     (huta self-update)
{"v": 1, "id": "<16 hex>", "op": "secret", "project": "myapp", "name": "API_TOKEN",
 "value": "<one line, 1..8192 characters>"}              (huta secret set; staged until an approved release)
{"v": 1, "id": "<16 hex>", "op": "env", "project": "myapp", "target": "<target>", "action": "set",
 "values": {"<NAME>": "<one line>", …}[, "part": true]}   (huta env; actions: set, rm {"names": […]},
                                               discard [{"names"}], list, apply,
                                               check {"batch": {"<NAME>": <bytes> | null}})
{"v": 1, "id": "<16 hex>", "op": "snapshot", "project": "myapp", "target": "<target>",
 "snapshot": "<name>"[, "reason": "<one line, ≤200 printable>"]}   (pull only for now)
{"v": 1, "id": "<16 hex>", "op": "snapshot-list", "project": "myapp", "target": "<target>"}
{"v": 1, "id": "<16 hex>", "op": "snapshot-status", "project": "myapp", "target": "<target>",
 "snapshot_id": "<8 hex>"}
{"v": 1, "id": "<16 hex>", "op": "snapshot-rm", ...same as snapshot-status}
```

*Planned* (with push delivery of snapshots): `snapshot-get`, which answers a JSON header line
and then the file's bytes on the ssh connection.

- duplicate keys are refused; `v` must be the integer `1`; fields are exact per op (no extra,
  none missing); names and hex values must match in full;
- `digest` is required on a push submit and refused on pull;
- a `secret` value is never echoed in the answer, an event or an error; over pull it sits in the
  inbox only until the host claims the request (seconds), then the host deletes it;
- **a request id can be used only once**, across both transports. A retry needs a new id; the
  client makes a new one for every command, so just run the command again;
- every answer is `{"v": 1, "id": "<id>", "ts": <unix>, "ok": true|false, ...}`, with `id`
  `null` if the request could not be parsed. The client refuses an answer whose id is not its
  request's;
- every answer also carries `"huta": "<host revision>"`; the client uses it to keep itself at
  the host's version (see `huta self-update` in [commands](https://huta.run/docs/commands.md)).

Everything in a request is a claim; the host re-checks each one itself.

## pull

1. `huta submit` writes `<inbox>/.<id>.json.tmp`, then renames it to `<inbox>/<id>.json`.
2. On the host, a systemd path unit (`huta-intake.path`) starts `huta intake`.
3. `huta intake` treats only names `<16 hex>.json` as requests. Anything else in the inbox is
   removed (temp files once they are older than 10 minutes). It handles at most 50 requests
   per run, one at a time: each is first claimed by renaming it into a root-only work
   directory, then checked (regular file owned by the dev user, at most 16 KiB), parsed, and
   **the id inside must equal the file name**.
4. For a submit, the host runs `docker save huta-build/<project>:<sha12>` inside the dev box
   (for each image, when the project has several)
   (15-minute deadline) and checks the archive: exactly one image, plain relative entries, at
   most 20000 entries and 2 GiB logical size, no sparse files, no duplicate paths. It **strips
   every image name**, loads the image by id and names it `huta/<project>:<sha12>-<id12>`
   itself, so an archive can never overwrite another image's tag.
5. Then the checks and the plan (below), and the answer in `<outbox>/<id>.json` (writable only
   by root; answers are kept up to 7 days).

Dev-side config (paths are whatever the operator mounted; these are examples):

```toml
transport = "pull"
[pull]
inbox = "/huta/inbox"
outbox = "/huta/outbox"
```

Host-side config, in `/etc/huta/huta.toml` (the operator's part, example values):

```toml
[transport.pull]
inbox = "/srv/huta-dev/inbox"     # the same directory, seen from the host
outbox = "/srv/huta-dev/outbox"
container = "devbox"              # the dev container's name
owner_uid = 1001000               # the dev user's uid as seen on the host
owner_gid = 1001000               # its group as seen on the host; required for snapshots
# work = "/srv/huta-dev/work"     # root-only claim directory; default: next to the inbox
```

### Snapshots in the outbox

A data snapshot the owner approved (`huta snapshot` in [commands.md](commands.md)) is
delivered into the outbox:

```
<outbox>/snapshots/                                   root:<owner_gid> 0750
<outbox>/snapshots/<id>/                              root:<owner_gid> 0750
<outbox>/snapshots/<id>/<project>-<target>-<name>.tar.gz   root:<owner_gid> 0640
```

The host writes it under a temp name, renames it and checks its hash on the published file.
It deletes the host's own copy at once, and this one after the registry's `keep` (the hourly
`huta-snapshot.timer`), or sooner on `huta snapshot rm`. `huta snapshot get` copies it out of
the outbox mount. Everyone who runs as the dev user can read it.

## push

### Setup, once per dev box

Needs on the dev box: Python 3.11+, Docker, `~/.local/bin` on your `PATH`, and a registry
certificate your Docker trusts. If the host's registry has no publicly trusted TLS certificate,
your Docker daemon must list it under `insecure-registries` (or trust its CA), or `docker push`
fails.

The step-by-step, agent-guided version (with the questions to ask the human) is
[install.md](https://huta.run/install.md). In short:

1. **Get the client.** With ssh access to the host: `ssh <host> sudo huta client-bundle | tar -xz`
   gives `huta-client/` (`install-client.sh` + `src/huta`), matching the host's version.
   Otherwise use a clone of the huta repo.
2. **Make the key**, as your normal user, in that directory:

   ```sh
   ./install-client.sh --box mybox --keygen-only
   ```
   It makes `~/.ssh/id_huta_push` (for huta only) once and prints the **public** line.
3. **Enroll the box on the host** (the operator, or you with the human's explicit yes):

   ```sh
   sudo huta enroll mybox --from <this box's tailnet ip> --pubkey 'ssh-ed25519 AAAA... huta-push@mybox'
   ```
   It creates the system user `huta-<box>` in group `huta-push`, writes its key as
   `restrict,from="<ip>" <key>`, creates the box's registry login, restarts the registry for a
   few seconds, and prints one JSON line of client settings:
   `{"box": ..., "ssh": "huta-<box>@<host>", "port": ..., "registry": ..., "host_key": ...}`.
   Re-running it replaces the key. It needs `[transport.push] ssh_host` on the host.

   `--from` must be the box's **tailnet** address, exactly as `tailscale ip -4` prints it on the
   box. Never use a public-IP lookup service (ipify, ifconfig.me, an operator's own "what is my
   ip" service, and so on): the box reaches the host over the tailnet, the key is pinned to the
   address the host sees, and with a public IP every login fails with
   `Permission denied (publickey)`. To fix a box enrolled that way, enroll it again with the
   tailnet address.
4. **Install with those settings:**

   ```sh
   ./install-client.sh --box mybox --settings enroll.json
   ```
   It refuses settings made for another box, installs the client in
   `~/.local/lib/huta-client` with a launcher in `~/.local/bin/huta`, pins the host key in
   `~/.config/huta/known_hosts` (no trust-on-first-use) and writes `client.toml`.
   (By hand instead: `--ssh huta-<box>@<host> --port <port> --registry <host:port>
   --host-key "ssh-ed25519 AAAA..."`; `--ssh` must be `huta-<box>@<host>`.)
5. `huta login`. Then `huta pack` and `huta submit <target>` as usual.

To remove a box: `sudo huta revoke <box>`. It removes the key, the push permission and the
registry login first, then ends the box's sessions and removes the user; the registry restarts.

sshd needs **no per-box change**. One static drop-in covers every box:
`AllowUsers huta-*@<tailnet CIDR>` (added to the host's existing `AllowUsers` line, if it has
one) plus `Match User huta-*` (every huta-* login, whatever its groups) →
`ForceCommand /usr/local/sbin/huta-ssh` with forwarding, TTY and the rest turned off, closed
with `Match all`. Each key line also carries `command="/usr/local/sbin/huta-ssh"` and is pinned
to its box's address with `from=`. The
repo has an example: `systemd/sshd-huta-push.conf.example`.

### What happens on submit

1. The client tags the image `<registry>/huta-build/<project>:<sha12>`, runs `docker push`, and
   takes the digest the registry reports.
2. It sends the request (with `"digest"`) over ssh. Whatever command you ask ssh to run, the host
   runs `huta-ssh` as your box's user. It reads one request (at most 16 KiB, within 30 s) and
   passes it to the root service `huta push-request` over a local socket.
3. The root service learns the box from the **socket peer's uid** (the user `huta-<box>`), not
   from the request, and refuses boxes that are not enrolled (user not in `huta-push`, and not
   in the optional `boxes` list).
4. It pulls exactly `<registry>/huta-build/<project>@<digest>` from its local registry, drops
   the registry name, and names the image `huta/<project>:<sha12>-<id12>`.
5. Then the same checks and plan (the project must name the box in its `boxes`). The answer is **exactly one JSON line** on the ssh
   connection, at most 2 MiB (`huta-ssh` refuses a larger one rather than pass half of it on;
   `huta logs` answers stay under 1 MB).

Host-side config (the operator's part, example values):

```toml
[transport.push]
registry_local = "127.0.0.1:5000"               # where the host pulls from
registry_public = "registry.example.org:4882"   # what dev boxes push to
ssh_host = "host.example.org"                   # what `huta enroll` tells boxes to ssh to
ssh_port = 22                                   # default 22
registry_project = "huta-registry"              # compose project of the registry (restarted on enroll/revoke)
# boxes = ["mybox"]                             # optional, older configs only
```

A box may push when its user `huta-<box>` exists and is in the `huta-push` group (what
`huta enroll` sets up), or when it is listed in the optional `boxes`. Enrolling lets a box talk
to the host; which projects it may submit and read is each project's own `boxes` list
([contract.md](contract.md)), so after enrolling, add the box there.

## After the image is in (both transports)

The host checks the image's labels against the request (`image says X, request says Y` if the
sha differs), then the sha on `main`, CI when the target requires it, `deploy/app.toml` from
GitHub at that sha and the image (user, platform, labels), and records a plan. A refused submit
untags the image it imported. The owner is told about the plan (see
[approval.md](approval.md#notifications)).


---

<!-- https://huta.run/docs/approval.md -->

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


---

<!-- https://huta.run/docs/rules.md -->

# Rules for agents

## Releases are commits on `main`

- A release is one commit: the sha you submit must be on `main` of the GitHub repo in the host
  registry (`main` itself or an ancestor of it), checked by the host through the GitHub API
  at submit time and again at approval.
- The manifest is read from GitHub **at that sha**, at the path the host registry names
  (`app_toml`, usually `deploy/app.toml`). Local edits you did not push do not exist for the
  host. `huta pack --app` / `huta submit --app` only choose what the client reads to build;
  point them at the same file.
- `huta pack` refuses uncommitted changes to tracked files and builds from `git archive` of
  `HEAD`, so the image contains only what is committed. Build the commit you submit.
- If the target has `require_ci = true` (the default), the newest run of the GitHub Actions
  workflow whose top-level `name:` is `ci`, for that sha on a `push` to `main`, must be
  completed with `success` (minimal workflow in [start.md](start.md)).

## The server listens on `0.0.0.0`

- Your process must listen on `0.0.0.0` at the `port` in `app.toml`. Bound to `127.0.0.1`
  inside the container, it never answers the host's health check, and the release ends
  `nothing-activated` with `never reported <sha12>`.

## Never put secrets in the repo or the image

- Not in source, `app.toml`, Dockerfiles, build args, image layers, commit messages, logs or
  messages to the human. Refer to a secret by its name.
- A secret your app needs at run time is listed by name in the host registry (the operator
  adds names) and arrives as an environment variable
  ([Runtime](runtime.md#secrets-and-environment)). Its value is set either by the owner on
  the host (`sudo huta secret set <project> <NAME>`) or from your box with
  `huta secret set <project> <NAME>` (stdin) / `huta secret import … --from <file>`: the host
  stages it, and it goes live only with a release the owner approves. A variable only one
  target's web container needs can also be set without the operator: `huta env set|import`
  (staged the same way; see [commands](commands.md)). Never put a value on a command line, in
  chat or in a message to the human; give the human names only.

## You ask, the host decides

- Never write compose files, web-server config, systemd units or host registry files for the
  host. The host generates them from `app.toml` plus its own registry.
- You may write the registry *request* (the exact file) for the operator to review and
  install. See [contract.md](contract.md).
- Do not ask for a shell, Docker access or a general ssh login on the production host. The push
  transport's ssh key runs one forced command that only accepts huta requests; that is all
  you need.

## Only the owner approves

- Every release waits for the owner: the **✅ Deploy** button on the release's message in
  the configured Telegram topic, or `sudo huta approve <release>` on the host. Both run the same checks.
  Every data snapshot waits for the owner too (**✅ Send**).
- Never try to press, forward, copy or relay a huta button, never post a lookalike button,
  and never ask the human to forward the approval message to you or elsewhere. The button
  strings are single-use secrets; only the owner's own press, on huta's own message in the
  configured chat, counts.
- Never write to the host's press socket or try to call `huta approve` yourself.

## Scheduled jobs

`[[jobs]]` in `app.toml` ([Contract](contract.md#jobs), [Runtime](runtime.md#jobs)):

- a job runs in the project's own image (the live release's), as the project's uid, with its
  limits, env, data and egress, never as root; never from host cron, a crontab in a container,
  or a scheduler loop inside a long-running container;
- `schedule` (systemd `OnCalendar` syntax) is required; `timeout` defaults to 10 minutes;
- minimum interval 5 minutes (huta refuses a schedule that fires more often); anything more
  frequent is the web process's own work;
- `after_release = true` runs a job once more after each release goes live; dev has no way to
  run a job on demand (ask the owner for `huta job run`);
- adding or removing a job, or changing its schedule, timeout or command, is an infra change
  and needs approval; changing only the image does not.

## Debug access to prod

**Available now**, each only for projects the host grants your box (`boxes`), read-only,
size-capped and recorded on the host (see [commands.md](commands.md)):

- `huta status <project> <target>`: the target's last 10 releases, then its containers now
  (per slot: release, state, restarts, last exit, OOM kill; memory, pids and cpu against the
  limits with the kernel's event counters; a health request now; data use (blocks and inodes,
  ⚠️ at the warn level), last backup and ship; open egress connections);
- `huta log <release>`: its last 50 events (a slot that failed to start: its exit code, OOM
  kill and restarts as `slot-state`);
- `huta jobs <project> <target>`: the live release's jobs, next runs and recent outcomes;
- `huta logs <project> <target> [--since 1h] [--grep text] [--slot live] [--release id]`: the
  target's container output, redacted by the host, kept 7 days by default, including a slot
  that never became healthy. A job's output too (`--job`) where the host allows it.

- `huta egress-log <project> <target>`: what the egress proxy refused, per minute;
- `huta traffic <project> <target>`: requests per minute by status class, and each 5xx;
- `huta crashes <project> <target>`: the target's Bugsink issues with stack traces;
- `huta diag <project> <target> <name>`: a `[[diag]]` from `app.toml`, run from the live image
  without network or secrets, against the last backup copy, read-only;
- `huta data du <project> <target> [DIR]`: what fills the data volume, directory sizes and file
  counts; `huta data ls` lists one directory's files where the operator set `browse = "files"`
  ([A full data volume](data.md)). Read-only, walked as the app's user;
- `huta data rm|prune <project> <target> …`: frees room. Inside the `cleanable` directories
  the live release's `app.toml` declares (the owner approved them with that release), where the
  operator allows it (`data.maint`), at once: removed as the app's user, inside the volume; the
  owner gets a `🧹` notice. Anywhere else (`data.rm`), as a plan the owner approves with one
  tap: the site stops briefly, the files are copied aside, then deleted, and the operator can
  undo it for 7 days (`huta data runs` follows it). Run it with `--dry-run` first. Prefer
  `cleanable` for anything the app makes again;
- `huta maint <project> <target> [name]`: lists the live release's `[[maint]]`, or runs one on
  the live data volume, where the operator allows it (`data.maint`): no tap, since the owner
  approved the command with the release, but the site stops while it runs, a copy is pinned
  first (the operator can undo it for 7 days), and it has no network and no secrets. Its output
  reaches you only where the operator set `data.output = true`. Use it for shrinking that needs
  the app's logic (compress, `VACUUM`), not for reading data: print counts, not records. A run
  cut off at its timeout leaves the site **stopped** for the owner: keep maint commands short,
  idempotent and safe to kill;
- `huta data grow <project> <target> <size>`: asks the owner to grow the data volume (one tap,
  grown online, never shrunk), where the operator allows it (`data.grow`, up to
  `data.grow_max`), only while the host disk keeps its reserve. Ask for real growth only, after
  `huta data du` showed it isn't leftovers, and tell the owner why and how fast it grows;
- for a service of the project that huta doesn't run (the registry's `[legacy.<name>]`):
  `huta logs` and `huta crashes` with that name;
- `huta snapshot request|list|status|get|rm`: a sanitized copy of the target's data, sent only
  after the owner approves it ([below](#data-snapshots)).

You never get a shell, Docker access or the data directory (`du` and `ls` show sizes and
names, never contents; `rm` and `prune` remove at once only in `cleanable` directories, and
anywhere else only after the owner's tap, with a copy aside first; `huta maint` runs only the
commands a release the owner approved declares). Raw data export exists on the
host only: the owner runs `sudo huta data export` and decides what to hand over.

## Data snapshots

`huta snapshot request <project> <target> <name>` asks for a copy of the target's data made
by the repo's own `[[snapshot]]` command ([commands.md](commands.md),
[contract.md](contract.md#snapshot)). The owner approves each file, every time. Delivery works
over pull; over push it is *planned*, and Postgres targets are *planned* too.

- Write the sanitize command so it removes or replaces personal data. huta doesn't know what
  personal data is, never inspects the content and never calls a snapshot anonymous.
  "Sanitized" means only that your command ran and the host's checks passed.
- For SQLite: the backup copy is read-only, so copy the database (and its `-wal` file) to
  `/tmp`, sanitize that copy, then write the result as a new file with
  `VACUUM INTO '/snapshot/db.sqlite'`. Never delete rows in a copied file and ship that file:
  deleted rows stay in its free pages.
- Ask only for what you need, with an honest `--reason`. Never try to get data out another way
  (printing it, putting it in file names, encoding a secret into the output).
- Treat the delivered file as production data: everyone who runs as the dev user can read it,
  also agents working on other projects. Delete your copies when you are done.

What huta promises: the command ran on a backup copy, without network or secrets; the bytes
the owner approved are the bytes delivered; no known secret value (in the forms huta redacts)
and no canary appears in the uncompressed output; only the box that asked got it; the host's
copies are removed after `keep`; every step is recorded (who, what, size, hash, never
content).

What it can't promise: that personal data was removed (your command's job); that a secret
that is short (under 8 characters), hex, UTF-16, SQL- or bytea-escaped, split, transformed,
or inside compressed, encrypted or re-encoded content was caught; secrets whose retired files
were already deleted; bytes left in SQLite free pages; what happens to the file on the box.

## What "needs a human" means

Ask the human, and stop, when:

- the release outcome is `needs-human` (give the release id and `huta log <release>`);
- the outcome is `nothing-activated` on a first deploy: the site still answers 503
  `not released yet`, so nothing is serving;
- the project needs a host registry entry or a change to one;
- the project needs something the host registry doesn't grant yet (a secret, a data volume,
  an egress entry, an upstream): write the exact request for the operator;
- the project needs anything huta refuses: preflight checks, plain-HTTP egress, a data
  volume and a database together;
- a one-writer release ended `needs-human` after its switch: the human decides whether to roll
  back (`huta rollback`), because the data was already written by the new release;
- a DNS record or certificate is missing (`huta edge` is the operator's step);
- a plan expired or was superseded more than once (something is changing prod in between);
- the data volume needs more than `huta data grow` may ask for (`data.grow_max`, the host
  disk's room), or a grow plan ended `failed`: give the owner the `du` figures and the size you
  need;
- a `huta maint` run ended `needs-human`: the site is stopped. Tell the owner what the command
  does and how far it got, and whether keeping its work (`huta start`) is safe or the copy
  should go back (`huta data undo <id>`). Don't run maint again meanwhile.

Do not work around a refusal by changing what the check looks at. Fix the cause.


---

<!-- https://huta.run/docs/faq.md -->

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
