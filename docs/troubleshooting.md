# Troubleshooting

## slskd web UI does not answer, connection reset

Expected on the **first** start. slskd scans every shared directory before it starts the web
server; with ~40k files on NTFS this took ~15 minutes. Check progress:

```bash
docker logs -f slskd | grep -E "Scanned|Starting shared file scan|Found .* shared directories"
```

The log line `Listening for HTTP requests` appears early but the socket does not exist yet.
Once the scan finishes:

```bash
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:5030/
```

Later starts load the share cache and are fast.

## slskd does not log in

```bash
curl -s -H "X-API-Key: $SLSKD_API_KEY" http://127.0.0.1:5030/api/v0/application \
  | python3 -m json.tool | grep -A6 server
```

- `isConnected: false` + `"no-connect" option is enabled` → the `flags.no_connect` block is
  still in `config/slskd/slskd.yml`. Run `scripts/set-soulseek-credentials.sh` or delete the
  block and restart.
- `isLoggedIn: false` with a connection → wrong username/password. Do not hammer the login:
  the Soulseek server bans repeated failures.

## Nothing downloads

In order:

1. slskd connected? `scripts/musicctl.py queue` prints `connected=True loggedIn=True`.
2. Shares scanned? `curl -H "X-API-Key: $SLSKD_API_KEY" .../api/v0/shares` should show the
   library with tens of thousands of files.
3. Album monitored? `scripts/musicctl.py list` — the request must be `·` (no files) and in the
   registry (`config/requested.json`).
4. soularr working? `docker logs --tail 100 soularr` should show `Checking for Quality: flac ...`
   and either `SUCCESSFUL MATCH` or `Failed to enqueue`.
5. `Failed to enqueue` for every release → track-count mismatch. soularr requires *all* tracks
   of the selected release to match a single remote folder. Try a different edition by adding
   the release explicitly, or relax `minimum_filename_match_ratio` slightly (0.75).

## Lidarr re-imports the whole library every day

Lidarr 3's scheduled **Rescan Folders** task (every `1440` minutes) runs
`RescanFoldersCommand` with `AddNewArtists = true`; it walks every root folder and adds every
artist it finds. There is no configuration flag and the API does not allow changing the task
(`PUT /api/v1/system/task/{id}` returns 405); the interval is re-seeded from code on every
startup, so editing `ScheduledTasks` in the DB does not survive a restart.

The only reliable fix is to keep Lidarr's root folder **dedicated** to music Lidarr owns. Do not
add your pre-existing collection as a root folder. Plex can scan both folders in the same
library; slskd can share both.

If it already happened: stop `soularr`, let the scan finish or stop Lidarr, then remove the
auto-created artists with `deleteFiles=false` (files are never touched) and re-check that the
library file count and size are unchanged. `guard.py` keeps everything unmonitored in the
meantime, so nothing downloads.

## Lidarr queue exploded after adding the root folder

On Lidarr 3, adding a root folder can start a full library import that creates artists and
monitors every album. Stop the bleed:

```bash
docker stop soularr lidarr
cd config/lidarr
cp lidarr.db "lidarr.db.bak-$(date +%s)"
python3 -c "import sqlite3;c=sqlite3.connect('lidarr.db');c.execute('delete from Commands');c.commit()"
docker start lidarr
```

Then remove the auto-created artists **without touching files**:

```bash
curl -X DELETE -H "X-Api-Key: $LIDARR_API_KEY" \
  "http://127.0.0.1:8686/api/v1/artist/<id>?deleteFiles=false&addImportExclusion=false"
```

Keep `deleteFiles=false`. Verify the library file count and size before and after.

## Files downloaded but never imported

- Both Lidarr and soularr must see the download directory at the same path (`/downloads`).
- Check ownership: `PUID`/`PGID` must be able to read `/downloads` and write `/music`.
- Lidarr log: `docker logs lidarr | grep -E "ImportDecisionMaker|ImportApprovedTracks|Import failed"`.
- A manual retry: `POST /api/v1/command {"name":"DownloadedAlbumsScan","path":"/downloads/<folder>"}`.

## Plex does not show the new album

- The Lidarr → Plex notification needs `mapFrom` (`/music`) and `mapTo` (Plex's path).
- Test the connection in Lidarr's UI; a bad token returns 401.
- Force a path-scoped scan:

```bash
curl "http://127.0.0.1:32400/library/sections/<id>/refresh?path=<plex-path-to-album>&X-Plex-Token=<token>"
```

- Verify in Plex's DB (copy it first — the live DB is locked):

```bash
sqlite3 /tmp/plex.db "select mi.title, mi.year, p.title from metadata_items mi
  join metadata_items p on p.id = mi.parent_id
  where mi.metadata_type = 9 and mi.title like '%<album>%';"
```

## The guard unmonitored something I wanted

That is the design: only albums in `config/requested.json` that are still incomplete stay
monitored. Request it with `scripts/musicctl.py add "Artist - Album"`. If you prefer to add
things in Lidarr's UI, remove the guard cron or add an exception.
