#!/usr/bin/env python3
"""guard.py - keep Lidarr from downloading anything that was not requested.

Invariant enforced on every run:

  * an album is monitored only if it is listed in the registry AND not complete yet;
  * an artist is monitored only while one of its requested albums is still incomplete;
  * every artist gets monitorNewItems = none.

Because the library is managed in Plex, a completed album is deliberately left
unmonitored: deleting it from Plex will not trigger a re-download.

Run it from cron every couple of minutes. Exit code 0 means "state is correct";
anything else means Lidarr was unreachable.

Env vars: MUSICCLUB_HOME, LIDARR_URL, LIDARR_API_KEY, LIDARR_KEY_FILE,
REQUESTED_JSON, DRY_RUN=1.
"""

import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

HOME = Path(os.environ.get("MUSICCLUB_HOME", Path(__file__).resolve().parent.parent))


def _load_dotenv():
    path = HOME / ".env"
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        os.environ.setdefault(name.strip(), value.strip().strip('"').strip("'"))


_load_dotenv()

BASE = os.environ.get("LIDARR_URL", "http://127.0.0.1:8686/api/v1").rstrip("/")
REG = Path(os.environ.get("REQUESTED_JSON", HOME / "config" / "requested.json"))
KEY_FILE = Path(os.environ.get("LIDARR_KEY_FILE", HOME / "config" / "lidarr" / "config.xml"))
DRY = os.environ.get("DRY_RUN") == "1"


def key():
    if os.environ.get("LIDARR_API_KEY"):
        return os.environ["LIDARR_API_KEY"]
    if not KEY_FILE.exists():
        sys.exit(
            f"Lidarr API key not found: {KEY_FILE}\n"
            "Start Lidarr first, or set LIDARR_API_KEY / LIDARR_KEY_FILE."
        )
    match = re.search(r"<ApiKey>([^<]+)</ApiKey>", KEY_FILE.read_text())
    if not match:
        sys.exit(f"No <ApiKey> in {KEY_FILE}; is Lidarr fully started?")
    return match.group(1)


def api(k, path, method="GET", payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        BASE + path, data=data, method=method,
        headers={"X-Api-Key": k, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=60) as r:
        body = r.read().decode()
        return json.loads(body) if body else None


def log(message):
    print(f"{datetime.now():%Y-%m-%d %H:%M:%S} {message}")


def main():
    k = key()
    try:
        registry = json.loads(REG.read_text()) if REG.exists() else {"albums": {}}
        albums = api(k, "/album")
        artists = api(k, "/artist")
    except urllib.error.URLError as exc:
        print(f"Lidarr unreachable at {BASE}: {exc}", file=sys.stderr)
        return 1

    by_id = {a["id"]: a for a in albums}

    pending = set()
    for album_id in {int(i) for i in registry.get("albums", {})}:
        album = by_id.get(album_id)
        if not album:
            continue
        stats = album.get("statistics") or {}
        have = stats.get("trackFileCount") or 0
        total = stats.get("trackCount") or 0
        if not (have > 0 and total > 0 and have >= total):
            pending.add(album_id)

    wanted_artists = {
        entry.get("artistId")
        for album_id, entry in registry.get("albums", {}).items()
        if int(album_id) in pending and entry.get("artistId")
    }

    changes = []
    for artist in artists:
        want = artist["id"] in wanted_artists
        if artist.get("monitored") != want or artist.get("monitorNewItems") != "none":
            if not DRY:
                artist["monitored"] = want
                artist["monitorNewItems"] = "none"
                api(k, f"/artist/{artist['id']}", "PUT", artist)
            changes.append(f"artist {artist['artistName']} monitored={want}")

    for album in albums:
        want = album["id"] in pending
        if album.get("monitored") != want:
            if not DRY:
                album["monitored"] = want
                api(k, f"/album/{album['id']}", "PUT", album)
            changes.append(f"album {album['title']} monitored={want}")

    if changes:
        log("; ".join(changes))
    return 0


if __name__ == "__main__":
    sys.exit(main())
