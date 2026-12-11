# musicclub

[![CI](https://github.com/oVservant/musicclub/actions/workflows/ci.yml/badge.svg)](https://github.com/oVservant/musicclub/actions/workflows/ci.yml)

**Ask for an album in chat; get FLAC in Plex.** A small, headless pipeline that turns
Soulseek into a music acquisition queue with quality preferences — without letting a media
manager touch or re-download the library you already curate.

```
             musicctl add "Artist - Album"
                          │
                          ▼
   ┌──────────┐   wanted   ┌──────────┐   search/enqueue   ┌────────┐
   │  Lidarr  │───────────▶│ soularr  │───────────────────▶│ slskd  │
   │ (ledger) │            │ (bridge) │                    │(client)│
   └──────────┘            └──────────┘                    └────┬───┘
        ▲                                                      │ FLAC / MP3-320
        │ import (move)                                        ▼
   ┌────┴─────┐   scan    ┌──────────────────────┐      ┌──────────────┐
   │   Plex   │◀──────────│  music library (HDD) │◀─────│ downloads    │
   │ (library)│           │  shared with slskd   │      │ (SSD, temp)  │
   └──────────┘           └──────────────────────┘      └──────────────┘
        ▲
        │ unmonitor anything not requested (cron)
   ┌────┴─────┐
   │ guard.py │
   └──────────┘
```

## Why

Soulseek still has the deepest catalogue for album-oriented music — bootlegs, rips, editions
that never show up on public trackers. The pieces exist, but the glue is missing:

- **slskd** is a great headless Soulseek client, but it has no notion of "wanted albums".
- **Lidarr** knows what you want, but its import/indexer model is built for Usenet/torrents.
- **soularr** bridges the two — but by default it will happily process every monitored album,
  including the hundreds a library scan can create.

This repo is the missing glue: a request ledger, a format preference (FLAC first, MP3 320
fallback), a downloads-on-SSD → library-on-HDD flow, a Plex duplicate check, and a guard that
makes "download only what I asked for" an enforced invariant instead of a hope.

## Features

- **FLAC first**: `flac 24/192` → `flac 16/44.1` → any `flac` → `mp3 320`. Bare `mp3` is
  deliberately excluded.
- **Two-tier storage**: in-progress downloads on a fast disk; completed albums are moved to the
  big library disk by Lidarr's import.
- **Shares read-only**: slskd mounts the library `:ro`. It only needs to read it for sharing,
  so a client bug cannot damage the collection.
- **No library takeover**: Lidarr owns a **dedicated** library root and nothing else. Your
  existing collection stays under Plex's control; point Plex at both folders if you want them in
  the same library. Lidarr 3's daily `Rescan Folders` task imports every artist it finds under a
  root folder (`AddNewArtists=true`), so the root must not be your legacy library.
- **Duplicate check against Plex** before adding anything.
- **Request-only guard**: a cron job unmonitors every album that was not explicitly requested,
  and unmonitors completed requests so deleting something in Plex does not trigger a re-download.
- **Runs entirely headless** in Docker; web UIs are optional.

## Requirements

- Docker + Docker Compose v2
- A Soulseek account (create one with the official client — slskd cannot register accounts)
- Plex (or any player) scanning the library directory
- Two paths: a fast disk for downloads and the library disk (a dedicated folder under it)
- Python 3.9+ on the host for the helper scripts (no third-party packages required)

## Quick start

### 1. Clone and set paths

```bash
git clone https://github.com/oVservant/musicclub.git /srv/musicclub
cd /srv/musicclub

cp .env.example .env
${EDITOR:-nano} .env          # MUSIC_LIBRARY, DOWNLOAD_DIR, PUID/PGID, TZ
```

`MUSIC_LIBRARY` is a **dedicated** folder Lidarr will own (create it empty). `DOWNLOAD_DIR` is
the fast disk for in-progress downloads. Both are host paths; create them and export the file:

```bash
set -a; . ./.env; set +a
mkdir -p "$MUSIC_LIBRARY" "$DOWNLOAD_DIR/incomplete"
```

### 2. Create configs and secrets

```bash
cp config/slskd/slskd.yml.example config/slskd/slskd.yml
cp config/soularr/config.ini.example config/soularr/config.ini
cp config/requested.json.example config/requested.json
chmod 600 config/slskd/slskd.yml config/soularr/config.ini
```

Generate three random values for slskd (web password, JWT key, API key):

```bash
python3 - <<'PY'
import secrets
print("web password:", secrets.token_urlsafe(24))
print("jwt key     :", secrets.token_urlsafe(48))
print("api key     :", secrets.token_urlsafe(32))
PY
```

Fill `config/slskd/slskd.yml` with those values:

- `web.authentication.username` / `.password` — the web UI login (template user: `musicclub`)
- `web.authentication.jwt.key` — the JWT key
- `web.authentication.api_keys.soularr.key` — the same API key you will paste into soularr
- `soulseek.username` / `soulseek.password` — or leave the placeholders and use the script in
  step 4

### 3. Start slskd and Lidarr

```bash
docker compose up -d slskd lidarr
docker compose logs -f slskd
```

> **First start is slow.** slskd scans the share tree before it starts the web server. With
> ~40k files on an NTFS disk this took about 15 minutes. The log says *"Listening for HTTP
> requests"* early, but the socket does not exist until the scan finishes — `curl` gets
> `connection reset`. This is expected; later starts use the cache and are fast.

### 4. Load the Soulseek credentials

```bash
scripts/set-soulseek-credentials.sh
```

It asks for username/password with hidden input, writes them to `slskd.yml`, removes the
`no_connect` flag and restarts slskd. Open `http://<host>:5030`, log in with the web credentials
from step 2, and check that the client is connected and the share scan is running.

### 5. Configure Lidarr (`http://<host>:8686`)

1. **Settings → Media Management → Root Folder**: add `/music` (the container path of
   `MUSIC_LIBRARY`). Use a **dedicated folder**: Lidarr 3's daily `Rescan Folders` task has
   `AddNewArtists=true`, so pointing this at a pre-existing collection will import every artist
   under it. If you already have a library, keep it out of this root and let Plex scan both
   folders.
2. **Settings → Profiles**: create a quality profile named exactly **`FLAC > MP3-320`** with
   `FLAC 24bit`, `FLAC` and `MP3-320` allowed, cutoff `FLAC`, upgrades off.
3. **Settings → Connect → Plex Media Server**: host `host.docker.internal`, port `32400`,
   your Plex token, **Map Paths From** `/music`, **Map Paths To** the path Plex sees (e.g.
   `/data/music`), *Update Library* on. Without the mapping Plex receives a path it does not
   know and silently refreshes nothing. The token is in Plex Web → any item → `⋯` → *Get Info* →
   *View XML*: copy the `X-Plex-Token=...` value from the URL.
4. **Plex**: add `MUSIC_LIBRARY` as an additional folder of your existing Music library
   (*Manage → Libraries → Edit → Add folders*). Existing music stays where it is; new requests
   land in the dedicated root and appear in the same Plex library.

### 6. Connect soularr

```bash
grep -oP '(?<=<ApiKey>)[^<]+' config/lidarr/config.xml   # Lidarr key
grep -A3 'api_keys:' config/slskd/slskd.yml              # slskd key
```

Put the Lidarr key in `[Lidarr] api_key` and the slskd key in `[Slskd] api_key` of
`config/soularr/config.ini`, then:

```bash
docker compose up -d soularr
docker compose logs -f soularr
```

### 7. Verify the installation

```bash
scripts/doctor.py
```

It checks the env paths, Lidarr (root folder, quality profile, Plex notification), slskd
(connection and shared files), the guard cron and the Plex DB. Fix every `[fail]` before
requesting music; `[warn]` lines are optional features. A healthy install looks like this:

```
musicclub doctor

[ok]   MUSIC_LIBRARY: /mnt/disk/MusicClub
[ok]   DOWNLOAD_DIR: /srv/musicclub/downloads
[ok]   request registry: 0 album(s)
[ok]   Lidarr 3.1.6 at http://127.0.0.1:8686/api/v1
[ok]   root folder /music exists
[ok]   quality profile 'FLAC > MP3-320'
[ok]   Plex notification (mapping /music -> /data/music)
[ok]   slskd 0.26.2 connected and logged in
[ok]   sharing 12,345 files in 1 directory
[ok]   guard cron installed
[ok]   Plex DB readable: /var/lib/plexmediaserver/.../com.plexapp.plugins.library.db

11 ok, 0 warnings, 0 failures
```

### 8. Install the guard cron

```bash
crontab -e
*/2 * * * * cd /srv/musicclub && /usr/bin/python3 scripts/guard.py >> config/guard.log 2>&1
```

`doctor.py` warns until this entry exists. If your distro does not ship `/usr/bin/python3`, use
the path printed by `command -v python3`.

Optional: set `PLEX_DB` in `.env` to Plex's `com.plexapp.plugins.library.db` so `musicctl add`
refuses albums you already own.


## Daily use

```bash
scripts/musicctl.py add "Hawkwind - Doremi Fasol Latido"   # request
scripts/musicctl.py list                                    # what is monitored
scripts/musicctl.py status                                  # missing + Lidarr queue
scripts/musicctl.py queue                                   # slskd transfers
```

`soularr` polls every `SCRIPT_INTERVAL` seconds (default 300). It searches slskd, downloads to
`/downloads`, renames the folder, then asks Lidarr to scan that folder. Lidarr moves the files
into the library and notifies Plex.

## The guard (why nothing downloads by itself)

`config/requested.json` is the whitelist. `musicctl add` writes the album there **before**
monitoring it. `scripts/guard.py` runs every 2 minutes and enforces:

- an album is monitored only if it is in the registry **and still incomplete**;
- an artist is monitored only while one of its requested albums is incomplete;
- every artist gets `monitorNewItems = none`.

Consequences:

- a library scan, a metadata refresh or an import list cannot start downloads;
- once an album is complete it is unmonitored, so **deleting it from Plex will not re-download
  it** — ask for it again if you want it back;
- adding something manually in Lidarr's UI will be unmonitored within two minutes. Requests go
  through `musicctl` (or your chat front-end).

`DRY_RUN=1 scripts/guard.py` prints what it would change.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `MUSIC_LIBRARY` | — | host path of the dedicated library root Lidarr owns; Plex scans it, slskd shares it `:ro` |
| `DOWNLOAD_DIR` | — | host path on the fast disk for in-progress downloads |
| `PUID` / `PGID` | `1000` | owner of the container processes |
| `SLSKD_WEB_PORT` / `LIDARR_PORT` / `SOULARR_PORT` | `5030` / `8686` / `8265` | host ports mapped to the web UIs |
| `SLSKD_PEER_PORT` | `50300` | incoming Soulseek connections (forward it on your router if you can) |
| `SCRIPT_INTERVAL` | `300` | seconds between soularr cycles |
| `TZ` | `Etc/UTC` | timezone |
| `LIDARR_URL` | `http://127.0.0.1:8686/api/v1` | Lidarr API |
| `SLSKD_URL` | `http://127.0.0.1:5030/api/v0` | slskd API |
| `LIDARR_API_KEY` | from `config.xml` | override key lookup |
| `SLSKD_API_KEY` | from `slskd.yml` | override key lookup |
| `REQUESTED_JSON` | `config/requested.json` | guard whitelist |
| `PLEX_DB` | unset | enables the duplicate check |
| `QUALITY_PROFILE` | `FLAC > MP3-320` | Lidarr profile name used for new artists |
| `LIDARR_ROOT` | `/music` | root folder path inside Lidarr |

Helper scripts read `.env` automatically.

## Design notes and sharp edges

- **Downloads and library are different filesystems.** Import is a copy + delete, not an
  instant rename. That is fine and intentional: downloads live on the SSD, the library on the
  big disk.
- **Never start slskd with placeholder credentials.** A placeholder login can land in a real
  account and share your library through it. The shipped template starts with
  `flags.no_connect: true`; the credentials script removes it once real values are in.
- **slskd and `PUID`/`PGID`.** The official image refuses to start if `PUID`/`PGID` are set
  *and* the container runs as `user:`. Pick one — this compose file uses `user:`.
- **`allowed_filetypes` is ordered.** It is a priority list, not a set.
- **Plex notification needs `mapFrom`/`mapTo`.** Lidarr's path (`/music/...`) is not Plex's.
- **Lidarr 3 imports new artists on every root-folder rescan.** The scheduled `Rescan Folders`
  task builds `RescanFoldersCommand` with `AddNewArtists = true` and runs daily. There is no
  setting or API to disable it (the interval is re-seeded at startup), so the only reliable fix
  is a dedicated root folder. If you also want to share your legacy library on Soulseek, mount
  it read-only into slskd and add it to `shares.directories` — but keep it out of Lidarr.
- **A full library import is not required.** Without it Lidarr does not know your existing
  albums; the Plex check covers duplicates. That is the intended trade-off here.

More diagnostics in [docs/troubleshooting.md](docs/troubleshooting.md).

## Tests

Two kinds, both in `tests/`:

- **Property tests** (`test_norm.py`): Hypothesis generates arbitrary text and checks the
  duplicate-check key is stable — idempotent, case/accent/punctuation-insensitive, and it keeps
  non-Latin scripts instead of erasing them.
- **Model-based test** (`test_guard_model.py`): a fake Lidarr (albums, track stats, artists) is
  driven through random sequences of requests, completed downloads, Plex deletions and UI
  meddling. After every guard run it asserts the request-only invariant, that a delivered album
  is never monitored again, and that a second run changes nothing.

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
pytest -q
```

The suite is written to fail on planted bugs: reverting the accent normalization breaks 4
tests, and dropping the `delivered` check breaks 2.

## Repo layout

```
docker-compose.yml              slskd + Lidarr + soularr
config/slskd/slskd.yml.example  client, shares, API key
config/soularr/config.ini.example  format priority and bridge settings
config/requested.json.example   empty request registry
scripts/musicctl.py             request CLI: add / lookup / list / status / queue
scripts/guard.py                enforces "download only what was requested" (cron)
scripts/doctor.py               installation checks
scripts/set-soulseek-credentials.sh
tests/                          Hypothesis property and model tests
docs/troubleshooting.md
```

## FAQ

**Do I need to import my existing library into Lidarr?**
No. Lidarr only needs to know about albums you request. The duplicate check reads Plex's
database instead. Importing a big collection into Lidarr triggers mass monitoring and is the
reason for the dedicated library root.

**Do I need Plex?**
Plex provides the library UI and the automatic refresh after import. Any player can read
`MUSIC_LIBRARY`, but steps 5.3/5.4 and the duplicate check are Plex-specific. Without Plex,
skip them and refresh your player manually.

**Does `guard.py` delete files?**
Never. It only changes Lidarr's `monitored` flags. Nothing touches the filesystem.

**Can I add albums from Lidarr's UI instead of the CLI?**
It will be unmonitored within two minutes, by design. Use `musicctl add` (or a chat front-end
that calls it).

**An album never downloads.**
Run `scripts/doctor.py`, then read `docker logs soularr`. The usual cause is that no remote
folder contains every track of the selected release; see
[docs/troubleshooting.md](docs/troubleshooting.md).

**Can I queue several albums?**
Yes. soularr processes up to `number_of_albums_to_grab` (default 5) per cycle, every
`SCRIPT_INTERVAL` seconds (default 300).

## Tested with

- slskd `0.26.2`
- Lidarr `3.1.6.5079` (Lidarr 3)
- soularr image `mrusse08/soularr:latest`
- Plex Media Server with a Music library
- Docker Compose v2 on Linux

Not tested on Windows or macOS hosts; paths, permissions and cron differ.

## Legal

Soulseek is a peer-to-peer file-sharing network. Use this stack only for content you are
legally allowed to download and share, and respect the network's rules (sharing is expected;
many users will not upload to leechers). The authors do not condone copyright infringement.
This project is not affiliated with Soulseek, slskd, Lidarr, soularr or Plex.

## License

MIT — see [LICENSE](LICENSE). The container images pulled by the compose file keep their own
licenses (slskd is AGPL-3.0, Lidarr and soularr are GPL-3.0); they are not bundled here.
