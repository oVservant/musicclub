# musicclub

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

```bash
git clone https://github.com/oVservant/musicclub.git /srv/musicclub
cd /srv/musicclub

cp .env.example .env
$EDITOR .env                        # MUSIC_LIBRARY, DOWNLOAD_DIR, PUID/PGID, TZ

cp config/slskd/slskd.yml.example config/slskd/slskd.yml
cp config/soularr/config.ini.example config/soularr/config.ini
cp config/requested.json.example config/requested.json

mkdir -p "$DOWNLOAD_DIR/incomplete"
chmod 600 config/slskd/slskd.yml config/soularr/config.ini
```

Fill `config/slskd/slskd.yml`:

- `web.authentication.password` and `jwt.key` — any long random strings
- `web.authentication.api_keys.soularr.key` — a long random string (soularr will use it)
- Soulseek username/password — or leave the placeholders and run
  `scripts/set-soulseek-credentials.sh`, which prompts with hidden input and removes the
  `no_connect` flag.

Start the stack:

```bash
docker compose up -d slskd lidarr
docker compose logs -f slskd
```

> **First start is slow.** slskd scans the share tree before it starts the web server. With
> ~40k files on an NTFS disk this took about 15 minutes. The log says *"Listening for HTTP
> requests"* early, but the socket does not exist until the scan finishes — `curl` gets
> `connection reset`. This is expected; later starts use the cache and are fast.

Then configure Lidarr (`http://<host>:8686`):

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
   know and silently refreshes nothing.
4. **Plex**: add `MUSIC_LIBRARY` as an additional folder of your existing Music library
   (*Manage → Libraries → Edit → Add folders*). Existing music stays where it is; new requests
   land in the dedicated root and appear in the same Plex library.

Get the two API keys and fill `config/soularr/config.ini`:

```bash
grep -oP '(?<=<ApiKey>)[^<]+' config/lidarr/config.xml   # Lidarr
grep -A2 'api_keys:' config/slskd/slskd.yml              # slskd
docker compose up -d soularr
```

Install the guard so nothing outside the request list can ever download:

```bash
crontab -e
*/2 * * * * cd /srv/musicclub && /usr/bin/python3 scripts/guard.py >> config/guard.log 2>&1
```

Optionally point `PLEX_DB` in `.env` at Plex's `com.plexapp.plugins.library.db` so
`musicctl add` can refuse albums you already own.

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
| `MUSIC_LIBRARY` | — | library path on the host (Plex scans it, slskd shares it `:ro`) |
| `DOWNLOAD_DIR` | — | fast disk for in-progress downloads |
| `PUID` / `PGID` | `1000` | container user |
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

## Legal

Soulseek is a peer-to-peer file-sharing network. Use this stack only for content you are
legally allowed to download and share, and respect the network's rules (sharing is expected;
many users will not upload to leechers). The authors do not condone copyright infringement.
This project is not affiliated with Soulseek, slskd, Lidarr, soularr or Plex.

## License

MIT — see [LICENSE](LICENSE). The container images pulled by the compose file keep their own
licenses (slskd is AGPL-3.0, Lidarr and soularr are GPL-3.0); they are not bundled here.
