# Headroom

A lightweight, self-hosted storage monitor for Ultra.cc seedboxes. It shows how
much of your allocation you have used and how much is left, how usage has
changed over time, and which directories use the most space.

- Reads your allocation with `quota -s`, not `df`. On Ultra.cc, `df` reports
  the whole shared server disk.
- Shows remaining space, percentage used, used space and allocated space.
- Shows the change over the last 24 hours and 7 days.
- Keeps every reading in SQLite and plots usage over 24h, 7d, 30d or 1y.
- Records an hourly Movies / TV / Other split and draws the overview chart from those rows.
- Raises a warning at 80%, 90% and 95% by default. You can change the
  thresholds.
- Lists the largest folders in your home directory. Click a folder to see
  what's inside it, down to 4 levels deep. One low-priority scan every
  6 hours collects all levels at once.
- Shows how much deleting each folder would really free. Files that Sonarr
  and Radarr hardlink into your library only free space once every copy is
  gone, so a 500 GiB downloads folder can free almost nothing.
- Ranks films and shows by the space a removal would free, times how long
  they have sat unwatched. Favourites count half.
- Deletes a chosen film or seasons through Radarr and Sonarr, and removes the
  matching Transmission torrent. Deletion needs a password in the config.
- Reports leftover downloads, cache folders, large files and likely duplicates
  on the Files page. That page only reports.
- Runs without root or Docker. It needs Flask, Waitress, and pywebpush, and keeps all
  its files in your home directory.
- Can send Web Push alerts when free space crosses Getting full or Nearly full,
  when a library refresh has failed for about 6 hours, and when a large download
  has not grown for 3 days. Turn them on in Settings.
- Runs as a user-level systemd service. It can sit behind Ultra.cc's Nginx at a
  base URL you choose, and can require a password.

![Headroom dashboard](docs/screenshot.png)

## Quick start (Ultra.cc)

```bash
cd ~ && git clone https://github.com/chainzster/headroom.git && cd headroom
app-ports free                 # pick a port from YOUR assigned range (or check the UCP)
bash install.sh 12345 /headroom   # port, base URL
# install.sh finishes by printing the exact command to install the Nginx proxy file
app-nginx restart
```

Then open `https://<username>.<hostname>.usbx.me/headroom/` (keep the trailing slash).

For the full instructions, including manual install, password setup, updating
and uninstalling, see **[docs/INSTALL-ULTRACC.md](docs/INSTALL-ULTRACC.md)**.

## Requirements

- Python 3.8 or newer
- The `quota` command (installed on Ultra.cc)
- An HTTP port from your Ultra.cc port range

## Configuration

The config file is at `~/.config/headroom/config.ini` and is created from
[`config.example.ini`](config.example.ini). You can point Headroom at another
file with `--config` or the `HEADROOM_CONFIG` environment variable. Restart the
service after changing it: `systemctl --user restart headroom`.

| Section | Key | Default | Meaning |
|---|---|---|---|
| `server` | `host` | `127.0.0.1` | Address to listen on. Keep `127.0.0.1` when using the Nginx proxy. Use `0.0.0.0` to also allow direct access on the port. |
| | `port` | – | **Required.** A port from your Ultra.cc range. |
| | `base_url` | empty | URL path behind Nginx, e.g. `/headroom`. Must match the Nginx `location`. |
| `monitor` | `poll_interval` | `300` | Seconds between quota readings (at least 60). |
| | `retention_days` | `365` | How long readings are kept. |
| | `quota_command` | `quota -s` | Command that reports the quota. |
| | `filesystem` | empty | Which filesystem to report, if `quota` lists more than one. When empty, Headroom uses the one with the largest allocation. |
| `thresholds` | `warning` / `high` / `critical` | `80` / `90` / `95` | Percentages at which each warning level starts. Must be ascending. |
| `directories` | `enabled` | `true` | Turns the largest-directories report on or off. |
| | `path` | `~` | Directory whose sub-directories are measured. |
| | `scan_interval` | `21600` | Seconds between scans (at least 600). |
| | `timeout` | `1800` | Seconds before a scan is abandoned. |
| | `depth` | `4` | How many levels below `path` you can drill into (1–8). |
| | `top_n` | `15` | Folders shown per level. The rest are summed into one "smaller folders" row. |
| | `exclude` | empty | Comma-separated `du --exclude` patterns. |
| `reclaim` | `largest_files` | `25` | How many of the largest files to list (0–200). |
| | `duplicate_min_size_mb` | `100` | Minimum size for the duplicate check. `0` turns it off. |
| | `junk_defaults` | `true` | Report the built-in cache, log and trash folders. |
| | `junk` | empty | Extra folders to report, as comma-separated patterns relative to `[directories] path`. |
| `tautulli` | `url` / `api_key` | empty | Tautulli base URL and API key. On Ultra.cc the URL looks like `https://<user>.<server>.usbx.me/tautulli`. |
| | `db_path` | empty | Optional path to `tautulli.db`. Empty auto-detects common Ultra.cc locations. The file is opened read-only. |
| `plex` | `db_path` | empty | Optional path to `com.plexapp.plugins.library.db`. Empty auto-detects common locations. The file is opened read-only. |
| `sonarr` | `url` / `api_key` | empty | Sonarr v4 base URL and API key. The key is sent as `X-Api-Key`. |
| `radarr` | `url` / `api_key` | empty | Radarr 7 base URL and API key. The key is sent as `X-Api-Key`. |
| | `root_folder` / `quality_profile` | empty | Used when Library fixes adds a film. Empty uses the root folder and quality profile most Radarr movies already use. |
| `library` | `source` | `auto` | `live` reads those services, `fixture` uses sample data, `auto` picks live only when all three are configured. |
| | `hourly_interval` | `3600` | Seconds between hourly jobs (at least 300). Each job reads Radarr movies and Sonarr series, then writes the snapshot. History comes from the Tautulli database when that file is readable, otherwise from one API page after the night backfill. |
| | `ui_refresh_seconds` | `900` | If a page is opened and the last library refresh is older than this, metadata refreshes in the background. The page shows the cached library immediately. |
| | `full_reconcile_at` | `04:00` | Local time of the daily full reconcile. |
| | `refresh_min_seconds` | `60` | Minimum seconds between Refresh now clicks. |
| | `webhook_token` | empty | Shared secret for the optional Sonarr, Radarr and Tautulli webhooks. Empty turns those endpoints off. |
| | `metadata_budget` | `30` | Maximum Tautulli `get_metadata` calls in one library refresh or hourly catch-up. Used only when title and year cannot match a Plex row. |
| | `history_pages` | `3` | API history pages fetched per hour while the night backfill is incomplete. |
| | `history_backfill_size` | `5000` | Rows in one API history backfill page. |
| | `history_window_start` / `history_window_end` | `00:00` / `07:00` | Local time window for the API history backfill. |
| | `history_page_size` | `50` | Rows requested by the hourly history call after backfill is complete. |
| | `metadata_retry_days` | `7` | Days before a Plex item that returned no metadata is tried again. |
| | `path_map` | empty | Optional Plex-to-manager path prefixes, as `from=to` pairs. |
| `transmission` | `enabled` | `false` | Look for leftover downloads, and remove a torrent when its title is deleted. |
| | `url` | empty | RPC URL, e.g. `http://127.0.0.1:12346/transmission/rpc`. Empty reads the port from `~/.config/transmission-daemon/settings.json`. |
| | `username` / `password` | empty | Transmission web UI login. |
| | `download_dirs` | empty | Extra comma-separated folders to check for leftovers. |
| `storage` | `data_dir` | `~/.local/share/headroom` | Location of the SQLite database and log files. |
| `auth` | `username` / `password_hash` | empty | HTTP Basic auth. Deletion stays disabled until `password_hash` is set. Generate the hash with `--hash-password`. |
| `plex` | `token` / `server_url` | empty | Used when Library fixes asks Plex to scan a folder. The token is read from Preferences.xml beside the Plex database when that file is readable. `server_url` is the Plex server, for example `http://127.0.0.1:32400`. Empty uses `[links] plex_url` when that address is the server itself. |
| `links` | `plex_url` / `transmission_url` | empty | Optional addresses for the Open in menu. Radarr, Sonarr and Tautulli links use the service URLs above. |
| | `plex_server_id` | empty | Plex server id used in Plex links. |

## Operation

```bash
# Service control (always use --user on Ultra.cc)
systemctl --user status headroom
systemctl --user restart headroom

# Update to the latest code (rolls back if the new version fails to start)
bash ~/headroom/update.sh
# Or let it update itself hourly
bash ~/headroom/update.sh --enable-auto

# Check the config and read the quota once, without starting the server
~/headroom/.venv/bin/python -m headroom --check

# Logs
tail -f ~/.local/share/headroom/headroom.log
```

**Endpoints.** All paths are relative to `base_url`.

| Path | Purpose |
|---|---|
| `/` | Overview: quota, the ranked list and usage over time |
| `/reclaim` | The full ranked list, keep list and removal |
| `/fixes` | Films that Plex or Radarr has lost track of. `/reclaim/fixes` redirects here. |
| `/reclaim/seasons` | Redirects to Ranked with the TV Shows filter |
| `/oversized` | Files that are large for their length and rarely watched |
| `/storage` | Folder sizes and the scan report |
| `/api/status` | Latest reading, warning level, 24h and 7d change |
| `/api/history?range=24h\|7d\|30d\|1y` | Quota readings, reduced to at most about 400 points |
| `/api/library/history?range=7d\|30d\|90d\|1y` | Overview chart: hourly Movies, TV and Other for a week or month, daily for longer ranges |
| `/api/directories?path=files/tv` | Largest sub-folders from the latest scan |
| `/api/plan?target_gb=300` | Titles that meet a space target, walking the ranked list |
| `/api/remove/plan` | `POST` a dry run of a removal. Needs the CSRF token. |
| `/api/remove` | `POST` to carry out that removal. Needs the CSRF token and a configured password. |
| `/api/rescan` | `POST` with header `X-Headroom: 1` to start a scan now |
| `/api/library/refresh` | `POST` with the CSRF token to start a library sync. Limited to once a minute. |
| `/healthz` | Liveness check. Needs no login. |
| `/preview/` | Redirects to `/` |

**Backups.** All history is in `~/.local/share/headroom/headroom.db`. To back it
up while Headroom is running:
`sqlite3 headroom.db ".backup headroom-backup.db"`.

## How it works

- **Single process.** Waitress serves the web interface with 4 threads. One
  background thread runs `quota -s` every `poll_interval` seconds and writes
  the result to SQLite. Old readings are pruned once a day. With 5-minute
  polling, a year of history is about 105,000 rows, or a few MB.
- **Library sync.** When Tautulli, Sonarr and Radarr are configured, an hourly
  job reads Radarr `/movie` and Sonarr `/series`, then writes the storage
  snapshot from the local quota reading. If the movie count, series count,
  summed `sizeOnDisk` and latest history row are unchanged, it stops there. When the Tautulli and Plex databases are
  readable, history and file paths come from those files. Otherwise Plex rows
  are matched by title and year first, and `get_metadata` is used only for
  unmatched or ambiguous titles, limited to `metadata_budget` calls per run.
  Ranking uses `last_played` and `play_count` from the library rows when full
  history is not loaded yet. The API history backfill runs only between
  `history_window_start` and `history_window_end`.
  Library metadata refreshes only when a page is opened and the last refresh
  is older than 15 minutes, at the daily reconcile hour, or on Refresh now.
  The page shows the cached library immediately. Calls run one at a time, with
  a 20 second timeout and a backoff if a service fails. Season sizes come from
  Sonarr `seasons[].statistics`. Episode files are fetched only when a removal
  is planned for that show. Posters are resized by Tautulli, cached on disk,
  and served with a long cache header. Optional webhooks can mark the library
  dirty and run a one-call sync. If `quota -s` is unavailable, Headroom falls
  back to the free space of the configured media root and keeps running.
- **Library snapshots.** When Tautulli, Sonarr and Radarr are configured, the
  same process records one row an hour: quota used and total, Radarr
  `sizeOnDisk` for movies, Sonarr `statistics.sizeOnDisk` for TV, and Other as
  used minus those two, clamped at zero. The hourly job writes that row from
  the movie and series lists it already fetched. Hourly rows stay for 30 days. After
  that, each UTC day is replaced by that day's last hourly snapshot and kept
  indefinitely. The overview chart uses hourly points for Week and Month, and
  daily points for 3 months and Year. Dates before the first snapshot are
  estimated from the last synced movie and series lists, using `dateAdded`
  and size. That estimate is drawn lighter and dashed, and it is
  not stored. Deleted titles cannot be reconstructed.
- **Quota parsing.** Headroom reads the `space` and `quota` columns. If there
  is no soft quota, it uses `limit` instead. It handles filesystem names that
  wrap onto their own line, and the `*` marker that appears when you are over
  quota. `quota -s` rounds figures (for example `912G`), so the values shown
  are accurate to the unit `quota` prints.
- **Directory scan.** A second background thread starts
  `nice -n 19 ionice -c 3 python headroom/scanner.py`, which walks your home
  folder once. Like `du -x`, it stays on your home filesystem (rclone and FUSE
  mounts are skipped) and doesn't follow symlinks. It uses the lowest CPU and
  I/O priority, which matters on a shared server. Every folder down to `depth`
  is saved, so drilling down only reads the database. Results are kept, so a
  restart doesn't trigger a new scan unless one is due.
- **Hard links.** The scan records every file with more than one link. A file
  frees space only once all its links are deleted, so its size counts towards
  "frees" only for folders that contain every link. Folder sizes still count
  each file once, like `du`, so they add up.
- **Leftover downloads.** Before each scan, Headroom reads Transmission's
  torrent list over RPC. An entry in a
  download folder is reported if no torrent's data is at that path (with or
  without `.part`) and it is not itself another download folder. Entries
  changed after the list was read are skipped, so a torrent added mid-scan
  isn't reported.
- **Base URL.** A small WSGI middleware moves the `base_url` prefix into
  `SCRIPT_NAME`. The page uses relative URLs. This means the same instance works
  both behind Nginx at `/headroom/` and directly at `http://host:port/`.
- **Front end.** The pages are server-rendered HTML with plain JavaScript and
  inline SVG. There is no CDN or build step. The layout follows the system
  light or dark setting.

## Troubleshooting

| Symptom | Fix |
|---|---|
| "Could not read quota: quota command not found" | Run `which quota`. If it's in an unusual place, set `quota_command` to the full path. |
| "No quota is set for this user" | `quota -s` prints `none`. Contact Ultra.cc support. |
| Several filesystems listed, wrong one shown | Set `[monitor] filesystem` to the device name from `quota -s`. |
| `./install.sh: Permission denied` | The executable bit was lost (e.g. the files were copied over SFTP), or your home is mounted `noexec`. Run `bash install.sh` instead. |
| Login always fails | `password_hash` must be the whole line printed by `--hash-password`, including the `scrypt:32768:8:1$` prefix, with no quotes. |
| 502 Bad Gateway through Nginx | Check that the service is running and the port in `config.ini` matches the Nginx file. Then run `app-nginx restart`. |
| Page loads without styling, or API 404s | `base_url` doesn't match the Nginx `location`, or `proxy_pass` ends in `/`. |
| Directory scan times out | Increase `[directories] timeout`, or exclude large trees with `exclude`. |
| "Could not read Transmission" | Check `[transmission] url`: the port is `rpc-port` in `~/.config/transmission-daemon/settings.json`. Use the same username and password as the web UI. |
| Leftovers list is empty but Transmission is enabled | Its download folders must be inside `[directories] path`. Folders outside it are listed as not checked. |

## Development

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt pytest
.venv/bin/python -m pytest
```

The tests use a fake `quota` script, so they run on any Linux machine.

## Ranking and removal

Headroom ranks films and shows by Deletability: the space the default action
would free, times the months since anyone watched it, or since it was added if
nobody has. A film uses the Radarr file date, then the Plex added date. A show
uses the oldest episode file date. A favourite counts half. A film is a favourite after a second play
or a second viewer. A show is a favourite when two people watched it or an
episode was replayed. Anything added in the last 90 days stays off the ranked
list. For a show, the default action removes every season before the current
one, and any season can still be ticked by hand. A space target may overshoot
slightly. Keep applies to the whole title.

Plex items are matched to Sonarr and Radarr by file path first, including an
optional `[library] path_map`. TVDB, TMDB or IMDB ids confirm the match, and
the id wins if the two disagree. A film is deleted in Radarr with its files, and excluded so it is not
grabbed again. Chosen seasons are unmonitored in Sonarr and their episode
files are deleted. Removing every season deletes the series and adds an
import-list exclusion. The matching Transmission torrent is removed with its
data. There is no undo. The confirmation shows the server's dry run first.

Deletion is refused until `[auth] password_hash` is set. API keys are never
written to the page, the JSON, or the log.

With `[library] source = fixture`, the same screens use sample data and do
not contact Tautulli, Sonarr or Radarr.

## Project layout

```
headroom/            application package
  __main__.py        entry point (python -m headroom)
  app.py             Flask routes, base-URL middleware, auth
  config.py          INI config loading and validation
  quota.py           runs and parses `quota -s`
  diskusage.py       starts the low-priority scan
  scanner.py         the scan itself: folder sizes, hard links, report data
  transmission.py    reads Transmission's torrent list, finds leftovers
  monitor.py         background polling and scan threads
  storage.py         SQLite persistence
  snapshots.py       hourly Movies / TV / Other history
  tautulli.py, sonarr.py, radarr.py  service clients
  library.py         background library sync, matching and cache
  removal.py         removal dry run and delete
  preview/           view model and sample fixtures
  templates/, static/  the web interface
config.example.ini   annotated configuration
install.sh           Ultra.cc installer (venv, config, systemd unit)
update.sh            updater with rollback; --enable-auto for hourly updates
deploy/              systemd units (app, update timer) and Nginx proxy example
docs/                Ultra.cc install guide and reference
tests/               pytest suite
```
