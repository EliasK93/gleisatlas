# The own server

## 1 Overview

The site moves from Azure to one small rented server at Hetzner (an Arm machine in Falkenstein, Germany) under `gleisatlas.de`. Azure serves it until the switch-over (§5), so this document describes the target and the code that exists for it. Docker runs the API and the jobs from the image CI builds, Caddy serves the web app and proxies the API under `/api` with automatic HTTPS, and systemd timers run the collector, the nightly data update and a site check. The server updates its own data, so no manual upload from a PC is needed. The price is fixed per month, so there is no usage-based bill.

The Azure deployment ([deployment.md](deployment.md)) stays as the reference until its teardown (§4, "The end of Azure"). The code for both is in the repository: `server/` holds the server's files, `scripts/server.py` deploys, rolls back and fills the data, `scripts/load_test.py` measures the planner under load.

## 2 Spec

- One server: Hetzner Cloud CAX11 (arm64, 2 vCPU, 4 GB RAM, 40 GB disk), Falkenstein, Ubuntu 24.04, with IPv4 and IPv6 and a Cloud Firewall that lets in only SSH (22), HTTP (80), HTTPS (443) and ICMP.
- The site is `https://gleisatlas.de`. `www.gleisatlas.de` redirects to it with a 308. The API is on the same origin under `/api`, so no CORS is needed.
- Docker Engine runs four services from one compose project `gleisatlas`: the long-lived `api` and `caddy`, and the jobs `collector` and `update`, started on demand. The API image is CI's public image on GHCR (`ghcr.io/eliask93/gleisatlas-api:<full commit sha>`), built for amd64 and arm64.
- Three systemd timers run the jobs through `job.sh`: the collector every 15 minutes, the nightly update at 03:30 Europe/Berlin, the site check every 5 minutes. A lock keeps the nightly update alone.
- The nightly update runs `pipeline.update` (raw days, combine, the planner's GTFS step), then restarts the API so it has fresh caches and warms up. A failed update still runs `pipeline.gtfs` alone, and the run counts as failed.
- A failed GTFS quality check keeps the previous plan tables, so a broken feed does not go live.
- Monitoring is healthchecks.io (free plan): one check each for the collector, the nightly job and the site. A missing ping alerts as well, so a dead server is noticed.
- A release is an image sha plus a site folder. `scripts/server.py rollback` switches both to the previous release. The data is not part of a release.
- The data update stays within 1.5 GB of memory, so it runs next to the API on 4 GB ([pipeline.md](pipeline.md) §5 and §6).
- No access log with visitor IPs anywhere (§3).
- Everything on the server can be rebuilt from the repository, the public dataset and the operator's PC (§4, "Recovery"). There are no paid backups.
- The server's address, user and key are never in the repository: `scripts/server.py` reads them from the environment or asks.

## 3 Decisions

- **One server with Docker, Caddy and systemd timers, not Kubernetes or a managed platform.** Reason: one small machine runs everything, the price is fixed, and the setup is a few files the operator can read in one sitting.
- **Hetzner CAX11 (Arm), with the CAX21 as the way up.** Reason: the x86 lines (CX, CPX) were sold out when the server was ordered, the CAX line was available, and the image is built for both architectures, so nothing in the code depends on the CPU. The CAX21 (4 vCPU, 8 GB) is a rescale away (§4, "Rescale to the CAX21 (more memory)") and keeps IP, data and setup. Going to x86 later is a new server (§4, "Move to another server").
- **4 GB is enough only because the update peaks at 1.5 GB and the API is capped.** Reason: the API alone needs 1.1 to 1.2 GB warm, and ten planner searches at once took it to 2.4 GB. Two searches at once cost the same throughput as ten and keep the peak near 1.6 GB, so `/verbindungen` and `/umstiegszeit` run at most two at a time and the others wait (`MAX_SEARCHES` in `backend/main.py`). A search that waits more than 20 s for a slot (`SEARCH_WAIT`) gets a 503. Reason: a waiting search holds one of FastAPI's worker threads, so a long queue would stall every other page and the site check.
- **Hard container limits and a swap file.** Reason: a container over its limit is stopped and restarted alone (`mem_limit` equals `memswap_limit`, so it never swaps), instead of pushing the API into swap. The host's 2 GB swap file is only a safety net, with `vm.swappiness=10`.
- **The API is restarted before the nightly update and warmed up only after it.** Reason: a restart frees its memory for the update, and the warm-up fills the caches once the update is done (a visitor's request during the update starts it earlier, §8).
- **The domain `gleisatlas.de` with the API under `/api`, built with `VITE_API_URL=/api`.** Reason: one origin means no CORS, a simple CSP (`connect-src 'self' https://tiles.openfreemap.org`) and no second certificate.
- **Caddy with automatic HTTPS and the Caddyfile from the release.** Reason: certificates need no work, and a rollback switches the config together with the site. HTTP/3 is off (`protocols h1 h2`) because the firewall opens 443 for TCP only. Caddy runs pinned by image digest.
- **No access log, and the web server stores no IP address.** Reason: the privacy page says so ([frontend/src/LegalPages.tsx](../frontend/src/LegalPages.tsx) and the catalogs), and the simplest way to keep that promise is to log nothing. No site in the Caddyfile has a `log` directive. What remains (errors, certificate messages) goes through a filter that deletes `remote_ip`, `client_ip` and the forwarding headers. Docker's log driver is `journald`, so journald's 30-day limit holds for every container log, which is the period the privacy page names. The application itself logs no IP (uvicorn runs with `--no-access-log`).
- **Jobs are systemd timers that run the API image with `docker compose run --rm`.** Reason: the same image carries `pipeline/`, systemd handles timing, logs and timeouts, and no extra scheduler is needed. The units are not part of a release (§4, "Setup (once)").
- **One lock file, shared and exclusive.** Reason: the nightly update takes it exclusively and waits up to 15 minutes for a running collector. The collector and the API part of the site check take it shared, so the site check at minute 0 never makes the collector skip.
- **A collector run skipped because the nightly job holds the lock pings success.** Reason: a nightly run longer than the check's 45-minute grace would otherwise raise a false "collector down" alert every night.
- **A failed GTFS check keeps the previous plan tables** (`update_gtfs` in `pipeline/gtfs.py` writes them only when both shares pass, or when none exist yet). Reason: as on the Azure job, so a broken feed does not reach the live planner. On the PC and the server alike, `pipeline.update` still finishes the rest and exits 1.
- **Disk rule.** After a successful nightly run the monthly source files in `data/raw/` are deleted, because each month is processed once. Docker keeps the last three images, the server the last three releases, journald 30 days (`MaxRetentionSec=30day`, files rotated daily with `MaxFileSec=1day` because journald deletes only whole files, so the oldest entry is at most about 31 days old; at most 1 GB). The site check fails when the disk is 80 % full or more. Reason: 40 GB must last years, and `raw/` is the only part that is never read again.
- **No paid backups.** Reason: everything can be rebuilt (§4, "Recovery"). The data comes from piebro's dataset or the PC's `data/`, the configuration from `server/`, certificates from Caddy, the collector days from the raw days within a day or two. The operator keeps the DB key outside the server and never rotates or deletes it. The PC's `data/`, `raw/` included, is the archive if the dataset goes away.
- **Monitoring by healthchecks.io's free plan.** Reason: the missing ping alerts as well as the failing one, which a monitor on the server itself could not do. The ping URLs are in the env file.
- **Secrets in one env file, mode 600.** `DB_CLIENT_ID`, `DB_API_KEY` and the three `HC_*` ping URLs. The operator types them on the server. Reason: one place to protect, never in the repository or the compose file. Only the `collector` service reads the file, and it therefore also sees the `HC_*` values, which is fine.
- **Security.** SSH by key only, no root login, a sudo user `gleisatlas` with a sudo password (needed for `sudo`). unattended-upgrades installs Ubuntu's security updates and reboots at 05:30 when needed. Docker's packages are not in that origin and are updated by hand (§4, "Updates"). Reason: the smallest surface for a public machine.
- **The CSP keeps the Azure wildcard in `staticwebapp.config.json` until the teardown.** `scripts/server.py deploy` writes `headers.caddy` from that file and narrows the wildcard out, so one file stays the source.
- **The server data is sent as an allow-list.** `scripts/server.py data` sends the top-level files of `data/` plus `months/`, `days/` and `live/`, never `raw/`, `gtfs/` or the private folders, and no temporary files. Reason: a new folder in `data/` (private notes, `raw/`, `gtfs/`) never reaches the server by accident.
- **The load test and its scale rules are fixed in advance (§5).** Reason: the decision to rescale should not depend on how the numbers feel.

## 4 Architecture and data keys

### Layout on the server

```
/srv/gleisatlas/
  env                 mode 600, owner gleisatlas: DB_CLIENT_ID, DB_API_KEY, HC_COLLECTOR, HC_NIGHTLY, HC_SITE
  data/               owner gleisatlas; the API reads it (read-only), the jobs write it
  lock                the lock file of job.sh
  releases/<sha>/     site/, compose.yaml, Caddyfile, headers.caddy, job.sh, .env (IMAGE, TAG, APP_UID, APP_GID)
  current, previous   symlinks to releases/<sha>
```

- A deploy keeps the last three releases (the targets of `current` and `previous` are never removed) and removes the API image tags without a release folder.
- The units are in `/etc/systemd/system/` (copied by `setup.sh`). `job.sh` runs from `current`, so a rollback also switches the job script.
- Containers run as the uid and gid of the owner of `/srv/gleisatlas` (read by the deploy with `stat`, so always the data owner `gleisatlas`) with `HOME=/tmp`, so the files in `data/` need no `sudo`. Caddy runs as root inside its container.

### Services and limits

| Service | Image and start | Memory limit | Notes |
|---|---|---|---|
| `api` | the GHCR image at `TAG`, `127.0.0.1:8000` | 1800m, no swap | `POLARS_MAX_THREADS=2`, `WARM_UP=1`, `CORS_ORIGINS=https://gleisatlas.de`, data read-only, `restart: unless-stopped` |
| `caddy` | `caddy:2.11.9` by digest, ports 80 and 443 | 256m | the release's Caddyfile, `releases/` read-only, a volume for the certificates |
| `collector` | the same image, profile `jobs`, `python -m pipeline.live` | 1500m, no swap | gets `/srv/gleisatlas/env`, data read-write |
| `update` | the same image, profile `jobs`, `python -m pipeline.update` | 1500m, no swap | no env file, data read-write, `_RJEM_MALLOC_CONF=dirty_decay_ms:0,muzzy_decay_ms:0` so Polars' jemalloc hands freed memory back between raw days |

- The jobs run only through `docker compose run --rm`, never through `up`.
- The API's warm-up starts on the first request when `WARM_UP=1` is set (on Azure it starts with `DATA_URL`). The first request is the one `job.sh` and the deploy script send to `/datenstand`.
- The compose file in a release is `server/compose.yaml`; its `.env` is written by the deploy.

### Caddy

- `gleisatlas.de`: security headers from `headers.caddy`, `encode zstd gzip`, `/api/*` to `api:8000` with the prefix stripped and `lb_try_duration 30s` (a request waits over an API restart instead of getting a 502), everything else from the release's `site/` with the single-page app fallback to `index.html`. Files under `/assets/*` get a one-year `immutable` cache header, only when the file exists, so a 404 is not cached. Everything else (`index.html`, the routes, the icons, a 404) gets `Cache-Control: no-cache`, so a browser revalidates it and never keeps an old `index.html` that points at assets the new release no longer has.
- `www.gleisatlas.de`: 308 to `https://gleisatlas.de` with the path and query kept.
- `headers.caddy` is generated by `scripts/server.py deploy` from `frontend/public/staticwebapp.config.json` (`globalHeaders`), with `connect-src` narrowed to `'self' https://tiles.openfreemap.org`.
- No access log (§3). The headers apply to the API paths too.

### The jobs and the lock

`job.sh collector|nightly|sitecheck` runs from the timers (`/bin/bash /srv/gleisatlas/current/job.sh ...`, as `gleisatlas`). It loads the env file and pings healthchecks.io with `/start`, then the bare URL on success or `/fail`. An empty URL means no ping, and a failed ping only prints to stderr.

| Job | Timer | What it does |
|---|---|---|
| `collector` | every 15 minutes (`*:0/15`) | takes the lock shared with `-n`: when the nightly job holds it, the run is skipped with a success ping (a long nightly run would otherwise raise a false alert). Otherwise `docker compose run --rm collector`. Timeout 14 minutes |
| `nightly` | 03:30 Europe/Berlin | takes the lock exclusively and waits up to 15 minutes. Restarts the API, runs the update. On success it deletes `data/raw/`. On failure it runs `pipeline.gtfs` alone and the run still fails. Then it restarts the API and calls `/datenstand` on it, which starts the warm-up. Timeout 3 hours |
| `sitecheck` | every 5 minutes | the site answers 200. With the shared lock taken it also reads `/api/datenstand` and fails when the last data day is more than 3 days old (the API part is skipped while the nightly job runs). Fails when the disk of `/srv/gleisatlas` is 80 % full or more |

- All timers are `Persistent=false`, so a missed run is not replayed after a reboot.
- A unit has `ConditionPathExists=` on `current/job.sh`, so the timers skip cleanly until the first deploy. The services `Want` and start after `docker.service`, so a Docker restart does not stop a running job.
- The site check calls the public name `gleisatlas.de`, so it needs DNS pointing at the server (§4, "DNS and the first nightly run").

### Monitoring

healthchecks.io, free plan, three checks:

| Check | Period | Grace |
|---|---|---|
| collector | 15 minutes | 45 minutes |
| nightly | daily | 6 hours |
| site | 5 minutes | 15 minutes |

The alerts go to the operator's e-mail. The ping URLs are in the env file and never in the repository.

### Secrets

- `/srv/gleisatlas/env` is the only place for the DB key and the ping URLs. The format is `KEY=value` per line, with no quotes, no spaces and none of `$`, `&`, `;` or `#`, because `job.sh` sources the file in bash and compose reads it with its own rules.
- The operator edits it with `nano` on the server (as `gleisatlas`, no `sudo`), so the values appear nowhere else. They are not typed into a chat, a ticket or the repository.
- The DB client ID and key belong to the DB API Marketplace application. They are never rotated or deleted, since DB offers no new Timetables subscriptions.

### The memory budget

Of the 3.7 GB usable on the CAX11:

| Part | Budget |
|---|---|
| system, Docker, Caddy and logs | about 0.45 GB |
| API with every page warm | 1.1 to 1.6 GB (limit 1.8 GB) |
| collector | about 0.2 GB |
| nightly update | at most 1.5 GB (limit 1.5 GB), with the API restarted before it and not yet warm. Measured in a container with that limit: 1.26 GB for a nightly run, 1.02 GB for a month rebuild, 1.32 GB for a long catch-up |

The rows do not all peak together: during the update the API is cold (a small share of its warm size) and the collector is skipped under the lock, so the largest sum is the system, a cold API and the update.

The 2 GB swap file is a safety net, not a budget. A container over its limit is stopped and restarted alone.

### Setup (once)

Prerequisites, each by the operator (an account or a payment, so not scripted):

1. An SSH key on the PC. **Cost:** none. `ssh-keygen -t ed25519 -f ~/.ssh/gleisatlas -C gleisatlas`.
2. The Hetzner account with the data processing agreement concluded.
3. The server, with the settings in §2, the Cloud Firewall `gleisatlas` attached, the SSH key added and backups off. **Cost:** billed hourly from creation until the server is deleted in the Hetzner Console. Powering it off does not stop the bill.
4. The domain `gleisatlas.de` registered at INWX, with its nameservers moved to Cloudflare (Free plan), which is the DNS host. **Cost:** INWX's yearly fee, until the domain is cancelled; Cloudflare's Free plan costs nothing. Cloudflare Email Routing forwards mail to the contact address of the Impressum, and the forwarding is tested. The MX, SPF and DKIM records Email Routing creates stay as they are. Cloudflare's data processing addendum covers the forwarding (Cloudflare, Inc. as processor, the privacy page's Kontakt section).
5. The healthchecks.io account with the three checks of the Monitoring table.
6. The Impressum values in `frontend/.env.production.local` or the environment: `deploy` requires `VITE_IMPRESSUM_EMAIL`; until `VITE_IMPRESSUM_NAME`, `_STREET` and `_CITY` are set, the page shows only its Kontakt (the e-mail) and Datenschutz sections.
7. Two entries in `~/.ssh/config` on the PC keep the address out of every command. `<IPv4>` is the server's address.

```
Host gleisatlas-root
    HostName <IPv4>
    User root
    IdentityFile ~/.ssh/gleisatlas
Host gleisatlas
    HostName <IPv4>
    User gleisatlas
    IdentityFile ~/.ssh/gleisatlas
```

Check, on the PC: `ssh gleisatlas-root true` logs in without a password.

Then the setup. `setup.sh` is safe to run again.

```sh
# on the PC: copy the server folder to root's home (remove an old copy first, since scp -r would nest into it)
ssh gleisatlas-root rm -rf /root/gleisatlas-setup
scp -r server gleisatlas-root:/root/gleisatlas-setup
# on the PC: run the setup on the server; -t is needed for the password and the "yes" prompt
ssh -t gleisatlas-root bash /root/gleisatlas-setup/setup.sh
```

The script sets the time zone to Europe/Berlin, installs Docker Engine and the compose plugin from Docker's apt repository (the repository key's fingerprint is checked), creates the user `gleisatlas` with root's key in the `sudo` and `docker` groups, asks for that user's sudo password, creates a 2 GB swap file, turns on unattended-upgrades with a reboot at 05:30, limits the journal to 30 days (daily files) and 1 GB, creates `/srv/gleisatlas` with an empty env file, and installs and enables the three timers. Last it hardens SSH (keys only, no root login), but only after it asks to test the login and `sudo` in a second window:

```sh
# on the PC, in a second window: this must log in without a password
ssh gleisatlas true
# on the PC, in the same second window: the sudo password must work, since root is out of reach afterwards
ssh -t gleisatlas sudo -v
```

Then type `yes` in the first window. A later change to a unit or to `setup.sh` means copying the folder again and running it with `sudo` (root login is off by then):

```sh
# on the PC: replace the copy on the server (scp -r would nest the folder into an existing one)
ssh gleisatlas rm -rf gleisatlas-setup
scp -r server gleisatlas:gleisatlas-setup
ssh -t gleisatlas sudo bash gleisatlas-setup/setup.sh
```

### The env file

```sh
# on the PC: opens the env file on the server in nano; type the five values there
ssh -t gleisatlas nano /srv/gleisatlas/env
```

The file belongs to `gleisatlas` with mode 600, so no `sudo` is needed (`sudo` editors refuse a file in a folder its user can write). Check on the server: `stat -c %a /srv/gleisatlas/env` shows `600`.

Keep `HC_SITE` empty until DNS points at the server (the site check calls `gleisatlas.de` and would fail every 5 minutes until DNS is there, which is only noise in the journal and in `systemctl --failed`). The other values can be set at once.

### First data fill

Run it before the first deploy, or with the API stopped: it overwrites files in place, so a running API could read a half-written file. A new server is always filled this way, never by a first `pipeline.update` on the server: building everything from scratch took 129 minutes and reached 1.52 GB, at the edge of the job's limit.

```sh
# on the PC, from the repository root: sends data/ without raw/ (about 4 GB), after printing the file count and size
uv run python scripts/server.py data
```

The script asks for the server's address unless `GLEISATLAS_HOST` is set. `GLEISATLAS_USER` (default `gleisatlas`) and `GLEISATLAS_SSH_KEY` (default `~/.ssh/gleisatlas`) are optional. It does not send `gtfs/`, so the first nightly run downloads the timetable feeds again.

While the Azure collector still runs, carry its days over, so the collector days and today do not start from nothing. `<blob-url>` is the Azure storage container's public URL of the data files, that is `DATA_URL` ([deployment.md](deployment.md) §4) without its trailing slash, `<yesterday>` and `<today>` are the days to carry over:

```sh
# on the server: the collector's days and its state of yesterday and today
cd /srv/gleisatlas/data
for f in large.parquet live_tage.parquet heute.parquet; do curl -fsS -o "$f" "<blob-url>/$f"; done
for d in <yesterday> <today>; do
  mkdir -p "live/$d"
  for n in plan.parquet fchg.parquet slices.parquet runs.parquet FINAL; do
    curl -fsS -o "live/$d/$n" "<blob-url>/live/$d/$n" || true
  done
done
```

A missing file (a 404) is fine for a day or marker that does not exist yet. The state file names are `STATE` in `pipeline/live.py`.

### Deploy

It needs HEAD pushed, the CI job `image` green for it (the image must have an arm64 manifest on GHCR), a clean working tree and the Impressum e-mail. Product owner only.

```sh
# on the PC, from the repository root
uv run python scripts/server.py deploy
```

The deploy checks the tree and the image, builds the frontend with `VITE_API_URL=/api`, writes `headers.caddy`, uploads the release over SSH, switches `current`, runs `docker compose pull` and `up -d`, waits up to 3 minutes for the API on the server, and keeps the last three releases and images. Deploying a commit that is already on the server drops the new upload and only runs `up -d`. `GLEISATLAS_USER` must be a plain user name (`[a-z_][a-z0-9_-]*`). Before DNS points at the server, Caddy has no certificate, so only HTTP can be checked, and it answers with a 308 to https:

```sh
# on the PC
curl -I --resolve gleisatlas.de:80:<IPv4> http://gleisatlas.de/   # curl.exe in Windows PowerShell
```

### DNS and the first nightly run

1. At Cloudflare: A and AAAA records for `gleisatlas.de` and `www.gleisatlas.de` to the server, TTL 300, each set to "DNS only" (grey cloud). Caddy fetches the certificates itself, and the site's traffic does not pass through Cloudflare. The MX, SPF and DKIM records of Email Routing are left alone.
2. Caddy gets the certificates on the first HTTPS request. Check `curl -I https://gleisatlas.de` (CSP and HSTS) and `curl -I https://www.gleisatlas.de` (308); in Windows PowerShell write `curl.exe`.
3. Set `HC_SITE` in the env file.
4. Both collectors (Azure and the server) run for a while on the same DB key: about 22 requests a minute together, under the 60 of the plan.
5. Start the first nightly run by hand and watch it (§4, "Useful commands"), then run the load test (§5).

### Rollback

```sh
# on the PC: switches current and previous and starts them; run it again to go back
uv run python scripts/server.py rollback
```

It refuses when there is no previous release. The data stays as it is.

### Updates

- Ubuntu's security updates install themselves.
- Docker Engine and the compose plugin come from Docker's apt repository, which unattended-upgrades does not cover. Once a month, on the server: `sudo apt update && sudo apt upgrade`, then check that the three timers are listed and the site answers.
- The Caddy image is pinned by digest. A new version is a change of the digest in `server/compose.yaml`, deployed like any other change.

### Rescale to the CAX21 (more memory)

When a scale rule in §5 asks for it. This keeps IP, data and setup, and takes 2 to 5 minutes. It needs CAX21 stock at that moment and works only within the Arm line.

1. In the Hetzner Console: power off the server, choose Rescale, pick the CAX21, select "CPU and RAM only" (this keeps the 40 GB disk, so the server can go back), and power on. **Cost:** the CAX21's higher price from then on. To stop it, rescale back to the CAX11 (possible because the disk stayed).
2. On the PC: raise `mem_limit` and `memswap_limit` of `api`, `collector` and `update` in `server/compose.yaml` (and `POLARS_MAX_THREADS` to 4) to values that leave at least 1 GB for the system and Caddy, commit, push, wait for the CI image, then `uv run python scripts/server.py deploy`.
3. If the planner is the bottleneck, add a second uvicorn worker in the image's command. That costs about 1.2 GB more, and the caches and the search cap become per process.

### Move to another server (for example x86)

A rescale cannot change the architecture, so this is a new server. About an hour of work and a few minutes down.

1. In the Hetzner Console: create the new server. **Cost:** the new server is billed from creation, in parallel with the old one until it is deleted.
2. On the PC: run the setup and fill the env file on the new server (§4, "Setup (once)" and "The env file").
3. Copy `data/` from the old to the new server (`rsync` over SSH from one to the other, or `uv run python scripts/server.py data` from the PC).
4. `uv run python scripts/server.py deploy` against the new address. The image is built for both architectures, so no code changes.
5. Power both servers off, move the Primary IPs (IPv4 and IPv6) to the new server, and power it on. DNS stays as it is.
6. Check the site, then delete the old server in the Hetzner Console. **Cost:** the old server is billed until it is deleted.

### Recovery

If the server is lost: create a new server (the steps of "Move to another server" without the copy from the old one), then:

1. Setup and the env file (the DB key is kept outside the server by the operator).
2. `uv run python scripts/server.py data` from the PC, or `uv run python -m pipeline.update` on the PC first if its `data/` is old.
3. `uv run python scripts/server.py deploy`.
4. DNS, if the IP changed (a Primary IP kept from the lost server avoids that).

The site is down for an hour or two. The collector's days between the loss and the recovery are covered by the raw days after a day or two.

### Manual snapshot

Before a risky change (for example an Ubuntu release upgrade): in the Hetzner Console, take a snapshot of the server. **Cost:** a snapshot is billed per GB and month until it is deleted in the Console. Delete it once the change has worked.

### Useful commands

```sh
# on the server
systemctl list-timers 'gleisatlas-*'
sudo journalctl -u gleisatlas-nightly -n 100
sudo journalctl CONTAINER_NAME=gleisatlas-api-1 -n 100
sudo systemctl start --no-block gleisatlas-nightly   # a manual nightly run
docker stats
free -m
```

### The end of Azure

When the site has been checked on the server and the nights have run (the overlap in §5), the operator tears Azure down. **Cost:** billing on Azure stops with it.

```sh
# on the PC, product owner only
uv run python scripts/azure.py teardown
```

Then: remove the Azure wildcard from `frontend/public/staticwebapp.config.json`, check what `CSP_WILDCARD` and `narrow_csp` in `scripts/azure.py` and their use in `scripts/server.py` still do, and mark [deployment.md](deployment.md) as torn down.

## 5 Milestones

- [x] Data update within 1.5 GB of memory ([pipeline.md](pipeline.md) §5 and §6). It also gives the image the `pipeline` dependency group in the `Dockerfile`, which the nightly job needs (`pipeline/raw.py` imports `huggingface_hub`). Re-check: the figures of the container runs with `--memory 1500m --memory-swap 1500m` in `docs/pipeline.md`; `docker run --rm <image> python -c 'import huggingface_hub'`; `uv run python scripts/gate.py`.
- [x] A failed GTFS quality check keeps the previous plan tables (`update_gtfs` in `pipeline/gtfs.py` writes them only when both shares pass, or when none exist yet). Re-check: `uv run pytest -q tests/pipeline/test_update.py -k keeps_the_previous_plan_tables` (`test_a_share_below_its_threshold_exits_non_zero_and_keeps_the_previous_plan_tables`); a run on a copy of the real data with `MAPPED_MIN` above 100 printed `gtfs: check failed, the plan tables stay as they were` and left the three files byte for byte as they were.
- [x] The planner's search cap and the warm-up without `DATA_URL`. Re-check: `uv run pytest -q tests/api/test_planner_cap.py tests/api/test_warmup.py`, in particular `test_at_most_two_planner_searches_run_at_once_and_the_others_wait` and `test_warm_up_1_starts_the_warm_up_without_a_data_url`.
- [x] The server's files, the deploy script and the load test script. Re-check: `uv run pytest -q tests/scripts/test_server.py tests/scripts/test_load_test.py`; `uv run python scripts/server.py --help`. The shell and unit files were checked in containers (`bash -n`, `systemd-analyze verify`, `caddy validate`, a stubbed `docker`), not on a server.
- [x] CI builds the image for amd64 and arm64 in one manifest. Re-check: `.github/workflows/gate.yml`, job `image`; the arm64 half is a platform check in §6.
- [x] The privacy page names the host and the e-mail forwarding and says the web server stores no IP. Re-check: `npm --prefix frontend run test:e2e -- legal`, test "the privacy page names the hosting provider and the e-mail forwarding".
- [ ] The server is set up, filled with data and deployed, and the site answers by `--resolve` before DNS. Re-check: the commands in §4 and the checks in §6.
- [ ] DNS points at the server, the first nightly run passed, and the load test passes on the CAX11, the go or no-go for its 4 GB: once by day and once during a nightly run started by hand, no container is stopped for memory, swap use stays below 300 MB and the medians stay within the scale rules below; otherwise the scale rules apply. Re-check: `/api/datenstand` names yesterday after the nightly run; the table below is filled in.
- [ ] Three successful nights on the server, then the Azure teardown ("The end of Azure" in §4). Re-check: `az group exists --name gleisatlas` answers `false`.

### Load test

`uv run python scripts/load_test.py https://gleisatlas.de/api` sends one timed warm-up search, then 2, 5 and 10 `/verbindungen` searches at once, cycling ten relations (the six of the DB comparison in [planner.md](planner.md) §5 and Kiel to München, Stuttgart to Nürnberg, Hannover to Leipzig and Dresden to Berlin) at 08:00 on the next day. It prints the median and the slowest time per level and exits 1 when any search failed, the warm-up and a 503 from the search cap included. Watch the server meanwhile with `docker stats` and `free -m`. Run it once by day and once during a nightly run started by hand.

| At once | By day: median | By day: max | During the nightly run: median | During the nightly run: max |
|---|---|---|---|---|
| 2 | | | | |
| 5 | | | | |
| 10 | | | | |

Also note: the peak memory of the API and of the update, swap use, the duration of the nightly run, and collector runs skipped during it.

Scale rules:

- An OOM kill, or swap use above 300 MB that lasts: rescale to the CAX21.
- A median above 5 s at 2 at once, or above 12 s at 5 at once: rescale to the CAX21 and add a second uvicorn worker (about 1.2 GB more, the caches and the search cap become per process). The CAX31 only on the operator's decision, since it is over the price limit.
- A nightly run above 2 hours, or more than 3 collector runs skipped in a night: look at the run first, not at the server size.

## 6 Platform checks

- [ ] The CI job `image` builds the arm64 image (under QEMU) and the manifest on GHCR lists `linux/amd64` and `linux/arm64`; the package stays public and linked to the repository. (`scripts/server.py deploy` checks the arm64 manifest before it uploads.)
- [ ] `setup.sh` runs on a real Ubuntu 24.04 server: Docker's repository and key, the swap file, sshd's reload with the drop-in `01-gleisatlas.conf` (it must beat the cloud image's `50-cloud-init.conf`), unattended-upgrades and journald.
- [ ] `ssh root@<IPv4>` is refused after the setup, and a login as `gleisatlas` with the key works.
- [ ] `scripts/server.py` over real SSH from the PC: `data`, `deploy` and `rollback`, including a key with a passphrase (the prompt appears while stdin is the tar stream) or an agent.
- [ ] `curl -I https://gleisatlas.de` shows the CSP, HSTS and the other headers of the config; `https://www.gleisatlas.de` returns 308 to `https://gleisatlas.de`.
- [ ] No CSP violation in the browser console on every page, and the map tiles load.
- [ ] Every page on `gleisatlas.de`, on a desktop and on a phone, the Impressum and privacy texts, the planner, and Live-Lage with today.
- [ ] `systemctl list-timers 'gleisatlas-*'` on the server lists the three timers with their next run.
- [ ] The collector runs through `docker compose run --rm` against real Docker, and its summary line is in `sudo journalctl -u gleisatlas-collector`.
- [ ] The site check, which calls the server's own public address, works from the server (the IPv4 and IPv6 route through Docker's published ports).
- [ ] The API warms up in time for the 60-second retry of `api_ready` after a restart.
- [ ] A nightly run on the server: it finishes, `data/raw/` is gone afterwards, `/api/datenstand` names yesterday, the API is warm. Its duration and peak memory are noted.
- [ ] A nightly run with a failing update (for example an unreachable source): `pipeline.gtfs` runs alone, `raw/` stays, the run is reported as failed.
- [ ] A bad TLS handshake leaves no client IP in the journal: after one (for example `curl --tlsv1.0` against the live name, or a plain HTTP request to port 443), `sudo journalctl CONTAINER_NAME=gleisatlas-caddy-1` is searched for the client's address. Go's "TLS handshake error from <ip>" is plain message text and is normally logged at debug level, so the filter on fields would not remove it.
- [ ] `sudo journalctl --disk-usage` and the oldest entry (`sudo journalctl | head -n 2`) after a month: journald keeps 30 days (`MaxRetentionSec=30day` with `MaxFileSec=1day`), so the oldest entry should be 30 to 31 days old, but `SystemMaxUse=1G` could shorten that.
- [ ] healthchecks.io shows the three checks green for 24 hours, and an alert reaches the operator once the site check is stopped on purpose (`sudo systemctl stop gleisatlas-sitecheck.timer`, then start it again).
- [ ] Both collectors on the same DB key for a while stay under DB's 60 requests a minute: no HTTP 429 in either log.
- [ ] A rollback and back (`rollback` twice) leaves the site answering and the same release live.
- [ ] The recovery runbook, once, on a second CAX21 that is deleted afterwards. **Cost:** the second server is billed until it is deleted.
- [ ] The disk after a month: `df -h /srv/gleisatlas` against the 12 GB expected at the start and 2.5 GB a year.
- [ ] The load test figures are in §5 and the scale rules were applied.
- [ ] Ubuntu's security updates and the 05:30 reboot happen, and the containers and timers come back by themselves.
- [ ] After the first full month the Hetzner invoice shows the fixed price and nothing else (no snapshot or second server left over from the recovery test).
- [ ] The Azure wildcard is out of the CSP and `docs/deployment.md` is marked torn down.

## 7 Open decisions

- Whether to upload data to Azure again if the move is not live before the plan tables there run out (`uv run python scripts/azure.py data`, which adds storage cost).
- Until the switch-over Azure serves the site, and `scripts/azure.py deploy` still exists. A frontend with the privacy text of the server (Hetzner, no access log) must not be deployed to Azure, because the text would be wrong there.
- The OpenBoards replacement of the DB Timetables API (shutdown planned for mid-2027) changes the collector, not the server. It is planned separately.

## 8 Known shortcuts

- **`months/*/runs.parquet` stays on the server** (about 2.3 GB a year, the biggest part of the growth). `shortcut:` revisit when the disk reaches 60 %, for example with a bigger disk (the CAX21 has 80 GB, but a rescale that includes the disk cannot go back to the CAX11) or by dropping the files of old months once it is clear what `combine` still reads from them.
- **No backups.** The rebuild in "Recovery" takes an hour or two and loses nothing that the dataset and the PC do not hold.
- **The units are not part of a release.** A change to a unit means copying `server/` again and running `setup.sh` (§4, "Setup (once)").
- **One uvicorn process.** The planner is Python-bound in it, so more vCPUs alone do not speed it up. A second worker is part of the scale rules (§5).
- **The planner search cap is per process** (`MAX_SEARCHES` in `backend/main.py`), like the other caches ([patterns.md](patterns.md) §8). It becomes per worker with a second process.
- **After a failed update the GTFS step may run twice.** When `pipeline.update` fails only at its GTFS check (as after a timetable change), `job.sh` runs `pipeline.gtfs` alone with the same result. It costs a minute or two and is harmless. Telling the cases apart would need a separate exit code from `pipeline.update`.
- **A visitor's request during the nightly run starts the warm-up.** The API is restarted before the update and meant to warm up only after it, but the first request of any visitor or crawler starts the warm-up at once, next to the update. The container limits still cap both, and the load test during a nightly run sends searches next to the update (§5).
- **The 05:30 reboot can cut a nightly run.** On a day with a pending reboot from unattended-upgrades, a run longer than about 2 hours (lock wait included) is cut. A run that long is looked at anyway (the scale rules in §5).
- **Docker's apt repository is not in unattended-upgrades.** Docker Engine and containerd security fixes need the monthly `sudo apt update && sudo apt upgrade` of §4, "Updates".
- **Redeploying a commit that is already on the server keeps its folder** and only runs `docker compose up -d`, so a running job or Caddy never loses its release folder. A changed `frontend/.env.production.local` at the same commit therefore needs a new commit to go live.
- **`scripts/server.py` leaves the image-cleanup failures unreported** (`docker image rm ... || true`), so an image that is still in use stays until the next deploy.
- **`scripts/azure.py` and `scripts/server.py` both read an anonymous GHCR token** (`image_ready` and `image_platforms`). A shared helper would save about eight lines. Left until the Azure script is retired.
- **The load test's last four relations are a choice** (Kiel to München, Stuttgart to Nürnberg, Hannover to Leipzig, Dresden to Berlin), not the ones of the earlier local measurement, so its figures are comparable only with each other.
- **`server.py data` sends an allow-list.** A new top-level folder the API or the jobs read has to be added to `DATA_DIRS` in `scripts/server.py`.
