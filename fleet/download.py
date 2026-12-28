"""Fetch only the public v3 development split. Never request a bundled archive."""
from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import re
import time
import urllib.error
import urllib.request
import urllib.robotparser
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOST = "https://scania.open.care.snd.se"
BASE = HOST + "/downloads/public/2024-34/3/data/"
AGENT = "FleetTriage/0.1"
FILES = {
    "train_tte.csv": 345412,
    "train_specifications.csv": 1081118,
    "validation_specifications.csv": 231765,
    "validation_labels.csv": 38742,
    "train_operational_readouts.csv": 1219209878,
    "validation_operational_readouts.csv": 215593159,
}
RAW = ROOT / "data" / "scania-v3"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request(url, headers=None):
    req = urllib.request.Request(url, headers={
        "User-Agent": AGENT, "Accept-Encoding": "identity", **(headers or {}),
    })
    return urllib.request.build_opener(NoRedirect()).open(req, timeout=60)


def check_policy(names, opener=request):
    """Only a missing robots file is treated as no published exclusions."""
    url = HOST + "/robots.txt"
    try:
        with closing(opener(url)) as response:
            lines = response.read(512 * 1024 + 1)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return 1
        raise
    if len(lines) > 512 * 1024:
        raise PermissionError("Oversized robots file needs manual review")
    policy = urllib.robotparser.RobotFileParser(url)
    policy.parse(lines.decode("utf-8-sig").splitlines())
    if not all(policy.can_fetch(AGENT, BASE + name) for name in names):
        raise PermissionError("Download prohibited by robots.txt")
    rate = policy.request_rate(AGENT)
    return max(1, policy.crawl_delay(AGENT) or 0, rate.seconds if rate else 0)


def digest(path):
    with path.open("rb") as src:
        return hashlib.file_digest(src, "sha256").hexdigest()


def _transfer(part, url, length, opener):
    offset = part.stat().st_size if part.exists() else 0
    if offset == length:
        return
    if offset > length:
        raise ValueError("Partial file exceeds expected length")
    headers = {"Range": f"bytes={offset}-"} if offset else {}
    with closing(opener(url, headers)) as resp:
        if resp.status == 200:
            offset = 0  # Server ignored Range. Replace only the unpublished partial.
        elif resp.status != 206 or resp.headers.get("Content-Range") != (
            f"bytes {offset}-{length - 1}/{length}"
        ):
            raise ValueError("Unexpected range response")
        if resp.headers.get("Content-Type", "").split(";")[0] != "text/csv":
            raise ValueError("Expected CSV")
        if int(resp.headers.get("Content-Length", -1)) != length - offset:
            raise ValueError("Unexpected file size")
        with part.open("ab" if offset else "wb") as out:
            while chunk := resp.read(256 * 1024):
                out.write(chunk)
    if part.stat().st_size != length:
        raise EOFError("Incomplete CSV, retry with Range")


def fetch(folder, name, opener=request, delay=1, sleep=time.sleep, expected=None):
    if name not in FILES:
        raise ValueError("Only whitelisted development files may be read")
    length, url = FILES[name], BASE + name
    path = folder / name
    part = path.with_suffix(".csv.part")
    record = path.with_suffix(".csv.json")
    if path.is_file():
        meta = json.loads(record.read_text(encoding="utf-8"))
        if (meta["url"] != url or meta["bytes"] != length or path.stat().st_size != length
                or (expected and meta["sha256"] != expected) or digest(path) != meta["sha256"]):
            raise ValueError(f"Cached file integrity error: {name}")
        return meta
    if expected is None and part.exists() and part.stat().st_size == length:
        raise ValueError("Refusing unpinned completed partial")
    for attempt in range(6):
        try:
            _transfer(part, url, length, opener)
            break
        except (OSError, EOFError, http.client.HTTPException) as exc:
            if isinstance(exc, urllib.error.HTTPError):
                if exc.code not in {408, 429, 500, 502, 503, 504}:
                    raise
                retry = exc.headers.get("Retry-After")
                if retry and not retry.isdecimal():
                    raise
                delay = max(delay, int(retry or 0))
            if attempt == 5 or isinstance(exc, PermissionError):
                raise
            sleep(max(delay, 2 ** (attempt + 1)))
    sha = digest(part)
    if expected and sha != expected:
        raise ValueError(f"SHA-256 mismatch: {name}. Preserve partial for inspection.")
    meta = {"version": 3, "url": url, "bytes": length, "sha256": sha,
            "retrieved_utc": datetime.now(timezone.utc).isoformat()}
    pending = record.with_suffix(".json.part")
    pending.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    os.replace(pending, record)
    os.replace(part, path)
    return meta


def read_pins():
    hashes = ROOT / "docs" / "scania-v3.json"
    pins = json.loads(hashes.read_text(encoding="utf-8"))
    if (not isinstance(pins, dict) or pins.keys() != FILES.keys() or
            any(not isinstance(v, str) or not re.fullmatch("[0-9a-f]{64}", v)
                for v in pins.values())):
        raise ValueError("Incomplete or invalid source manifest")
    return pins


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--small", action="store_true", help="Skip both large sensor files")
    args = parser.parse_args()
    names = [n for n, size in FILES.items() if not args.small or size < 2_000_000]
    pins = read_pins()
    RAW.mkdir(parents=True, exist_ok=True)
    missing = [n for n in names if not (RAW / n).exists()]
    delay = check_policy(missing) if missing else 0
    for name in names:
        if name in missing:
            time.sleep(delay)
        print("Checking", name, flush=True)
        meta = fetch(RAW, name, delay=delay, expected=pins[name])
        print(name, meta["bytes"], meta["sha256"], flush=True)


if __name__ == "__main__":
    main()
