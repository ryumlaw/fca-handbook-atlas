import threading

from fca import fetch, load, web
from tests.test_pipeline import PRIN2, SETTINGS, FakeClient, env  # noqa: F401 (fixture)


def test_db_state_and_chapter_job(env, monkeypatch):
    paths, conn = env
    load.run_load(conn, paths)
    monkeypatch.setattr(web, "PATHS", paths)

    s = web.db_state()
    assert s["units"]["tree"]["status"] == "loaded"
    assert s["totals"] == {"chapters": 4, "loaded": 2, "errors": 0, "stale": 0, "fetched": 0, "pending": 2}
    (book,) = s["sourcebooks"]
    assert (book["code"], book["total"], book["loaded"]) == ("PRIN", 4, 2)
    assert [c["chapter_id"] for c in book["chapters"]] == ["prin1", "prin2", "prinsch1", "prin3"]

    monkeypatch.setattr(web, "load_settings", lambda: SETTINGS)
    monkeypatch.setattr(web, "FcaClient", lambda settings: FakeClient())
    status = lambda: {c["chapter_id"]: c["status"] for c in web.db_state()["sourcebooks"][0]["chapters"]}

    # Fetch only: the file is saved, nothing is loaded yet.
    assert web._job("chapter", "prin2", "fetch")(threading.Event()) == "1 fetched: 1 new version(s) to load, 0 unchanged"
    assert status()["prin2"] == "fetched"
    assert web.db_state()["totals"]["fetched"] == 1

    # Load only: no API call (a client that fails if used), the saved file goes into the DB.
    monkeypatch.setattr(web, "FcaClient", lambda settings: (_ for _ in ()).throw(AssertionError("no API call")))
    assert web._job("chapter", "prin2", "load")(threading.Event()) == "1 loaded"
    assert status()["prin2"] == "loaded"

    # Fetching identical content again leaves the chapter loaded and says so.
    monkeypatch.setattr(web, "FcaClient", lambda settings: FakeClient())
    assert web._job("chapter", "prin2", "fetch")(threading.Event()) == "1 fetched: 0 new version(s) to load, 1 unchanged"
    assert status()["prin2"] == "loaded"

    # Sourcebook fetch skips chapters whose file is already saved.
    monkeypatch.setattr(web, "FcaClient", lambda settings: FakeClient())
    jobs = fetch.select_chapters(conn, paths, sourcebooks=[book["id"]], stale=True)
    assert "prin2" not in {j.chapter_id for j in jobs}


def test_stop_before_first_call(env):
    paths, conn = env
    load.run_load(conn, paths)
    jobs = fetch.select_chapters(conn, paths)
    stop = threading.Event()
    stop.set()
    rep = fetch.fetch_chapters(FakeClient(), SETTINGS, paths, conn, jobs, delay=0, stop=stop)
    assert rep.ok == [] and rep.aborted == "stopped by user"
