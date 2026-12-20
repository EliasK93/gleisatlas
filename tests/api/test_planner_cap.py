import threading
import time
from concurrent.futures import ThreadPoolExecutor

from fastapi import HTTPException
from fastapi.testclient import TestClient

from backend import main

SEARCHES = (
    "/verbindungen?von=8000207&nach=8000080&datum=2026-09-08&zeit=08:00",
    "/umstiegszeit?bhf=8000207",
) * 3


def test_at_most_two_planner_searches_run_at_once_and_the_others_wait(
    client: TestClient, monkeypatch
):
    state = {"active": 0, "max": 0}
    lock = threading.Lock()
    pair = threading.Barrier(2, timeout=10)  # passes only while two searches run together

    def slow_search() -> None:  # the first step of both routes
        with lock:
            state["active"] += 1
            state["max"] = max(state["max"], state["active"])
        pair.wait()
        time.sleep(0.1)  # time for a third search to show up if the cap leaked
        with lock:
            state["active"] -= 1
        raise HTTPException(status_code=404, detail="stub")

    monkeypatch.setattr(main, "refresh_planner", slow_search)
    with ThreadPoolExecutor(len(SEARCHES)) as pool:
        codes = list(pool.map(lambda path: client.get(path).status_code, SEARCHES))
    assert codes == [404] * len(SEARCHES)  # every search answered, none refused
    assert state["max"] == 2


def test_a_search_that_waits_too_long_gets_a_503_and_the_running_ones_finish(
    client: TestClient, monkeypatch
):
    monkeypatch.setattr(main, "SEARCH_WAIT", 0.2)
    running = threading.Barrier(3, timeout=10)  # the two searches and this test
    release = threading.Event()

    def blocked_search() -> None:
        running.wait()
        release.wait(10)
        raise HTTPException(status_code=404, detail="stub")

    monkeypatch.setattr(main, "refresh_planner", blocked_search)
    with ThreadPoolExecutor(2) as pool:
        first = [pool.submit(client.get, path) for path in SEARCHES[:2]]
        running.wait()  # both slots are taken
        assert client.get(SEARCHES[2]).status_code == 503
        release.set()
        assert [f.result().status_code for f in first] == [404, 404]


def test_warm_up_1_starts_the_warm_up_without_a_data_url(client: TestClient, monkeypatch):
    """The server has its data on disk, so no DATA_URL, but every restart has cold caches."""
    monkeypatch.delenv("DATA_URL", raising=False)
    monkeypatch.setenv("WARM_UP", "1")
    monkeypatch.setattr(main, "warming", None)
    warmed = threading.Event()
    monkeypatch.setattr(main, "warm_up", warmed.set)
    assert client.get("/stationen").status_code == 200
    assert warmed.wait(5)
