# wavelog-adif-exporter

Periodically export your Wavelog QSOs to a local ADIF file. Wavelog remains your master log: the exporter only reads data and never changes it.

Every run produces a complete export, including historical corrections and confirmations. A failed run leaves the previous export intact.

## Quick start

Requires Docker with Compose.

1. Download [compose.yaml](compose.yaml) and [.env.example](.env.example) into the same directory, then copy the configuration:

   ```sh
   cp .env.example .env
   ```

2. Edit `.env` and set `WAVELOG_URL` and `WAVELOG_API_TOKEN`. Create a Wavelog API v2 token with the **`qso:read`** scope. Include `/index.php` in the URL if your Wavelog installation requires it.

   On Linux, run `mkdir -p exports` and set `EXPORT_UID` / `EXPORT_GID` to your host user's `id -u` / `id -g` so the container can write there. Docker Desktop normally handles these permissions automatically.

3. Start the service:

   ```sh
   docker compose up -d
   ```

The first export runs immediately, then every **15 minutes in UTC**. Your file appears at **`./exports/wavelog.adi`**. Docker creates the directory if it is missing.

To choose another host directory, edit the left side of `./exports:/exports` in `compose.yaml`. Keep the container side as `/exports`.

## Optional configuration

Set these in `.env` as needed:

| Setting | Default | Purpose |
| --- | --- | --- |
| `WAVELOG_STATION_IDS` | All accessible stations | Limit exports, e.g. `1,2` |
| `EXPORT_FILENAME` | `wavelog.adi` | Output filename (`.adi` or `.adif`) |
| `EXPORT_SCHEDULE` | `*/15 * * * *` | Five-field numeric cron schedule, UTC |
| `EXPORT_MAX_AGE` | `3600` | Seconds before the export is considered stale |
| `EXPORT_UID` / `EXPORT_GID` | `10001` / `10001` | Container user/group for directory permissions |

## GridTracker2

In **Settings → Logging → Local File(s)**, add the full path to `exports/wavelog.adi` and enable **Load At Startup**.

Enable **Menu Button** to use **Reload Local ADIF Files** while GridTracker2 is running. Replacing the export file does not automatically reload it in GridTracker2.

For viewing only, leave the **Log QSO** destinations disabled.

## Manual export

With the service running:

```sh
docker compose exec exporter python /app/exporter.py once
```

## One-shot mode

To export once and exit, download [compose.once.yaml](compose.once.yaml) alongside `compose.yaml`, then run:

```sh
docker compose stop exporter
docker compose -f compose.yaml -f compose.once.yaml run --rm --no-deps -T exporter
```

The command exits successfully only when the export succeeds. `EXPORT_SCHEDULE` is ignored in this mode.

## External timers

Schedule the one-shot command above with host cron or use the example [systemd service](examples/systemd/wavelog-adif-export.service) and [timer](examples/systemd/wavelog-adif-export.timer). Adjust the service's user and paths before installing it; change the timer's interval as needed.

Use either the persistent service or an external timer. Concurrent exports are blocked by a shared file lock.

## Status and troubleshooting

```sh
docker compose logs --tail=50 exporter
docker compose ps
docker compose exec exporter python /app/exporter.py health
```

Health checks report missing or stale exports. For failures, check the Wavelog URL, token scope, and export-directory permissions. Tokens are never logged.

## Updates

```sh
docker compose pull exporter
docker compose up -d
```

## License

[MIT](LICENSE).
