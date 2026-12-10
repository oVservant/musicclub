#!/usr/bin/env python3
"""doctor.py - check a Musicclub installation end to end.

Run it after setup, or whenever a request does not move:

    scripts/doctor.py

Exit code 0 = everything that matters is healthy; 1 = at least one hard failure.
Env vars are the same as musicctl.py / guard.py and are loaded from .env.
"""

import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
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

LIDARR = os.environ.get("LIDARR_URL", "http://127.0.0.1:8686/api/v1").rstrip("/")
SLSKD = os.environ.get("SLSKD_URL", "http://127.0.0.1:5030/api/v0").rstrip("/")
ROOT = os.environ.get("LIDARR_ROOT", "/music")
QUALITY = os.environ.get("QUALITY_PROFILE", "FLAC > MP3-320")
KEY_FILE = Path(os.environ.get("LIDARR_KEY_FILE", HOME / "config" / "lidarr" / "config.xml"))
SLSKD_YML = Path(os.environ.get("SLSKD_CONFIG_YML", HOME / "config" / "slskd" / "slskd.yml"))
REGISTRY = Path(os.environ.get("REQUESTED_JSON", HOME / "config" / "requested.json"))

results = []


def add(state, message):
    results.append((state, message))


def ok(message):
    add("ok", message)


def warn(message):
    add("warn", message)


def fail(message):
    add("fail", message)


def get(url, header, value):
    req = urllib.request.Request(url, headers={header: value})
    with urllib.request.urlopen(req, timeout=20) as response:
        body = response.read().decode()
        return json.loads(body) if body else None


def lidarr_key():
    if os.environ.get("LIDARR_API_KEY"):
        return os.environ["LIDARR_API_KEY"]
    if not KEY_FILE.exists():
        raise RuntimeError(f"{KEY_FILE} not found (is Lidarr running? set LIDARR_API_KEY?)")
    match = re.search(r"<ApiKey>([^<]+)</ApiKey>", KEY_FILE.read_text())
    if not match:
        raise RuntimeError(f"no <ApiKey> in {KEY_FILE}")
    return match.group(1)


def slskd_key():
    if os.environ.get("SLSKD_API_KEY"):
        return os.environ["SLSKD_API_KEY"]
    if not SLSKD_YML.exists():
        raise RuntimeError(f"{SLSKD_YML} not found (copy the example first)")
    text = SLSKD_YML.read_text()
    try:
        import yaml
        data = yaml.safe_load(text) or {}
        keys = (((data.get("web") or {}).get("authentication") or {}).get("api_keys") or {})
        for value in keys.values():
            if isinstance(value, dict) and value.get("key"):
                return value["key"]
    except Exception:
        pass
    in_block = False
    for line in text.splitlines():
        if re.match(r"\s*api_keys:\s*$", line):
            in_block = True
            continue
        if in_block:
            match = re.match(r"\s*key:\s*(\S+)", line)
            if match:
                return match.group(1)
            if line.strip() and not line.startswith((" ", "\t")):
                break
    raise RuntimeError(f"no api_keys.*.key in {SLSKD_YML}")


def check_paths():
    if (HOME / ".env").exists():
        ok(f"env file: {HOME / '.env'}")
    else:
        warn("no .env — helper scripts fall back to defaults, compose will not start")
    for name in ("MUSIC_LIBRARY", "DOWNLOAD_DIR"):
        value = os.environ.get(name)
        if not value:
            warn(f"{name} is not set in .env (required by docker compose)")
        elif Path(value).is_dir():
            ok(f"{name}: {value}")
        else:
            fail(f"{name} does not exist on this host: {value}")
    if REGISTRY.exists():
        registry = json.loads(REGISTRY.read_text())
        ok(f"request registry: {len(registry.get('albums', {}))} album(s)")
    else:
        warn(f"no request registry at {REGISTRY} (copy config/requested.json.example)")


def check_lidarr():
    try:
        key = lidarr_key()
    except RuntimeError as exc:
        fail(f"Lidarr API key: {exc}")
        return
    try:
        status = get(f"{LIDARR}/system/status", "X-Api-Key", key)
        ok(f"Lidarr {status.get('version')} at {LIDARR}")
        roots = get(f"{LIDARR}/rootfolder", "X-Api-Key", key)
        if any(r.get("path") == ROOT for r in roots):
            ok(f"root folder {ROOT} exists")
        else:
            fail(f"root folder {ROOT} is not configured in Lidarr")
        profiles = get(f"{LIDARR}/qualityprofile", "X-Api-Key", key)
        if any(p.get("name", "").lower() == QUALITY.lower() for p in profiles):
            ok(f"quality profile '{QUALITY}'")
        else:
            fail(f"quality profile '{QUALITY}' not found (have: "
                 + ", ".join(p["name"] for p in profiles) + ")")
        notifications = get(f"{LIDARR}/notification", "X-Api-Key", key)
        plex = [n for n in notifications if n.get("implementation") == "PlexServer"]
        if not plex:
            warn("no Plex notification in Lidarr (Plex will not refresh automatically)")
        else:
            fields = {f["name"]: f.get("value") for f in plex[0].get("fields", [])}
            if fields.get("mapFrom") and fields.get("mapTo"):
                ok(f"Plex notification (mapping {fields['mapFrom']} -> {fields['mapTo']})")
            else:
                warn("Plex notification has no mapFrom/mapTo — refreshes may not work")
    except urllib.error.URLError as exc:
        fail(f"Lidarr is not reachable at {LIDARR}: {exc}")


def check_slskd():
    try:
        key = slskd_key()
    except RuntimeError as exc:
        fail(f"slskd API key: {exc}")
        return
    try:
        app = get(f"{SLSKD}/application", "X-API-Key", key)
        server = app.get("server", {})
        if server.get("isLoggedIn"):
            ok(f"slskd {app.get('version', {}).get('current')} connected and logged in")
        elif app.get("pendingReconnect"):
            warn("slskd is reconnecting")
        else:
            fail("slskd is not logged in (check Soulseek credentials / no_connect flag)")
        shares = get(f"{SLSKD}/shares", "X-API-Key", key)
        local = (shares or {}).get("local") or []
        files = sum(s.get("files", 0) for s in local)
        if files:
            ok(f"sharing {files:,} files in {len(local)} director{'y' if len(local) == 1 else 'ies'}")
        else:
            fail("slskd has no shared files (shares not configured or scan not finished)")
    except urllib.error.URLError as exc:
        fail(f"slskd is not reachable at {SLSKD}: {exc}")


def check_guard_cron():
    try:
        cron = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=5)
    except Exception:
        warn("could not read crontab; install the guard cron manually")
        return
    lines = [line for line in cron.stdout.splitlines() if "guard.py" in line and not line.startswith("#")]
    if lines:
        ok("guard cron installed")
    else:
        warn("guard cron not found: nothing prevents unrequested downloads")


def check_plex_db():
    path = os.environ.get("PLEX_DB")
    if not path:
        warn("PLEX_DB not set: duplicate check against Plex is disabled")
    elif Path(path).exists():
        ok(f"Plex DB readable: {path}")
    else:
        fail(f"PLEX_DB points to a missing file: {path}")


def main():
    print("musicclub doctor\n")
    check_paths()
    check_lidarr()
    check_slskd()
    check_guard_cron()
    check_plex_db()

    icons = {"ok": "[ok]  ", "warn": "[warn]", "fail": "[fail]"}
    for state, message in results:
        print(f"{icons[state]} {message}")
    counts = {state: sum(1 for s, _ in results if s == state) for state in icons}
    warn_word = "warning" if counts["warn"] == 1 else "warnings"
    print(f"\n{counts['ok']} ok, {counts['warn']} {warn_word}, {counts['fail']} failures")
    return 1 if counts["fail"] else 0


if __name__ == "__main__":
    sys.exit(main())
