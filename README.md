# wavelog-adif-exporter

A small self-hosted exporter with two modes: a persistent service with a built-in UTC schedule, or a one-shot container triggered manually or by an external timer. It writes to a **bind-mounted host directory**, so local applications such as GridTracker2 can read the file directly. Sharing the directory over HTTP or SMB is optional and handled by your existing services.

Python uses only its standard library. Wavelog remains the single source of truth: the exporter issues **GET requests only**, needs no database access, and never writes back to Wavelog.

## Quick start

Install Docker Engine/Desktop with Compose v2. Normal deployment needs only [compose.yaml](compose.yaml), a configured [.env](.env.example), and your export directory; no Dockerfile or source code is required. Download the files directly, or clone the repository for convenience:

```sh
git clone https://github.com/eekdood/wavelog-adif-exporter.git
cd wavelog-adif-exporter
cp .env.example .env
```

Edit `.env` to set `WAVELOG_URL` and `WAVELOG_API_TOKEN`. Use the Wavelog base URL, including any installation subpath and `/index.php` when needed, e.g. `https://log.example.org/index.php`. Do not include `/api/v2/qso`. Create an API **v2** bearer token with **only `qso:read`**, covering the station locations you intend to export.

Docker creates the export directory automatically if it is missing. Docker Desktop on macOS/Windows normally handles bind-mount permissions; leave the default UID/GID settings unless your setup requires otherwise.

**On Linux**, Docker-created directories may be root-owned. For a directory owned by your host user, run `mkdir -p exports` first and set `EXPORT_UID` and `EXPORT_GID` in `.env` to the values printed by `id -u` and `id -g`. Alternatively provision the directory for the default UID/GID `10001:10001`. Use your configured `EXPORT_HOST_DIR` in place of `exports` if different.

Choose either operating mode below. The default is the persistent service:

```sh
docker compose pull exporter
docker compose up -d
docker compose logs --tail=100 exporter
```

Your file appears at `./exports/wavelog.adi`. To use another directory, set `EXPORT_HOST_DIR` to its absolute path. Relative paths are resolved against the Compose project directory. The directory and exports persist after `docker compose down`.

The Compose file uses the published image with its default startup command, your environment settings, a non-root user, a bind mount and a restart policy. Temporary export files are created in the export directory so publication remains atomic.

## Operating modes

When installing without a source checkout, download [compose.once.yaml](compose.once.yaml) alongside `compose.yaml` if using one-shot mode.

Both modes use the same configuration, bind-mounted directory, complete-export logic and file lock. Use one scheduler at a time; stop the persistent service before switching to an external timer.

### Persistent service (default)

```sh
docker compose pull exporter
docker compose up -d
```

The image defaults to `daemon`, so no Compose command override is needed. The container stays running, exports immediately on startup, and repeats according to `EXPORT_SCHEDULE` (default: every 15 minutes, UTC). Docker restarts the service unless stopped. Its Docker health check detects missing or stale exports. This is convenient for Docker Desktop and deployments managed entirely through Compose.

### One-shot container

```sh
# Pull once when installing or updating.
docker compose pull exporter
# Stop the persistent service if it was previously enabled.
docker compose stop exporter
# Perform a full export, return its exit status, and remove the container.
docker compose -f compose.yaml -f compose.once.yaml run --rm --no-deps -T exporter
```

`compose.once.yaml` sets the command to `once`, disables automatic restarts, and disables the in-container health check. The container exits **0 on success or 1 on failure**, including lock contention. Failed exports preserve the previous file. `EXPORT_SCHEDULE` is ignored in this mode: your external scheduler controls when it runs. The `-T` flag avoids allocating a terminal for unattended jobs. Image pulls or local builds belong in installation/update steps, not the timer.

For an occasional export, `docker compose run --rm --no-deps -T exporter once` is also supported. Use the override for a declared one-shot deployment. With file secrets, include all three files in this order:

```sh
docker compose -f compose.yaml -f compose.secrets.yaml -f compose.once.yaml run --rm --no-deps -T exporter
```

#### Linux systemd timer

The supplied [service](examples/systemd/wavelog-adif-export.service) and [timer](examples/systemd/wavelog-adif-export.timer) run a one-shot export about one minute after boot, then 15 minutes after each completed run. systemd will not start another copy of the same active service.

1. Complete configuration, directory permissions and the image pull above; stop the persistent container.
2. Edit the service example: replace `User=youruser` and `/opt/wavelog-adif-exporter` with the Docker-authorized host user and absolute installation directory. Adjust `/usr/bin/docker` if needed. If using secrets, add `-f compose.secrets.yaml` before `-f compose.once.yaml` in `ExecStart`.
3. Install and enable the units:

```sh
sudo cp examples/systemd/wavelog-adif-export.{service,timer} /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now wavelog-adif-export.timer
# Run now as well; the timer handles future runs.
sudo systemctl start wavelog-adif-export.service
systemctl list-timers wavelog-adif-export.timer
journalctl -u wavelog-adif-export.service
```

Change `OnUnitInactiveSec=15min` in the timer to choose another interval, then reload systemd and restart the timer. These units assume a system Docker Engine service; adapt them for rootless Docker. Before returning to persistent mode, run `sudo systemctl disable --now wavelog-adif-export.timer` and let an active one-shot job finish, then use `docker compose up -d`.

#### Host cron

Alternatively, add this to the Docker-authorized host user's crontab, replacing both paths and the Docker binary path as needed:

```cron
*/15 * * * * cd /absolute/path/to/wavelog-adif-exporter && /usr/bin/docker compose -f compose.yaml -f compose.once.yaml run --rm --no-deps -T exporter >> /absolute/path/to/wavelog-adif-exporter/export.log 2>&1
```

Include the secrets override as shown above when needed. Configure log rotation for `export.log`. Host cron uses the host's scheduling timezone; exporter log timestamps remain UTC. If jobs overlap, the file lock causes the later run to fail immediately. Remove the cron entry before returning to the persistent service. On Docker Desktop the Docker daemon must be running and the computer awake at the scheduled time.

## Container images and updates

Images are published to **`ghcr.io/eekdood/wavelog-adif-exporter`** for **linux/amd64** and **linux/arm64**. Docker selects the matching architecture automatically. Both operating modes use the same image.

- `latest` follows tested commits on `main`.
- `sha-<full-commit-sha>` identifies a specific source commit.
- Pushing a version tag such as `v1.2.3` publishes `1.2.3` and `1.2` image tags. A version tag does not move `latest`; prereleases receive their prerelease version tag.

Set `EXPORT_IMAGE` in `.env` to choose a tag or pin a digest, e.g. `ghcr.io/eekdood/wavelog-adif-exporter@sha256:...`. Version-tag examples describe the naming convention, not a guarantee that a particular release exists.

For a persistent deployment, update with `docker compose pull exporter` followed by `docker compose up -d`. For one-shot deployments, pull the image and the next job uses it; no persistent container is needed. Bind-mounted exports and configuration remain in place.

GitHub initially creates GHCR packages with private visibility. After the first publication, the repository owner can open [the package settings](https://github.com/users/eekdood/packages/container/wavelog-adif-exporter/settings) and change visibility to **Public** for anonymous pulls. Until then, pulling requires a GitHub account with package access and a suitable `read:packages` token. See [GitHub's registry authentication and visibility documentation](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry).

For local development, clone the source and run `docker build -t wavelog-adif-exporter:local .`, then set `EXPORT_IMAGE=wavelog-adif-exporter:local` in `.env` and use the normal deployment commands, skipping the image pull. Build instructions live in the Dockerfile and test overlay; the deployment Compose file always uses an image.

## GridTracker2

When GridTracker2 runs on the Docker host, open **Settings → Logging**, add the full local path to `exports/wavelog.adi` under **Local File(s)**, and enable **Load At Startup**. Mounts are unnecessary on the GridTracker2 side: this is an ordinary local file. The directory is on the Docker host; a remote Docker daemon will write on that remote machine.

Once an export has completed, GridTracker2 can load it on application startup. To refresh an already running application, use **Reload Local ADIF Files**. Do not select the export as an outbound logging destination.

If GridTracker2 runs on another computer, share the host directory through your existing authenticated SMB server, then mount that share on the GridTracker2 computer:

- **Windows:** Map `\\SERVER\adif` to a drive, authenticate, and select e.g. `Z:\wavelog.adi`.
- **macOS:** Finder → Go → Connect to Server → `smb://SERVER/adif`; choose Registered User and select `/Volumes/adif/wavelog.adi`.
- **Linux:** Mount `//SERVER/adif` with read-only CIFS options and a protected credentials file, then select e.g. `/mnt/wavelog/wavelog.adi`.

Keep the share mounted before GridTracker2 starts. See [GridTracker2 logging settings](https://docs.gridtracker.org/latest/GridTracker-Overview/Settings-Sub-Menus.html) and [reload controls](https://docs.gridtracker.org/v2.261117.4/GridTracker-Overview/Control-Panel.html).

## Configuration

| Variable | Default | Meaning |
| --- | --- | --- |
| `WAVELOG_URL` | required | Base URL, optionally ending in `/index.php` |
| `WAVELOG_API_TOKEN` | empty | v2 bearer token, `qso:read` only |
| `WAVELOG_API_TOKEN_FILE` | empty | Mounted token file; alternative to direct token |
| `WAVELOG_STATION_IDS` | empty | All token-visible stations; otherwise e.g. `1,2` |
| `EXPORT_IMAGE` | `ghcr.io/eekdood/wavelog-adif-exporter:latest` | Image tag or digest to deploy |
| `EXPORT_HOST_DIR` | `./exports` | Host directory to bind mount; created automatically if missing |
| `EXPORT_UID` / `EXPORT_GID` | `10001` / `10001` | Container user/group; match directory permissions |
| `EXPORT_FILENAME` | `wavelog.adi` | Simple filename ending `.adi` or `.adif` |
| `EXPORT_SCHEDULE` | `*/15 * * * *` | Persistent mode only: five-field numeric UTC cron expression |
| `EXPORT_MAX_AGE` | `3600` | Maximum successful-file age, in seconds |

The Python CLI additionally accepts `EXPORT_DIR` (default `/exports`), useful outside Docker. `EXPORT_IMAGE`, `EXPORT_HOST_DIR`, `EXPORT_UID` and `EXPORT_GID` are Compose settings.

In persistent mode, the lightweight scheduler supports numeric lists, inclusive ranges, `*`, and `/steps`; Sunday is 0 or 7. Day-of-month/day-of-week follow cron OR semantics when both are restricted. Names, macros, seconds, `L`, `W` and `#` are unsupported. Persistent-mode startup always triggers a complete export, including after a restart. Jobs run serially; missed minutes while a job runs are not queued. All log timestamps and scheduling are UTC.

### Docker secrets

Prefer a file secret over a token in `.env`. If installing without a source checkout, download [compose.secrets.yaml](compose.secrets.yaml) alongside `compose.yaml`:

```sh
mkdir -m 700 secrets
# Write the token to secrets/wavelog_api_token using your editor.
chmod 600 secrets/wavelog_api_token
docker compose -f compose.yaml -f compose.secrets.yaml pull exporter
docker compose -f compose.yaml -f compose.secrets.yaml up -d
```

Leave `WAVELOG_API_TOKEN` blank. The override mounts `/run/secrets/wavelog_api_token` and selects `WAVELOG_API_TOKEN_FILE`. Compose file secrets are host files mounted read-only, not encrypted secret storage. Ensure the configured container UID can read the token: local Compose may preserve source ownership/permissions. Using your host user's UID on Linux permits a user-owned mode-0600 token. For other ownership layouts use an appropriate ACL. For custom secret mounts select `WAVELOG_API_TOKEN_FILE` yourself. Supplying both a nonempty direct token and file setting is an error. Tokens and API response bodies are never logged.

## Manual exports, health and troubleshooting

```sh
docker compose exec exporter python /app/exporter.py once
docker compose exec exporter python /app/exporter.py health
docker compose logs --tail=100 exporter
docker compose ps
```

The `exec` commands above require a running persistent container. In a one-shot deployment, run an export with the override shown above and check freshness using:

```sh
docker compose -f compose.yaml -f compose.once.yaml run --rm --no-deps -T exporter health
```

This checks the existing file without accessing Wavelog or exporting anything. Schedule it independently if you need an alert when exports stop running; successful job exit status alone does not detect a timer that has stopped firing. For a stopped exporter, `docker compose run --rm --no-deps -T exporter once` uses the same directory and configuration. A shared nonblocking file lock prevents concurrent scheduled/manual jobs; a lock conflict exits nonzero immediately. No scheduler restart is required.

Health exits nonzero when the published file is missing, empty, stale or implausibly future-dated. In persistent mode, Docker checks freshness every minute after a two-minute startup grace period. Set `EXPORT_MAX_AGE` longer than the schedule interval plus normal export duration and outage tolerance. Docker marks unhealthy containers but does not automatically restart them based on health alone; connect monitoring to that status.

On failure inspect logs for HTTP status, pagination/ADIF validation failures or filesystem errors. 401/403 usually means token, scope or station access; 404/redirects usually mean URL routing. Set the canonical base URL instead of relying on redirects. Connection errors may indicate DNS, certificates or an unreachable server. Verify file-secret access and host-directory permissions. The last successful file remains available during failures, with its original modification time. Sharing services need their own monitoring if you add them.

## Optional sharing examples

Share the **directory**, rather than bind mounting an individual ADIF file: publication replaces the file atomically. A consumer that opens the path again sees the current version. Exports contain private log data; grant read-only access where possible.

### Another container

Add a read-only bind mount to the consuming service's own Compose configuration:

```yaml
services:
  your-consumer:
    # Its existing image and configuration go here.
    volumes:
      - /absolute/path/to/exports:/data/wavelog:ro
```

The file is `/data/wavelog/wavelog.adi` inside that container. Use the same absolute host directory as the exporter.

### Existing nginx / Traefik

Mount the export directory read-only into your existing nginx container, e.g. `/absolute/path/to/exports:/srv/wavelog:ro`. In an appropriate existing server block, a location for the default filename could be:

```nginx
location = /wavelog.adi {
    root /srv/wavelog;
    default_type application/octet-stream;
    add_header Cache-Control "no-store" always;
    limit_except GET { deny all; }
    try_files $uri =404;
}
```

Adjust the location if you change `EXPORT_FILENAME`. Place the file server behind your existing TLS/authentication setup. Traefik can route to that existing HTTP server using its normal Docker labels or file-provider configuration; Traefik does not serve the file itself. The exporter needs no proxy network or labels.

### Existing Samba server

On a host already running Samba with a provisioned authenticated `adif` user, a share stanza could be:

```ini
[adif]
    path = /absolute/path/to/exports
    read only = yes
    guest ok = no
    valid users = adif
    veto files = /.*/
```

Use your actual account and path, and ensure the account can traverse the directory and read the files. If Samba runs in a container, bind mount the directory read-only and use that container path in the stanza. Configure credentials and service startup through your existing Samba deployment. Restrict TCP 445 to trusted LAN/VPN clients; never expose SMB publicly.

## API compatibility and consistency

Verified against the [Wavelog QSO API v2 documentation](https://docs.wavelog.org/developer/api-v2/qso/) and [authentication overview](https://docs.wavelog.org/developer/api-v2/). API v2 requires Wavelog 3.1.0 or newer; run a version implementing the documented ADIF pagination envelope.

Each run requests `/api/v2/qso?format=adif` with bearer authentication, starting at page 1. Pages use `per_page=1000` and advance until `meta.has_more` is false. The exporter reads `data.adif`, `data.exported` and pagination metadata. No date, QSL or incremental cursor filters are applied. Optional station IDs become `station_id`. Historical edits and confirmations appear on the next successful run. Token permissions still limit visible QSOs, including clubstation member restrictions.

Each page is parsed using ADIF field lengths, so delimiter-like text inside a comment is preserved. Only the first header is retained. Counts and pagination are checked before a temporary file in the same directory replaces the published file using `os.replace`. An empty log produces a valid header-only file. Failed requests, malformed output and count mismatches preserve the previous export. Export memory usage is bounded to a page (response limit: 64 MiB); request timeout is 60 seconds. Redirects are rejected to protect credentials. TLS certificates are verified by the standard system trust store.

Wavelog's paginated API does not promise a database snapshot. A changing total aborts the export, but edits or delete/add activity that leave the total unchanged cannot always be detected. Run during quiet periods if snapshot consistency matters. No retries occur within a job; the next scheduled or manual run starts over.

## Development and multi-architecture builds

```sh
python3 -m unittest discover -s tests -v
# Uses a fake API and temporary host directory; cleans up its isolated test stack.
python3 tests/integration.py
# Optional local development image; production Compose never builds.
docker build -t wavelog-adif-exporter:local .
# Requires native builders or QEMU for cross-platform RUN steps.
docker buildx build --platform linux/amd64,linux/arm64 -t YOUR_REGISTRY/wavelog-adif-exporter:latest --push .
```

The Dockerfile uses a multi-architecture upstream base. GitHub Actions runs mocked API tests and the bind-mount integration test before building amd64 and arm64 images. Pushes to `main` and `v*` tags publish to GHCR using the workflow's built-in `GITHUB_TOKEN`; no registry password secret is needed. Pull requests build and test without publishing. Manual workflow runs publish only for `main` or version tags. See [GitHub's container publishing guide](https://docs.github.com/en/actions/tutorials/publish-packages/publish-docker-images). Pin the base image digest in your deployment policy if reproducible upstream dependencies are required.

Tests cover API auth/request parameters, pagination, single headers, empty logs, historical updates, malformed responses, atomic failure preservation, secret loading, locking, UTC scheduling, freshness, host-visible files, container restarts, one-shot exits and failures, and one-shot freshness checks. No test needs a real Wavelog instance or database.

## License

[MIT](LICENSE).
