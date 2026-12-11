#!/usr/bin/env python3
"""musicctl — on-demand music requests for the Musicclub stack.

Lidarr is only the request ledger; Plex owns the library. This CLI:
  - looks up albums on MusicBrainz (through Lidarr)
  - refuses albums that already exist in the Plex library (optional DB check)
  - adds the artist with monitoring OFF and monitors only the requested album
  - registers the request so guard.py keeps everything else unmonitored

Env vars (all optional):
  MUSICCLUB_HOME      repo/deploy root (default: parent of this script)
  LIDARR_URL          default http://127.0.0.1:8686/api/v1
  LIDARR_API_KEY      if unset, read from LIDARR_API_KEY_FILE
  LIDARR_KEY_FILE     default $MUSICCLUB_HOME/config/lidarr/config.xml
  SLSKD_URL           default http://127.0.0.1:5030/api/v0
  SLSKD_API_KEY       if unset, read from SLSKD_CONFIG_YML
  SLSKD_CONFIG_YML    default $MUSICCLUB_HOME/config/slskd/slskd.yml
  LIDARR_ROOT         default /music
  QUALITY_PROFILE     default "FLAC > MP3-320"
  METADATA_PROFILE    default "Standard"
  REQUESTED_JSON      default $MUSICCLUB_HOME/config/requested.json
  PLEX_DB             Plex library DB for duplicate checks (optional)
"""

import argparse
import difflib
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HOME = Path(os.environ.get("MUSICCLUB_HOME", Path(__file__).resolve().parent.parent))


def _load_dotenv():
    """Load KEY=value pairs from $MUSICCLUB_HOME/.env without overriding real env."""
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

LIDARR = os.environ.get("LIDARR_URL", "http://127.0.0.1:8686/api/v1").rstrip("/")
SLSKD = os.environ.get("SLSKD_URL", "http://127.0.0.1:5030/api/v0").rstrip("/")
ROOT = os.environ.get("LIDARR_ROOT", "/music")
QUALITY_PROFILE = os.environ.get("QUALITY_PROFILE", "FLAC > MP3-320")
METADATA_PROFILE = os.environ.get("METADATA_PROFILE", "Standard")
REGISTRY = Path(os.environ.get("REQUESTED_JSON", HOME / "config" / "requested.json"))
PLEX_DB = Path(os.environ["PLEX_DB"]) if os.environ.get("PLEX_DB") else None


# ── credentials ──────────────────────────────────────────────────────────────

def lidarr_key():
    if os.environ.get("LIDARR_API_KEY"):
        return os.environ["LIDARR_API_KEY"]
    path = Path(os.environ.get("LIDARR_KEY_FILE", HOME / "config" / "lidarr" / "config.xml"))
    if not path.exists():
        sys.exit(f"Lidarr API key not found: {path}\nStart Lidarr first, or set LIDARR_API_KEY.")
    match = re.search(r"<ApiKey>([^<]+)</ApiKey>", path.read_text())
    if not match:
        sys.exit(f"No <ApiKey> in {path}; is Lidarr fully started?")
    return match.group(1)


def slskd_key():
    if os.environ.get("SLSKD_API_KEY"):
        return os.environ["SLSKD_API_KEY"]
    path = Path(os.environ.get("SLSKD_CONFIG_YML", HOME / "config" / "slskd" / "slskd.yml"))
    if not path.exists():
        sys.exit(f"slskd config not found: {path}\nCopy config/slskd/slskd.yml.example first.")
    text = path.read_text()
    try:
        import yaml
        data = yaml.safe_load(text) or {}
        keys = (((data.get("web") or {}).get("authentication") or {}).get("api_keys") or {})
        for value in keys.values():
            if isinstance(value, dict) and value.get("key"):
                return value["key"]
    except Exception:
        pass
    lines, in_block = text.splitlines(), False
    for line in lines:
        if re.match(r"\s*api_keys:\s*$", line):
            in_block = True
            continue
        if in_block:
            m = re.match(r"\s*key:\s*(\S+)", line)
            if m:
                return m.group(1)
            if line.strip() and not line.startswith((" ", "\t")):
                break
    sys.exit(f"No SLSKD_API_KEY and no api key in {path}")


# ── http ─────────────────────────────────────────────────────────────────────

def api(base, key, path, method="GET", payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        base + path, data=data, method=method,
        headers={"X-Api-Key": key, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            body = r.read().decode()
            return r.status, (json.loads(body) if body else None)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def lidarr(path, method="GET", payload=None):
    return api(LIDARR, lidarr_key(), path, method, payload)


# ── profiles ─────────────────────────────────────────────────────────────────

def resolve_id(kind, wanted):
    _, rows = lidarr(f"/{kind}")
    if not rows:
        sys.exit(f"Lidarr returned no {kind} entries")
    for row in rows:
        if row["name"].lower() == wanted.lower():
            return row["id"]
    names = ", ".join(r["name"] for r in rows)
    sys.exit(f"No {kind} named {wanted!r}. Available: {names}")


# ── Plex duplicate check ─────────────────────────────────────────────────────

def plex_albums():
    tmp = Path(tempfile.mkdtemp(prefix="plexdb-"))
    con = None
    try:
        for suffix in ("", "-wal"):
            src = Path(str(PLEX_DB) + suffix)
            if src.exists():
                shutil.copy2(src, tmp / ("library.db" + suffix))
        con = sqlite3.connect(tmp / "library.db")
        return con.execute(
            "select mi.title, mi.year, p.title from metadata_items mi "
            "join metadata_items p on p.id = mi.parent_id "
            "where mi.metadata_type = 9"
        ).fetchall()
    finally:
        if con:
            con.close()
        shutil.rmtree(tmp, ignore_errors=True)


def norm(value):
    """Case/accent/punctuation-insensitive key used for fuzzy matching."""
    text = unicodedata.normalize("NFKD", value or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.casefold().replace("&", " and ")
    return "".join(ch for ch in text if ch.isalnum())


def in_plex(artist, album):
    if not PLEX_DB:
        return None
    if not PLEX_DB.exists():
        print(f"(!) PLEX_DB set but missing: {PLEX_DB}. Duplicate check skipped.")
        return None
    target = norm(f"{artist} {album}")
    for title, year, plex_artist in plex_albums():
        if not title or not plex_artist:
            continue
        score = difflib.SequenceMatcher(None, target, norm(f"{plex_artist} {title}")).ratio()
        if score >= 0.86:
            return f"{plex_artist} — {title} ({year or 'n/a'})"
    return None


# ── registry ─────────────────────────────────────────────────────────────────

def load_registry():
    if REGISTRY.exists():
        return json.loads(REGISTRY.read_text())
    return {"albums": {}}


def register_album(album, artist_id):
    reg = load_registry()
    key = str(album["id"])
    entry = reg.setdefault("albums", {}).get(key, {})
    entry.update({
        "artistId": artist_id,
        "artist": (album.get("artist") or {}).get("artistName", ""),
        "title": album["title"],
        "added": time.strftime("%Y-%m-%d"),
        # an explicit request re-arms an album that guard.py had marked delivered
        "delivered": False,
    })
    reg["albums"][key] = entry
    REGISTRY.parent.mkdir(parents=True, exist_ok=True)
    REGISTRY.write_text(json.dumps(reg, indent=2, ensure_ascii=False) + "\n")


# ── commands ─────────────────────────────────────────────────────────────────

def album_label(a):
    artist = (a.get("artist") or {}).get("artistName", "?")
    return f"{artist} — {a.get('title')} ({(a.get('releaseDate') or '')[:4]})"


def best_album(results, query):
    q = norm(query)
    best, score = None, 0.0
    for a in results:
        artist = (a.get("artist") or {}).get("artistName", "")
        candidate = norm(f"{artist} {a.get('title', '')}")
        s = difflib.SequenceMatcher(None, q, candidate).ratio()
        if s > score:
            best, score = a, s
    return best, score


def cmd_lookup(args):
    st, rows = lidarr(f"/album/lookup?term={urllib.parse.quote(args.query)}")
    if st != 200:
        sys.exit(f"lookup failed ({st}): {str(rows)[:300]}")
    if not rows:
        sys.exit("No results on MusicBrainz.")
    for a in rows[:10]:
        print(f"{album_label(a)}  [{a['foreignAlbumId']}]")


def find_artist(foreign_id):
    st, rows = lidarr("/artist")
    for a in rows or []:
        if a.get("foreignArtistId") == foreign_id:
            return a
    return None


def cmd_add(args):
    st, rows = lidarr(f"/album/lookup?term={urllib.parse.quote(args.query)}")
    if st != 200 or not rows:
        sys.exit(f"lookup failed ({st}) or no results")
    album, score = best_album(rows, args.query)
    if not album or score < 0.45:
        print("Not sure which one you mean. Candidates:")
        cmd_lookup(args)
        sys.exit(1)
    artist = album["artist"]
    print(f"Selected: {album_label(album)}  (match {score:.0%})")

    if not args.force:
        existing = in_plex(artist["artistName"], album["title"])
        if existing:
            print(f"Already in Plex: {existing}")
            print("Nothing to do. Use --force to add a second copy anyway.")
            return

    found = find_artist(artist["foreignArtistId"])
    if found:
        artist_id = found["id"]
        print(f"Artist already in Lidarr (id {artist_id}).")
        if not found.get("monitored"):
            found["monitored"] = True
            lidarr(f"/artist/{artist_id}", "PUT", found)
    else:
        payload = {
            "artistName": artist["artistName"],
            "foreignArtistId": artist["foreignArtistId"],
            "qualityProfileId": resolve_id("qualityprofile", QUALITY_PROFILE),
            "metadataProfileId": resolve_id("metadataprofile", METADATA_PROFILE),
            "rootFolderPath": ROOT,
            "monitored": True,
            "monitorNewItems": "none",
            "addOptions": {"monitor": "none", "searchForMissingAlbums": False},
            "tags": [],
        }
        st, created = lidarr("/artist", "POST", payload)
        if st >= 300:
            sys.exit(f"Could not add artist ({st}): {str(created)[:500]}")
        artist_id = created["id"]
        print(f"Artist added (id {artist_id}).")
        lidarr("/command", "POST", {"name": "RefreshArtist", "artistId": artist_id})

    target = None
    for _ in range(30):
        _, albums = lidarr(f"/album?artistId={artist_id}")
        for a in albums or []:
            if a.get("foreignAlbumId") == album["foreignAlbumId"]:
                target = a
                break
        if target:
            break
        time.sleep(2)
    if not target:
        sys.exit("Artist added but the album is not there yet; retry in a minute.")

    # register before monitoring so guard.py cannot race us
    register_album(target, artist_id)
    if not target.get("monitored"):
        target["monitored"] = True
        st, out = lidarr(f"/album/{target['id']}", "PUT", target)
        if st >= 300:
            sys.exit(f"Could not monitor album ({st}): {str(out)[:400]}")
    print(f"Album monitored: {album_label(target)} (id {target['id']}).")
    print("soularr will search Soulseek within its interval; then Lidarr imports to "
          f"{ROOT} and Plex refreshes.")


def cmd_list(args):
    _, artists = lidarr("/artist")
    for a in artists or []:
        _, albums = lidarr(f"/album?artistId={a['id']}")
        monitored = [x for x in (albums or []) if x.get("monitored")]
        print(f"{a['artistName']} (id {a['id']}) — {len(monitored)} monitored")
        for x in monitored:
            stats = x.get("statistics") or {}
            mark = "✓" if x.get("monitored") and stats.get("trackFileCount") else "·"
            print(f"   {mark} {(x.get('releaseDate') or '')[:4]} {x['title']}")


def cmd_status(args):
    st, wanted = lidarr("/wanted/missing?page=1&pageSize=50&sortKey=releaseDate&sortDirection=descending")
    if st == 200:
        print(f"Monitored missing albums: {wanted.get('totalRecords', 0)}")
        for x in wanted.get("records", [])[:15]:
            print(f"   {album_label(x)}")
    st, queue = lidarr("/queue?page=1&pageSize=50")
    if st == 200:
        records = queue.get("records", [])
        print(f"Lidarr queue: {len(records)}")
        for x in records[:10]:
            print(f"   {x.get('title')} — {x.get('status')}")


def cmd_queue(args):
    key = slskd_key()
    st, app = api(SLSKD, key, "/application")
    if st == 200:
        server = app.get("server", {})
        print(f"slskd: connected={server.get('isConnected')} loggedIn={server.get('isLoggedIn')}")
    st, data = api(SLSKD, key, "/transfers/downloads")
    if st != 200:
        sys.exit(f"slskd API {st}: {str(data)[:300]}")
    rows = []
    for user in data or []:
        for directory in user.get("directories", []):
            for f in directory.get("files", []):
                rows.append((f.get("state", ""), f.get("percentComplete", 0),
                             f["filename"].rsplit("\\", 1)[-1]))
    if not rows:
        print("No downloads in slskd.")
    for state, pct, name in sorted(rows)[:20]:
        print(f"   [{state}] {pct:5.1f}%  {name}")


def main():
    parser = argparse.ArgumentParser(description="On-demand music requests (Lidarr + slskd + soularr)")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name, fn, help_text in [
        ("lookup", cmd_lookup, "search MusicBrainz"),
        ("add", cmd_add, "add artist + monitor one album"),
        ("list", cmd_list, "list artists and monitored albums"),
        ("status", cmd_status, "missing albums and Lidarr queue"),
        ("queue", cmd_queue, "slskd downloads"),
    ]:
        sp = sub.add_parser(name, help=help_text)
        if name in ("lookup", "add"):
            sp.add_argument("query")
        if name == "add":
            sp.add_argument("--force", action="store_true", help="add even if already in Plex")
        sp.set_defaults(func=fn)
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
