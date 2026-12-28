# Installing Headroom on Ultra.cc

These steps install Headroom entirely inside your home directory. They need no
root access, no `sudo` and no Docker. For Ultra.cc's general rules on custom
applications, see their [Generic Software Installation](https://docs.ultra.cc/unofficial-application-installers/generic-software-installation) guide.

> Headroom is a custom third-party application. Ultra.cc staff do not support it.

## 1. Connect over SSH

```bash
ssh <username>@<hostname>.usbx.me
```

## 2. Check the prerequisites

```bash
python3 --version   # 3.8 or newer
quota -s            # should print your space used and quota
```

If `python3` is missing or older than 3.8, install a newer Python with
Ultra.cc's Python installation guide (pyenv), then use that Python in step 5
(`PYTHON=~/.pyenv/shims/python3 bash install.sh`).

`quota -s` is the source of truth for your allocation. Do **not** use `df`:
it reports the whole shared server disk, not your plan.

## 3. Choose a port

Use a port from the range assigned to your service. **Using a port outside
your range is prohibited.** To list free ports in your range:

```bash
app-ports free
```

If that command isn't available on your service, look up your port range in
the User Control Panel (UCP). The examples below use `12345`.

## 4. Get the code

```bash
cd ~
git clone https://github.com/chainzster/headroom.git
cd headroom
```

The repository is public, so no GitHub login or key is needed. Prefer
`git clone` over copying the files by SFTP: it makes updating a one-line
`git pull`.

## 5. Run the installer

```bash
bash install.sh 12345 /headroom
```

Run it with `bash` as shown. `./install.sh` fails with "Permission denied" if
the executable bit was lost in transfer or your home is mounted `noexec`.

The installer:

1. creates a virtualenv in `~/headroom/.venv` and installs Flask and Waitress;
2. writes `~/.config/headroom/config.ini` with your port and base URL (an
   existing config is never overwritten);
3. installs `~/.config/systemd/user/headroom.service`;
4. runs `python -m headroom --check` to read the quota once;
5. enables and starts the service.

It is safe to re-run at any time.

### Manual installation (alternative)

```bash
cd ~/headroom
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

mkdir -p ~/.config/headroom ~/.local/share/headroom ~/.config/systemd/user
cp config.example.ini ~/.config/headroom/config.ini
nano ~/.config/headroom/config.ini          # set port and base_url

.venv/bin/python -m headroom --check        # verify config and quota
cp deploy/headroom.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now headroom.service
```

The unit file assumes the code lives in `~/headroom`. If you cloned it
somewhere else, edit `WorkingDirectory` and `ExecStart`.

## 6. (Recommended) Turn on a password

Once the Nginx proxy is set up, anyone who knows the URL can reach Headroom.
To require a login:

```bash
~/headroom/.venv/bin/python -m headroom --hash-password
```

Paste the **entire** output line, including the `scrypt:32768:8:1$` prefix,
into `~/.config/headroom/config.ini`. Don't add quotes. The prefix tells
Headroom how the hash was made; without it every login fails.

```ini
[auth]
username = me
password_hash = scrypt:32768:8:1$...
```

Then restart Headroom: `systemctl --user restart headroom`.

## 6b. Connect Tautulli, Sonarr and Radarr

Headroom reads watch history from Tautulli and the library from Sonarr and
Radarr. On Ultra.cc those apps are published under your slot URL:

```ini
[tautulli]
url = https://<user>.<server>.usbx.me/tautulli
api_key = your-tautulli-api-key

[sonarr]
url = https://<user>.<server>.usbx.me/sonarr
api_key = your-sonarr-api-key

[radarr]
url = https://<user>.<server>.usbx.me/radarr
api_key = your-radarr-api-key
```

The Open in menu uses those same base URLs. API keys stay in this file.
Headroom does not show them on the page or write them to the log.

Once those services are connected, Headroom runs one hourly job: Radarr
movies and Sonarr series. That is 2 service calls an hour when the Tautulli
database is readable, or 3 when history comes from the API after the first
backfill. The last-synced tip names the history source and the path source.

Headroom looks for the local databases first, and only reads them:

- Tautulli: `[tautulli] db_path`, otherwise `~/.config/tautulli/tautulli.db`,
  `~/.apps/tautulli/tautulli.db`, or `~/tautulli/tautulli.db`.
- Plex: `[plex] db_path`, otherwise the Plex library database under
  `~/.config/plex/`, `~/.apps/plex/`, or `~/plex/`.

To set the paths yourself:

```bash
ls ~/.config/tautulli/tautulli.db
find ~/.config ~/.apps ~/plex -name com.plexapp.plugins.library.db 2>/dev/null
```

```ini
[tautulli]
db_path = ~/.config/tautulli/tautulli.db

[plex]
db_path = ~/.config/plex/Library/Application Support/Plex Media Server/Plug-in Support/Databases/com.plexapp.plugins.library.db
```

If a database is missing, locked, or not the expected schema, Headroom falls
back to the API. Ranking then uses `last_played` and `play_count` from the
library rows. The full API history backfill runs only between 00:00 and 07:00
local time, in pages of 5000. Opening a title loads that title's watch
history if it is not already cached. Library metadata refreshes when
you open the page and the last refresh is older than 15 minutes, once a day
at 04:00, or when you click Refresh now. The page shows the cached library
immediately.
Refresh now is limited to once a minute. The hourly job also records the
Movies, TV and Other split from the local quota reading. No extra system
service is required. The overview chart uses those rows. Dates before the
first recording are shown as a lighter dashed estimate from the last synced
lists.

Optional webhooks cut the wait after an import or a finished play. Set a
secret in `config.ini`:

```ini
[library]
webhook_token = choose-a-long-random-token
```

Restart Headroom. Then point each app at Headroom. Use the same token in the
URL, or send it as the `X-Headroom-Token` header.

- Sonarr: Settings → Connect → Webhook. URL
  `http://127.0.0.1:<port>/headroom/hooks/sonarr?token=choose-a-long-random-token`.
  Enable On Import, On File Delete, and On Rename.
- Radarr: Settings → Connect → Webhook. URL
  `http://127.0.0.1:<port>/headroom/hooks/radarr?token=choose-a-long-random-token`.
  Enable On Import, On File Delete, and On Rename.
- Tautulli: Settings → Notification Agents → Webhook. URL
  `http://127.0.0.1:<port>/headroom/hooks/tautulli?token=choose-a-long-random-token`.
  Enable Playback Stop and Recently Added.

The hourly job stays on as the fallback if a webhook is missed. Leave
`webhook_token` empty to keep the webhook endpoints off.

A password is required before anything can be deleted. Set `[auth]` as in
the previous section, then restart Headroom.

To try the screens with sample data and no service calls, set
`[library] source = fixture`.

## 6c. (Optional) Transmission

Headroom can compare Transmission's download folders with its torrent list and
show what no torrent uses any more. When you delete a title, Headroom also
removes the matching torrent. Add this to `~/.config/headroom/config.ini`:

```ini
[transmission]
enabled = true
username = your-transmission-username
password = your-transmission-password
```

Leave `url` empty and Headroom reads the port from
`~/.config/transmission-daemon/settings.json`. If that fails, find the port
there (`rpc-port`) and set
`url = http://127.0.0.1:<rpc-port>/transmission/rpc`. Then restart Headroom
and press **Rescan** on the Files page.

## 7. Publish over HTTPS with Ultra.cc's Nginx

```bash
sed -e 's|12345|YOUR_PORT|' ~/headroom/deploy/headroom.nginx.conf \
    > ~/.apps/nginx/proxy.d/headroom.conf
app-nginx restart
```

Open `https://<username>.<hostname>.usbx.me/headroom/`. Keep the trailing
slash: the Nginx `location` only matches `/headroom/`.

You only need to do this once. It doesn't need repeating after updates or
config changes, unless you change the port or `base_url`.

The `location` path in the Nginx file must match `base_url` in
`config.ini`. To use a different path, such as `/storage`, change both.

`proxy_pass` must **not** end in a path (`http://127.0.0.1:PORT`, not
`http://127.0.0.1:PORT/`). This makes Nginx forward the full `/headroom/...`
path, and Headroom removes the prefix itself.

## Managing the service

Always include `--user`. Without it, `systemctl` tries to use the system-wide
service manager, which needs root.

```bash
systemctl --user status headroom
systemctl --user restart headroom
systemctl --user stop headroom
systemctl --user disable --now headroom
```

Logs:

```bash
tail -f ~/.local/share/headroom/headroom.log   # application log (rotated)
tail -f ~/.local/share/headroom/service.log    # startup errors / crashes
tail -f ~/.local/share/headroom/update.log     # automatic updates
```

## Updating

You never need to repeat the whole install.

**Config changes** (thresholds, password, etc.): edit
`~/.config/headroom/config.ini`, then restart:

```bash
systemctl --user restart headroom
```

**New code:** run the updater:

```bash
bash ~/headroom/update.sh
```

It pulls the latest code, reinstalls packages if `requirements.txt` changed,
checks the new version, restarts the service and waits for it to answer. If
any of that fails, it puts the previous version back and restarts it, so a bad
update doesn't leave the dashboard down.

To update from your own computer without opening a shell on the server:

```bash
ssh <username>@<hostname>.usbx.me 'bash ~/headroom/update.sh'
```

### Automatic updates (optional)

```bash
bash ~/headroom/update.sh --enable-auto
```

This installs a systemd user timer that checks GitHub about once an hour and
runs the same update when there is new code. Results are appended to
`~/.local/share/headroom/update.log`. A version that fails its checks is
rolled back and skipped until a newer one is published. Every change pushed to
`main` reaches your server within the hour, so leave this off if you'd rather
choose when to update.

```bash
systemctl --user list-timers headroom-update.timer   # next check
bash ~/headroom/update.sh --disable-auto             # turn it off
```

Your config and history are stored outside the code directory, so updates keep
them.

If you first copied the files by SFTP and `git pull` complains about local
changes, make the copy match GitHub exactly (this keeps your config, history
and `.venv`, but discards any edits made to the code on the server):

```bash
git config core.fileMode false
git fetch && git reset --hard origin/main
```

## Uninstalling

```bash
bash ~/headroom/update.sh --disable-auto
systemctl --user disable --now headroom
rm ~/.config/systemd/user/headroom.service
systemctl --user daemon-reload
rm -f ~/.apps/nginx/proxy.d/headroom.conf && app-nginx restart
rm -rf ~/headroom ~/.config/headroom ~/.local/share/headroom
```
