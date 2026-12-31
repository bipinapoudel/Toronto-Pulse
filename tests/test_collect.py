import gzip
import json
import sys
import threading
import time
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from google.transit import gtfs_realtime_pb2

sys.path.insert(0, str(Path(__file__).parents[1] / "collector"))
import collect


def make_feed(vehicles=2, age=10):
    message = gtfs_realtime_pb2.FeedMessage()
    message.header.gtfs_realtime_version = "2.0"
    message.header.timestamp = int(time.time()) - age
    for i in range(vehicles):
        entity = message.entity.add(id=str(i))
        entity.vehicle.trip.trip_id = f"trip-{i}"
        entity.vehicle.trip.route_id = "504"
        entity.vehicle.position.latitude = 43.65
        entity.vehicle.position.longitude = -79.38
    return message.SerializeToString()


class FakeServer(BaseHTTPRequestHandler):
    """Stands in for both the TTC feed and the GitHub releases API."""

    def reply(self, status, body=b""):
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def release(self):
        url = f"http://127.0.0.1:{self.server.server_port}/upload{{?name,label}}"
        return json.dumps({"upload_url": url}).encode()

    def do_GET(self):
        s = self.server
        if self.path == "/vehicles":
            s.feed_calls += 1
            status = s.feed_statuses.pop(0) if s.feed_statuses else 200
            self.reply(status, s.feed)
        else:
            tag = self.path.rsplit("/", 1)[1]
            self.reply(200, self.release()) if tag in s.tags else self.reply(404)

    def do_POST(self):
        s = self.server
        body = self.rfile.read(int(self.headers["Content-Length"]))
        assert self.headers["Authorization"] == "Bearer test-token"
        url = urlparse(self.path)
        if url.path == "/upload":
            if s.upload_status != 201:
                return self.reply(s.upload_status)
            name = parse_qs(url.query)["name"][0]
            s.assets[name] = body
            self.reply(201, json.dumps({"browser_download_url": name}).encode())
        else:
            s.tags.append(json.loads(body)["tag_name"])
            self.reply(201, self.release())

    def log_message(self, *args):
        pass


@pytest.fixture
def server(monkeypatch):
    s = HTTPServer(("127.0.0.1", 0), FakeServer)
    s.feed, s.feed_statuses, s.feed_calls = make_feed(), [], 0
    s.tags, s.assets, s.upload_status = [], {}, 201
    threading.Thread(target=s.serve_forever, daemon=True).start()
    s.base = f"http://127.0.0.1:{s.server_port}"
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setattr(collect.time, "sleep", lambda _: None)
    monkeypatch.setattr(collect, "FEEDS", {"vehicles": f"{s.base}/vehicles"})
    yield s
    s.shutdown()
    s.server_close()


def test_saves_original_bytes_locally(server, tmp_path, capsys):
    assert collect.main({"DATA_DIR": str(tmp_path)}) == 0
    [path] = tmp_path.rglob("*.pb.gz")
    assert gzip.decompress(path.read_bytes()) == server.feed
    summary = json.loads(capsys.readouterr().out)
    assert (summary["vehicles"], summary["routes"], summary["warnings"]) == (2, 1, [])


def test_retries_a_server_error(server, tmp_path):
    server.feed_statuses = [503, 503]
    assert collect.main({"DATA_DIR": str(tmp_path)}) == 0
    assert server.feed_calls == 3


@pytest.mark.parametrize("bad", [b"", b"<html>Service unavailable</html>"])
def test_rejects_a_response_that_is_not_gtfs(server, tmp_path, bad):
    server.feed = bad
    assert collect.main({"DATA_DIR": str(tmp_path)}) == 1
    assert not list(tmp_path.rglob("*.pb.gz"))


@pytest.mark.parametrize("feed", [make_feed(vehicles=0), make_feed(age=3600)])
def test_keeps_empty_or_old_feed_but_warns(server, tmp_path, capsys, feed):
    server.feed = feed
    assert collect.main({"DATA_DIR": str(tmp_path)}) == 0
    assert len(list(tmp_path.rglob("*.pb.gz"))) == 1
    assert "::warning::" in capsys.readouterr().out


def test_release_is_created_once_then_reused(server):
    store = collect.GitHubReleaseStore("me/repo", "test-token", api=server.base)
    store.save("2027-01-01", "a.pb.gz", b"one")
    store.save("2027-01-01", "b.pb.gz", b"two")
    assert server.tags == ["raw-2027-01-01"]
    assert server.assets == {"a.pb.gz": b"one", "b.pb.gz": b"two"}


def test_failed_upload_is_an_error(server):
    server.upload_status = 403
    store = collect.GitHubReleaseStore("me/repo", "test-token", api=server.base)
    with pytest.raises(collect.CollectError, match="403"):
        store.save("2027-01-01", "a.pb.gz", b"one")


def test_waits_for_start_date(server, tmp_path):
    today = datetime.now(collect.TORONTO).date()
    env = {"DATA_DIR": str(tmp_path), "NOT_BEFORE": str(today + timedelta(days=1))}
    assert collect.main(env) == 0
    assert server.feed_calls == 0
    env["NOT_BEFORE"] = str(today)
    assert collect.main(env) == 0
    assert server.feed_calls == 1


def test_unknown_storage_fails():
    assert collect.main({"STORAGE": "floppy"}) == 1
