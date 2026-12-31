"""Take one snapshot of the TTC live feed and store it unchanged.

Each run fetches each feed once, checks that it is real GTFS-Realtime data, and
saves the original bytes, gzipped, as <feed>_<UTC fetch time>.pb.gz.
Parsing into tables happens later, so a parsing bug never costs us raw data.

    python collector/collect.py                       # save to ./data
    STORAGE=github_release python collector/collect.py  # what GitHub Actions does
"""

from __future__ import annotations

import gzip
import json
import os
import sys
import time
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Protocol
from zoneinfo import ZoneInfo

import requests
from google.protobuf.message import DecodeError
from google.transit import gtfs_realtime_pb2

FEEDS = {
    "vehicles": "https://bustime.ttc.ca/gtfsrt/vehicles",
}

TORONTO = ZoneInfo("America/Toronto")
STALE_AFTER_SECONDS = 300
ATTEMPTS = 3


class CollectError(Exception):
    """A snapshot could not be fetched, checked or stored."""


def request(method: str, url: str, **kwargs) -> requests.Response:
    """Send a request, retrying network errors, 429 and 5xx."""
    kwargs.setdefault("timeout", 30)
    for attempt in range(1, ATTEMPTS + 1):
        try:
            response = requests.request(method, url, **kwargs)
            if response.status_code != 429 and response.status_code < 500:
                return response
            problem = f"HTTP {response.status_code}"
        except requests.RequestException as exc:
            problem = type(exc).__name__
        if attempt < ATTEMPTS:
            time.sleep(2**attempt)
    raise CollectError(f"{method} {url} failed {ATTEMPTS} times, last: {problem}")


def fetch(url: str) -> bytes:
    response = request("GET", url, headers={"User-Agent": "transit-snapshot-collector"})
    if response.status_code != 200:
        raise CollectError(f"GET {url} returned HTTP {response.status_code}")
    return response.content


def inspect(raw: bytes, fetched_at: datetime) -> dict:
    """Check that raw is a GTFS-Realtime message and describe it."""
    message = gtfs_realtime_pb2.FeedMessage()
    try:
        message.ParseFromString(raw)
    except DecodeError as exc:
        raise CollectError(f"response is not GTFS-Realtime data: {raw[:80]!r}") from exc
    if not message.IsInitialized() or not message.header.gtfs_realtime_version:
        raise CollectError(f"response has no GTFS-Realtime header: {raw[:80]!r}")

    vehicles = [e.vehicle for e in message.entity if e.HasField("vehicle")]
    feed_time = message.header.timestamp
    age = int(fetched_at.timestamp()) - feed_time if feed_time else None
    warnings = []
    if not message.entity:
        warnings.append("feed is empty")
    if age is None:
        warnings.append("feed has no timestamp")
    elif age > STALE_AFTER_SECONDS:
        warnings.append(f"feed is {age} seconds old")
    return {
        "feed_timestamp": feed_time or None,
        "feed_age_seconds": age,
        "entities": len(message.entity),
        "vehicles": len(vehicles),
        "vehicles_with_position": sum(v.HasField("position") for v in vehicles),
        "vehicles_with_trip": sum(bool(v.trip.trip_id) for v in vehicles),
        "routes": len({v.trip.route_id for v in vehicles if v.trip.route_id}),
        "raw_bytes": len(raw),
        "warnings": warnings,
    }


# --- Storage -----------------------------------------------------------------
# To move snapshots elsewhere, write a class with this save() method and add it
# to make_store(). Nothing else in the collector changes.


class Store(Protocol):
    def save(self, day: str, name: str, data: bytes) -> str:
        """Store data and return where it went. Raise CollectError on failure."""


class LocalStore:
    def __init__(self, root: Path):
        self.root = root

    def save(self, day: str, name: str, data: bytes) -> str:
        path = self.root / day / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return str(path)


class GitHubReleaseStore:
    """One prerelease per UTC day (tag raw-YYYY-MM-DD), one asset per snapshot."""

    def __init__(self, repo: str, token: str, api: str = "https://api.github.com"):
        self.releases = f"{api}/repos/{repo}/releases"
        self.headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    def _upload_url(self, day: str) -> str:
        tag = f"raw-{day}"
        response = request("GET", f"{self.releases}/tags/{tag}", headers=self.headers)
        if response.status_code == 404:
            response = request(
                "POST",
                self.releases,
                headers=self.headers,
                json={
                    "tag_name": tag,
                    "name": f"Raw TTC snapshots {day} (UTC)",
                    "body": "Unmodified GTFS-Realtime responses, gzipped.",
                    "prerelease": True,
                },
            )
        if response.status_code not in (200, 201):
            raise CollectError(f"release {tag}: HTTP {response.status_code} {response.text[:200]}")
        return response.json()["upload_url"].split("{")[0]

    def save(self, day: str, name: str, data: bytes) -> str:
        url = self._upload_url(day)
        response = request(
            "POST",
            url,
            params={"name": name},
            headers={**self.headers, "Content-Type": "application/gzip"},
            data=data,
        )
        if response.status_code != 201:
            raise CollectError(f"upload {name}: HTTP {response.status_code} {response.text[:200]}")
        return response.json()["browser_download_url"]


def make_store(env: dict) -> Store:
    kind = env.get("STORAGE", "local")
    if kind == "local":
        return LocalStore(Path(env.get("DATA_DIR", "data")))
    if kind == "github_release":
        try:
            return GitHubReleaseStore(env["GITHUB_REPOSITORY"], env["GITHUB_TOKEN"])
        except KeyError as exc:
            raise CollectError(f"STORAGE=github_release needs {exc.args[0]}") from exc
    raise CollectError(f"unknown STORAGE {kind!r}")


# --- Run ---------------------------------------------------------------------


def collect(feed: str, url: str, store: Store) -> dict:
    raw = fetch(url)
    fetched_at = datetime.now(UTC)
    summary = inspect(raw, fetched_at)
    name = f"{feed}_{fetched_at:%Y%m%dT%H%M%SZ}.pb.gz"
    location = store.save(f"{fetched_at:%Y-%m-%d}", name, gzip.compress(raw, mtime=0))
    return {"feed": feed, "fetched_at": fetched_at.isoformat(), **summary, "saved_to": location}


def main(env: dict | None = None) -> int:
    env = dict(os.environ) if env is None else env

    not_before = env.get("NOT_BEFORE")
    if not_before and datetime.now(TORONTO).date() < date.fromisoformat(not_before):
        print(f"Collection starts {not_before} (Toronto time). Nothing to do yet.")
        return 0

    try:
        store = make_store(env)
    except CollectError as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 1

    failed = False
    for feed, url in FEEDS.items():
        try:
            result = collect(feed, url, store)
        except CollectError as exc:
            print(f"::error::{feed}: {exc}", file=sys.stderr)
            failed = True
            continue
        print(json.dumps(result))
        for warning in result["warnings"]:
            print(f"::warning::{feed}: {warning}")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
