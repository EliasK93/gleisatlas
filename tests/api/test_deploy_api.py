import importlib
import io
import logging
import math
import os
import time
from datetime import date
from email.utils import formatdate, parsedate_to_datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Event, Thread

import polars as pl
import pytest
from fastapi.testclient import TestClient

from backend import fetch, main


@pytest.fixture
def reloaded(monkeypatch):
    """Rebuild the app after an environment change; the original app is rebuilt afterwards."""

    def reload() -> TestClient:
        return TestClient(importlib.reload(main).app)

    yield reload
    monkeypatch.undo()
    importlib.reload(main)


def allowed(client: TestClient, origin: str) -> str | None:
    # An unknown route: CORS headers are added to the 404 too, and no data file is read.
    return client.get("/nope", headers={"Origin": origin}).headers.get(
        "access-control-allow-origin"
    )


@pytest.mark.parametrize("path", ["/docs", "/redoc"])
def test_the_api_browsers_are_off(client: TestClient, path: str):
    assert client.get(path).status_code == 404


def test_cors_defaults_to_the_local_dev_server(client: TestClient):
    assert allowed(client, "http://localhost:5317") == "http://localhost:5317"
    assert allowed(client, "http://localhost:5173") is None
    assert allowed(client, "https://example.org") is None


def test_cors_origins_come_from_the_environment(monkeypatch, reloaded):
    monkeypatch.setenv("CORS_ORIGINS", " https://a.example.org , ,https://b.example.org ")
    other = reloaded()
    assert allowed(other, "https://a.example.org") == "https://a.example.org"
    assert allowed(other, "https://b.example.org") == "https://b.example.org"
    assert allowed(other, "http://localhost:5317") is None


def test_a_request_logs_one_start_and_one_end_line_with_the_same_id(
    client: TestClient, caplog: pytest.LogCaptureFixture
):
    with caplog.at_level(logging.INFO, logger="gleisatlas"):
        client.get("/stationen", params={"q": "alp"})
    start, end = [r.getMessage() for r in caplog.records if r.name == "gleisatlas"]
    start_parts, end_parts = start.split(" "), end.split(" ")
    assert start_parts[0] == "start" and end_parts[0] == "end"
    assert start_parts[1] == end_parts[1]
    assert start_parts[2:] == ["GET", "/stationen?q=alp"]
    assert end_parts[2] == "200" and end_parts[3].endswith("ms")
    assert "testclient" not in start + end


def test_a_path_cannot_forge_a_log_line(client: TestClient, caplog: pytest.LogCaptureFixture):
    # Decoded: a line break and a made-up end line (the URL parser drops a decoded \n, not these).
    forged = "/x%0Bend%20abcd1234%20200%201ms%E2%80%A8end%20abcd1234%20200%201ms"
    with caplog.at_level(logging.INFO, logger="gleisatlas"):
        client.get(forged)
    start, end = [r.getMessage() for r in caplog.records if r.name == "gleisatlas"]
    assert len((start + "\n" + end).splitlines()) == 2
    assert start.split(" ")[2:] == ["GET", forged]


def test_a_failing_request_still_logs_its_end_line(
    client: TestClient, caplog: pytest.LogCaptureFixture, monkeypatch
):
    def boom():
        raise RuntimeError("boom")

    monkeypatch.setattr(main, "named_stations", boom)
    with caplog.at_level(logging.INFO, logger="gleisatlas"):
        with pytest.raises(RuntimeError):
            client.get("/stationen")
    start, end = [r.getMessage() for r in caplog.records if r.name == "gleisatlas"]
    assert end.startswith(f"end {start.split(' ')[1]} 500 ")


def test_the_log_file_gets_timestamped_lines_and_is_detached_again(monkeypatch, reloaded, tmp_path):
    path = tmp_path / "logs" / "api.log"  # the parent directory does not exist yet
    monkeypatch.setenv("LOG_FILE", str(path))
    reloaded().get("/nope")
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    start, end = (line.split(" ", 2)[2].split(" ") for line in lines)  # after "date time"
    assert start[0] == "start" and end[0] == "end" and start[1] == end[1]
    monkeypatch.delenv("LOG_FILE")
    reloaded()
    assert not [h for h in main.log.handlers if isinstance(h, logging.FileHandler)]


DATA_NAMES = ("a.parquet", "b.parquet", "c.parquet", "d.parquet", "e.parquet")
# the planner's optional files: the small ones are kept current, the replay table is fetched on use
PLAN_NAMES = {
    "PLAN_FAHRTEN_PATH": "plan_fahrten.parquet",
    "PLAN_HALTE_PATH": "plan_halte.parquet",
    "GRUPPEN_PATH": "gruppen.parquet",
    "REPLAY_PATH": "replay.parquet",
}


@pytest.fixture
def remote(tmp_path, monkeypatch):
    """Five source files in a directory addressed by a file:// URL; returns (url, target paths)."""
    src = tmp_path / "src"
    src.mkdir()
    for name in DATA_NAMES:
        (src / name).write_bytes(name.encode() * 1000)
    targets = tuple(str(tmp_path / "data" / name) for name in DATA_NAMES)
    monkeypatch.setattr(main, "DATA_FILES", targets)
    # the live files are optional: this source has none, and a real data/ is never touched
    monkeypatch.setattr(main, "HEUTE_PATH", str(tmp_path / "data" / "heute.parquet"))
    monkeypatch.setattr(main, "LIVE_TAGE_PATH", str(tmp_path / "data" / "live_tage.parquet"))
    for name in PLAN_NAMES:
        monkeypatch.setattr(main, name, str(tmp_path / "data" / PLAN_NAMES[name]))
    return src.as_uri() + "/", targets


def test_fetch_downloads_every_file_with_the_same_bytes(remote, monkeypatch, tmp_path):
    url, targets = remote
    monkeypatch.setenv("DATA_URL", url)
    fetch.main()
    for path, name in zip(targets, DATA_NAMES, strict=True):
        assert open(path, "rb").read() == name.encode() * 1000
    assert sorted(p.name for p in (tmp_path / "data").iterdir()) == sorted(DATA_NAMES)


def test_fetch_names_the_file_that_cannot_be_downloaded(remote, monkeypatch, tmp_path):
    url, targets = remote
    (tmp_path / "src" / "c.parquet").unlink()
    monkeypatch.setenv("DATA_URL", url)
    with pytest.raises(SystemExit) as stop:
        fetch.main()
    assert "c.parquet" in str(stop.value)


def test_fetch_rejects_a_download_that_ends_early(remote, monkeypatch, tmp_path):
    _, targets = remote

    class Truncating(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "1000")
            self.end_headers()
            self.wfile.write(b"x" * 10)  # then the connection closes

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Truncating)
    Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("DATA_URL", f"http://127.0.0.1:{server.server_port}/")
    try:
        with pytest.raises(SystemExit) as stop:
            fetch.main()
    finally:
        server.shutdown()
        server.server_close()
    assert "a.parquet" in str(stop.value)
    assert not os.path.exists(targets[0])


def test_fetch_does_nothing_without_a_data_url(remote, monkeypatch, tmp_path):
    monkeypatch.delenv("DATA_URL", raising=False)
    fetch.main()
    assert not (tmp_path / "data").exists()


def test_every_file_the_day_views_need_is_downloaded():
    names = {os.path.basename(p) for p in main.DATA_FILES}
    assert {"day_hours.parquet", "large.parquet", "days.parquet", "tage.parquet"} <= names
    assert {"abschnitte.parquet", "linienweg.parquet"} <= names  # the line page
    assert "fahrten.parquet" in names  # its Bildfahrplan
    assert not names & {"heute.parquet", "live_tage.parquet", "heute_rest.parquet"}
    # the planner's files would slow every cold start: they are fetched apart
    assert not names & set(PLAN_NAMES.values())


HEUTE, LIVE_TAGE = "heute.parquet", "live_tage.parquet"
STAMP = 1_780_000_000  # the blob's modified time (an epoch second)


class Blob:
    """A blob container over HTTP: Last-Modified, If-Modified-Since, 404 for a missing name."""

    def __init__(self, data):
        self.data = data  # the API's data folder
        self.clock = [1000.0]  # the monotonic clock of the refresh
        self.files: dict[str, tuple[bytes, int]] = {}  # name -> (content, modified)
        self.requests: list[tuple[str, str | None]] = []  # (name, If-Modified-Since)
        self.broken: set[str] = set()  # answered with 500
        self.truncated: set[str] = set()  # the connection closes after 10 bytes

    def handler(self) -> type[BaseHTTPRequestHandler]:
        store = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                name = self.path.lstrip("/")
                since = self.headers.get("If-Modified-Since")
                store.requests.append((name, since))
                body, stamp = store.files.get(name, (b"", 0))
                if name in store.broken:
                    self.send_response(500)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                elif name not in store.files:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                elif since and parsedate_to_datetime(since).timestamp() >= stamp:
                    self.send_response(304)
                    self.end_headers()
                else:
                    self.send_response(200)
                    self.send_header("Last-Modified", formatdate(stamp, usegmt=True))
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body[:10] if name in store.truncated else body)

            def log_message(self, *args):
                pass

        return Handler

    def names(self) -> list[str]:
        return [name for name, _ in self.requests]

    def put(self, name: str, content: bytes, stamp: int = STAMP) -> None:
        self.files[name] = (content, stamp)

    def paths(self) -> tuple[str, str]:
        return str(self.data / HEUTE), str(self.data / LIVE_TAGE)


@pytest.fixture
def blob(tmp_path, monkeypatch):
    store = Blob(tmp_path / "data")
    server = HTTPServer(("127.0.0.1", 0), store.handler())
    Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("DATA_URL", f"http://127.0.0.1:{server.server_port}/")
    monkeypatch.setattr(main, "DATA_FILES", ())
    monkeypatch.setattr(main, "HEUTE_PATH", store.paths()[0])
    monkeypatch.setattr(main, "LIVE_TAGE_PATH", store.paths()[1])
    for name in PLAN_NAMES:
        monkeypatch.setattr(main, name, str(store.data / PLAN_NAMES[name]))
    monkeypatch.setattr(fetch, "_clock", lambda: store.clock[0])
    monkeypatch.setattr(fetch, "_checked", -math.inf)
    monkeypatch.setattr(fetch, "_big_checked", -math.inf)
    yield store
    server.shutdown()
    server.server_close()


def test_the_live_files_are_downloaded_at_start_with_the_blobs_modified_time(blob):
    blob.put(HEUTE, b"h" * 500)
    blob.put(LIVE_TAGE, b"l" * 700)
    fetch.main()
    heute, live_tage = blob.paths()
    assert open(heute, "rb").read() == b"h" * 500
    assert open(live_tage, "rb").read() == b"l" * 700
    assert os.stat(heute).st_mtime == STAMP  # what the next check sends as If-Modified-Since
    assert sorted(p.name for p in blob.data.iterdir()) == [HEUTE, LIVE_TAGE]


def test_a_404_for_a_live_file_means_none_and_removes_an_old_copy(blob):
    blob.put(LIVE_TAGE, b"l" * 10)
    blob.data.mkdir()
    (blob.data / HEUTE).write_bytes(b"yesterday")
    fetch.main()  # no SystemExit: the collector may not have run yet
    assert sorted(p.name for p in blob.data.iterdir()) == [LIVE_TAGE]


def test_a_changed_live_file_is_downloaded_again_and_an_unchanged_one_is_not(blob):
    blob.put(HEUTE, b"first")
    blob.put(LIVE_TAGE, b"days")
    fetch.main()
    blob.requests.clear()
    blob.clock[0] += 61
    blob.put(HEUTE, b"second!", STAMP + 900)
    fetch.refresh_live(blob.paths())
    heute, live_tage = blob.paths()
    assert open(heute, "rb").read() == b"second!"
    assert os.stat(heute).st_mtime == STAMP + 900
    assert open(live_tage, "rb").read() == b"days"
    assert os.stat(live_tage).st_mtime == STAMP  # a 304: not rewritten
    assert sorted(blob.names()) == [HEUTE, LIVE_TAGE]
    since = dict(blob.requests)
    assert parsedate_to_datetime(since[HEUTE] or "").timestamp() == STAMP  # conditional
    assert sorted(p.name for p in blob.data.iterdir()) == [HEUTE, LIVE_TAGE]  # no .part left


def test_the_live_files_are_checked_at_most_once_a_minute(blob):
    blob.put(HEUTE, b"h")
    blob.put(LIVE_TAGE, b"l")
    fetch.refresh_live(blob.paths())
    assert len(blob.requests) == 2
    blob.clock[0] += 59
    fetch.refresh_live(blob.paths())
    assert len(blob.requests) == 2
    blob.clock[0] += 1
    fetch.refresh_live(blob.paths())
    assert len(blob.requests) == 4


def test_a_file_that_vanished_from_the_blob_is_removed_by_a_refresh(blob):
    blob.put(HEUTE, b"h")
    blob.put(LIVE_TAGE, b"l")
    fetch.refresh_live(blob.paths())
    del blob.files[HEUTE]
    blob.clock[0] += 60
    fetch.refresh_live(blob.paths())
    assert [p.name for p in blob.data.iterdir()] == [LIVE_TAGE]


@pytest.mark.parametrize("failure", ["broken", "truncated"])
def test_a_failed_refresh_keeps_the_old_file_logs_one_line_and_retries_later(
    blob, caplog: pytest.LogCaptureFixture, failure: str
):
    blob.put(HEUTE, b"first!!!!!")
    blob.put(LIVE_TAGE, b"days")
    fetch.refresh_live(blob.paths())
    blob.put(HEUTE, b"second" * 10, STAMP + 900)
    getattr(blob, failure).add(HEUTE)
    blob.clock[0] += 60
    with caplog.at_level(logging.INFO, logger="gleisatlas"):
        fetch.refresh_live(blob.paths())
    lines = [r.getMessage() for r in caplog.records if r.name == "gleisatlas"]
    assert len(lines) == 1 and HEUTE in lines[0]
    assert open(blob.paths()[0], "rb").read() == b"first!!!!!"
    assert sorted(p.name for p in blob.data.iterdir()) == [HEUTE, LIVE_TAGE]  # no .part left
    getattr(blob, failure).discard(HEUTE)
    blob.clock[0] += 60
    fetch.refresh_live(blob.paths())
    assert open(blob.paths()[0], "rb").read() == b"second" * 10


def test_two_requests_never_check_at_once(blob, monkeypatch):
    seen: list[str] = []

    def sync(base: str, path: str) -> None:
        seen.append(path)
        fetch.refresh_live(blob.paths())  # a request arriving while this one checks

    monkeypatch.setattr(fetch, "_sync", sync)
    fetch.refresh_live(blob.paths())
    assert seen == list(blob.paths())  # one check of both files, no nested one


def test_without_a_data_url_nothing_is_checked(blob, monkeypatch):
    monkeypatch.delenv("DATA_URL")
    fetch.refresh_live(blob.paths())
    fetch.main()
    assert blob.requests == []
    assert not blob.data.exists()


def test_both_routes_refresh_the_live_files(client: TestClient, monkeypatch):
    asked: list[tuple[str, ...]] = []
    monkeypatch.setattr(fetch, "refresh_live", lambda paths: asked.append(tuple(paths)))
    client.get("/datenstand")
    client.get("/tageskarte", params={"tag": "2026-09-07"})
    assert asked == [main.optional_files()] * 2
    assert main.optional_files() == (
        main.HEUTE_PATH,
        main.LIVE_TAGE_PATH,
        main.PLAN_FAHRTEN_PATH,
        main.PLAN_HALTE_PATH,
        main.GRUPPEN_PATH,
    )


SMALL = ("plan_fahrten.parquet", "plan_halte.parquet", "gruppen.parquet")
REPLAY = "replay.parquet"


def test_the_small_planner_files_are_optional_files_and_the_replay_table_waits_for_its_use(blob):
    for name in (*SMALL, REPLAY):
        blob.put(name, name.encode() * 5)
    fetch.main()
    assert sorted(p.name for p in blob.data.iterdir()) == sorted(SMALL)
    assert REPLAY not in blob.names()
    assert open(main.PLAN_HALTE_PATH, "rb").read() == b"plan_halte.parquet" * 5


def test_a_planner_file_missing_from_the_blob_at_start_is_no_failure(blob):
    fetch.main()  # no SystemExit: the job may not have written the plan yet
    assert not blob.data.exists() or not list(blob.data.iterdir())


def test_the_small_planner_files_follow_the_blob_with_the_live_files(blob):
    for name in SMALL:
        blob.put(name, b"first")
    fetch.main()
    blob.requests.clear()
    blob.clock[0] += 61
    blob.put("plan_fahrten.parquet", b"second!", STAMP + 900)
    del blob.files["gruppen.parquet"]
    fetch.refresh_live(main.optional_files())
    assert open(main.PLAN_FAHRTEN_PATH, "rb").read() == b"second!"
    assert open(main.PLAN_HALTE_PATH, "rb").read() == b"first"  # a 304
    assert not os.path.exists(main.GRUPPEN_PATH)  # gone from the blob: gone here
    assert sorted(blob.names()) == sorted([HEUTE, LIVE_TAGE, *SMALL])


def test_the_replay_table_is_downloaded_on_first_use_and_checked_at_most_once_a_minute(blob):
    blob.put(REPLAY, b"r" * 300)
    fetch.refresh_big(main.REPLAY_PATH)
    assert open(main.REPLAY_PATH, "rb").read() == b"r" * 300
    assert os.stat(main.REPLAY_PATH).st_mtime == STAMP
    fetch.refresh_big(main.REPLAY_PATH)
    blob.clock[0] += 59
    fetch.refresh_big(main.REPLAY_PATH)
    assert blob.names() == [REPLAY]
    blob.clock[0] += 1
    fetch.refresh_big(main.REPLAY_PATH)  # unchanged: a 304
    blob.put(REPLAY, b"s" * 400, STAMP + 900)
    blob.clock[0] += 60
    fetch.refresh_big(main.REPLAY_PATH)
    assert open(main.REPLAY_PATH, "rb").read() == b"s" * 400
    assert blob.names() == [REPLAY] * 3
    assert parsedate_to_datetime(blob.requests[1][1] or "").timestamp() == STAMP  # conditional


def test_a_second_request_waits_for_the_replay_download_in_progress(blob, monkeypatch):
    blob.put(REPLAY, b"r" * 300)
    real, started = fetch._sync, Event()

    def slow(base: str, path: str) -> None:
        started.set()
        time.sleep(0.3)
        real(base, path)

    monkeypatch.setattr(fetch, "_sync", slow)
    ready: list[bool] = []

    def request() -> None:
        fetch.refresh_big(main.REPLAY_PATH)
        ready.append(os.path.exists(main.REPLAY_PATH))  # what the route would read next

    first = Thread(target=request)
    first.start()
    started.wait(5)
    second = Thread(target=request)
    second.start()
    first.join(5)
    second.join(5)
    assert ready == [True, True]
    assert blob.names() == [REPLAY]


def test_a_replay_table_already_here_is_never_waited_for(blob):
    os.makedirs(blob.data)
    (blob.data / REPLAY).write_bytes(b"old")
    blob.put(REPLAY, b"new!!", STAMP + 900)
    request = Thread(target=lambda: fetch.refresh_big(main.REPLAY_PATH), daemon=True)
    with fetch._big_lock:  # another request is checking right now
        request.start()
        request.join(2)
        assert not request.is_alive()
    assert blob.requests == []


def test_a_replay_table_missing_from_the_blob_stays_missing_and_is_asked_again_a_minute_later(blob):
    fetch.refresh_big(main.REPLAY_PATH)
    fetch.refresh_big(main.REPLAY_PATH)
    assert blob.names() == [REPLAY]
    assert not os.path.exists(main.REPLAY_PATH)
    blob.clock[0] += 60
    blob.put(REPLAY, b"r" * 10)
    fetch.refresh_big(main.REPLAY_PATH)
    assert open(main.REPLAY_PATH, "rb").read() == b"r" * 10


def test_a_failed_replay_download_is_logged_and_leaves_no_file(
    blob, caplog: pytest.LogCaptureFixture
):
    blob.put(REPLAY, b"r" * 300)
    blob.truncated.add(REPLAY)
    with caplog.at_level(logging.INFO, logger="gleisatlas"):
        fetch.refresh_big(main.REPLAY_PATH)
    assert [REPLAY in r.getMessage() for r in caplog.records if r.name == "gleisatlas"] == [True]
    assert list(blob.data.iterdir()) == []


def test_without_a_data_url_the_replay_table_is_not_fetched(blob, monkeypatch):
    monkeypatch.delenv("DATA_URL")
    fetch.refresh_big(main.REPLAY_PATH)
    assert blob.requests == []


def test_the_planner_routes_refresh_the_small_files_and_fetch_the_replay_table(
    client: TestClient, monkeypatch, tmp_path
):
    for name in PLAN_NAMES:
        monkeypatch.setattr(main, name, str(tmp_path / "missing" / PLAN_NAMES[name]))
    calls: list[tuple[str, object]] = []
    monkeypatch.setattr(fetch, "refresh_live", lambda paths: calls.append(("live", tuple(paths))))
    monkeypatch.setattr(fetch, "refresh_big", lambda path: calls.append(("big", path)))
    query = {"von": "1000", "nach": "3000", "datum": "2026-11-16", "zeit": "08:00"}
    assert client.get("/verbindungen", params=query).status_code == 503  # still nothing there
    assert client.get("/umstiegszeit", params={"bhf": "1000"}).status_code == 503
    assert calls == [("live", main.optional_files()), ("big", main.REPLAY_PATH)] * 2


def parquet(frame: pl.DataFrame) -> bytes:
    buffer = io.BytesIO()
    frame.write_parquet(buffer)
    return buffer.getvalue()


def test_the_first_planner_request_after_a_start_waits_for_the_download_instead_of_503(blob):
    station = "4000"
    stop = {  # one arrival, 7 minutes late
        "linie": "RE9:D",
        "day": date(2026, 11, 9),
        "trip": "d",
        "eva": station,
        "an_plan": 300,
        "an_delay": 7,
        "ab_plan": None,
        "ab_delay": None,
        "arrival_is_canceled": False,
        "departure_is_canceled": False,
    }
    schema = {
        "linie": pl.String,
        "day": pl.Date,
        "trip": pl.String,
        "eva": pl.String,
        "an_plan": pl.Int16,
        "an_delay": pl.Int16,
        "ab_plan": pl.Int16,
        "ab_delay": pl.Int16,
        "arrival_is_canceled": pl.Boolean,
        "departure_is_canceled": pl.Boolean,
    }
    api = TestClient(main.app)
    params = {"bhf": station, "umstieg_min": 0}
    assert api.get("/umstiegszeit", params=params).status_code == 503  # not uploaded yet
    blob.put("gruppen.parquet", parquet(pl.DataFrame({"eva": [station], "gruppe": [station]})))
    blob.put(REPLAY, parquet(pl.DataFrame([stop], schema=schema)))
    blob.clock[0] += 61
    r = api.get("/umstiegszeit", params=params)
    assert (r.status_code, r.json()["n"], r.json()["p90"]) == (200, 1, 7.0)
    assert blob.names().count(REPLAY) == 2  # the miss, then the download
    api.get("/umstiegszeit", params=params)
    assert blob.names().count(REPLAY) == 2  # within the cooldown: no new check


def test_a_replay_table_that_vanished_from_the_blob_is_removed_by_the_next_check(blob):
    blob.put(REPLAY, b"r" * 20)
    fetch.refresh_big(main.REPLAY_PATH)
    del blob.files[REPLAY]
    blob.clock[0] += 60
    fetch.refresh_big(main.REPLAY_PATH)  # the planner then answers 503, like the optional files
    assert not os.path.exists(main.REPLAY_PATH)
