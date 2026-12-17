"""Minimal local web UI: `python -m fca web` -> http://127.0.0.1:8765

Shows what has been fetched/loaded, and runs one job at a time in a background thread:
fetch + process the handbook tree, the glossary, all pending chapters, a sourcebook, or a chapter.
Stdlib only (http.server); the page is fca/web/index.html.
"""
from __future__ import annotations

import json
import logging
import socket
import threading
import webbrowser
from collections import deque
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, urlsplit

from fca import browse, fetch, load
from fca.api import FcaClient
from fca.config import PATHS, load_settings
from fca.db import connect

log = logging.getLogger("fca.web")
INDEX_HTML = Path(__file__).with_name("web") / "index.html"
BROWSE_HTML = Path(__file__).with_name("web") / "browse.html"
GRAPH_HTML = Path(__file__).with_name("web") / "graph.html"
UPDATE_HTML = Path(__file__).with_name("web") / "update.html"


# ----------------------------------------------------------------------------- background jobs

class _LogBuffer(logging.Handler):
    def __init__(self, lines: deque):
        super().__init__(logging.INFO)
        self.lines = lines
        self.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%H:%M:%S"))

    def emit(self, record):
        self.lines.append(self.format(record))


class JobRunner:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.lines: deque[str] = deque(maxlen=300)
        self.stop = threading.Event()
        self.thread: threading.Thread | None = None
        self.label = ""
        self.result = ""
        self.started = self.finished = ""
        logging.getLogger().addHandler(_LogBuffer(self.lines))

    @property
    def running(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    def start(self, label: str, fn: Callable[[threading.Event], str]) -> bool:
        with self.lock:
            if self.running:
                return False
            self.lines.clear()
            self.stop.clear()
            self.label, self.result, self.finished = label, "", ""
            self.started = datetime.now().strftime("%H:%M:%S")
            self.thread = threading.Thread(target=self._run, args=(fn,), daemon=True)
            self.thread.start()
            return True

    def _run(self, fn) -> None:
        log.info("job started: %s", self.label)
        try:
            self.result = fn(self.stop) or "done"
        except Exception as exc:  # noqa: BLE001 - shown in the UI
            log.exception("job failed")
            self.result = f"failed: {exc}"
        self.finished = datetime.now().strftime("%H:%M:%S")
        log.info("job finished: %s", self.result)

    def state(self) -> dict:
        return {"running": self.running, "label": self.label, "result": self.result,
                "started": self.started, "finished": self.finished, "log": list(self.lines)[-80:]}


STEPS = ("fetch", "load", "both")


def _job(kind: str, target: str | None, step: str = "both") -> Callable[[threading.Event], str]:
    """Build the function a job runs. Each job opens its own DB connection (SQLite is per-thread).

    step: "fetch" = download only, "load" = put already-downloaded files into the DB, "both" = fetch then load.
    """
    def run(stop: threading.Event) -> str:
        settings = load_settings()
        conn = connect(PATHS.db_file)
        try:
            if kind in ("handbook", "glossary"):
                if step in ("fetch", "both"):
                    client = FcaClient(settings)
                    if kind == "handbook":
                        fetch.fetch_tree(client, settings, PATHS, conn)
                    else:
                        fetch.fetch_glossary(client, settings, PATHS, conn)
                if step == "fetch":
                    return "downloaded, not loaded yet"
                rep = load.run_load(conn, PATHS, chapters=set())  # tree + glossary only
                return "failed: " + rep.failed[0][1] if rep.failed else "done"

            # Fetching a sourcebook / "all pending" only downloads what is missing, failed before or
            # changed in the tree: files already on disk are not downloaded again.
            # Fetching one chapter always downloads it again (that is how you refresh a single chapter).
            scope: set[str] | None = None  # chapters to load (None = all)
            if kind == "sourcebook":
                jobs = fetch.select_chapters(conn, PATHS, sourcebooks=[target], stale=True)
                scope = {r[0] for r in conn.execute(
                    "SELECT chapter_id FROM source_unit WHERE kind='chapter' AND sourcebook_id=?", (target,))}
            elif kind == "chapter":
                jobs = fetch.select_chapters(conn, PATHS, chapters=[target])
                scope = {target}
            else:  # pending: missing files, previous errors, chapters changed in the tree
                jobs = fetch.select_chapters(conn, PATHS, stale=True)

            parts, failed, frep = [], 0, None
            if step in ("fetch", "both"):
                if jobs:
                    log.info("%d chapter(s) to fetch, %.0fs apart", len(jobs), settings.delay_seconds)
                    frep = fetch.fetch_chapters(FcaClient(settings), settings, PATHS, conn, jobs, stop=stop)
                    failed += len(frep.failed)
                    # A fetched file is "fetched" only if its content differs from what is loaded;
                    # identical content stays "loaded", so say which case happened.
                    states = [conn.execute("SELECT status FROM source_unit WHERE unit_id = ?", (j.unit_id,)).fetchone()[0]
                              for j in jobs if j.chapter_id in frep.ok]
                    parts.append(f"{len(frep.ok)} fetched: {states.count('fetched')} new version(s) to load, "
                                 f"{states.count('loaded')} unchanged")
                else:
                    log.info("nothing to fetch: every file is already downloaded")
                    parts.append("nothing to fetch")
            if step in ("load", "both") and not stop.is_set():
                # Loads every file in scope that is new or changed since it was last loaded,
                # including files fetched by an earlier run that was stopped before loading.
                # Loading one chapter explicitly reloads it even if unchanged.
                lrep = load.run_load(conn, PATHS, chapters=scope, force=(kind == "chapter" and step == "load"))
                failed += len(lrep.failed)
                parts.append(f"{sum(u.startswith('chapter:') for u, _ in lrep.loaded)} loaded")
            msg = ", ".join(parts) + (f", {failed} failed" if failed else "")
            return msg + (f" ({frep.aborted})" if frep and frep.aborted else "")
        finally:
            conn.close()
    return run


# ----------------------------------------------------------------------------- state for the page

def db_state() -> dict:
    conn = connect(PATHS.db_file)
    try:
        units = {r["unit_id"]: {"status": r["status"], "fetched_at": r["fetched_at"], "loaded_at": r["loaded_at"],
                                "error": r["error"]}
                 for r in conn.execute("SELECT * FROM source_unit WHERE kind IN ('tree', 'glossary')")}
        rows = conn.execute(
            "SELECT u.chapter_id, u.sourcebook_id, u.status, u.fetched_at, u.loaded_at, u.error,"
            " h.label, sb.label AS sb_label, sb.contains AS sb_code, (s.unit_id IS NOT NULL) AS stale,"
            " (SELECT COUNT(*) FROM provision p WHERE p.chapter_id = u.chapter_id) AS provisions"
            " FROM source_unit u"
            " LEFT JOIN handbook_node h ON h.node_id = u.chapter_id"
            " LEFT JOIN handbook_node sb ON sb.node_id = u.sourcebook_id"
            " LEFT JOIN stale_chapters s ON s.unit_id = u.unit_id"
            " WHERE u.kind = 'chapter' AND u.status <> 'removed' AND u.sourcebook_id <> 'glossary' ORDER BY u.seq").fetchall()
    finally:
        conn.close()

    books: dict[str, dict] = {}
    for r in rows:
        b = books.setdefault(r["sourcebook_id"] or "?", {
            "id": r["sourcebook_id"], "code": r["sb_code"] or r["sourcebook_id"], "label": r["sb_label"] or "",
            "total": 0, "loaded": 0, "fetched": 0, "errors": 0, "stale": 0, "chapters": []})
        b["total"] += 1
        b["loaded"] += r["status"] == "loaded"
        b["fetched"] += r["status"] == "fetched"
        b["errors"] += r["status"] in ("fetch_error", "load_error")
        b["stale"] += bool(r["stale"])
        b["chapters"].append({k: r[k] for k in ("chapter_id", "label", "status", "fetched_at", "loaded_at",
                                                 "error", "provisions")} | {"stale": bool(r["stale"])})
    chapters = [c for b in books.values() for c in b["chapters"]]
    totals = {"chapters": len(chapters),
              "loaded": sum(c["status"] == "loaded" for c in chapters),
              "errors": sum(c["status"] in ("fetch_error", "load_error") for c in chapters),
              "stale": sum(c["stale"] for c in chapters)}
    totals["fetched"] = sum(c["status"] == "fetched" for c in chapters)
    totals["pending"] = sum(c["status"] == "pending" for c in chapters)
    return {"units": units, "totals": totals, "sourcebooks": list(books.values())}


# ----------------------------------------------------------------------------- HTTP

RUNNER: JobRunner | None = None
LABELS = {"handbook": "Fetch & load handbook tree", "glossary": "Fetch & load glossary",
          "pending": "all pending / changed chapters"}
STEP_LABELS = {"fetch": "Fetch", "load": "Load", "both": "Fetch & load"}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # keep the console quiet
        pass

    def _send(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, data, code: int = 200) -> None:
        self._send(code, json.dumps(data, ensure_ascii=False).encode("utf-8"))

    def do_GET(self):
        url = urlsplit(self.path)
        qs = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path in ("/", "/index.html"):
            self._send(200, INDEX_HTML.read_bytes(), "text/html; charset=utf-8")
        elif url.path == "/browse":
            self._send(200, BROWSE_HTML.read_bytes(), "text/html; charset=utf-8")
        elif url.path == "/graph":
            self._send(200, GRAPH_HTML.read_bytes(), "text/html; charset=utf-8")
        elif url.path == "/update":
            self._send(200, UPDATE_HTML.read_bytes(), "text/html; charset=utf-8")
        elif url.path == "/stats":  # the stats now live on the overview page; old links still work
            self.send_response(302)
            self.send_header("Location", "/")
            self.end_headers()
        elif url.path == "/api/state":
            self._json(db_state() | {"job": RUNNER.state()})
        elif url.path in ("/api/node", "/api/search", "/api/graph-data", "/api/full-graph", "/api/stats"):
            conn = connect(PATHS.db_file)
            try:
                if url.path == "/api/search":
                    return self._json(browse.search(conn, qs.get("q", "")))
                if url.path == "/api/full-graph":
                    return self._json(browse.full_graph_data(conn))
                if url.path == "/api/graph-data":
                    node_id = browse.resolve(conn, qs.get("id"), qs.get("link"))
                    if node_id is None:
                        return self._json({"error": "node not found"}, 404)
                    return self._json(browse.graph_data(conn, node_id))
                if url.path == "/api/stats":
                    return self._json(browse.stats(conn))
                node_id = browse.resolve(conn, qs.get("id"), qs.get("link"))
                detail = browse.node_detail(conn, node_id)
                if detail is None:
                    return self._json({"error": f"not in the database (yet): {node_id or qs.get('link')}"}, 404)
                self._json(detail)
            finally:
                conn.close()
        else:
            self._send(404, b"not found", "text/plain")

    def do_POST(self):
        # JSON content type forces a CORS preflight, so other websites cannot trigger jobs.
        if not self.headers.get("Content-Type", "").startswith("application/json"):
            return self._json({"error": "JSON required"}, 415)
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if self.path == "/api/stop":
            RUNNER.stop.set()
            return self._json({"ok": True})
        if self.path != "/api/run":
            return self._send(404, b"not found", "text/plain")
        kind, target = body.get("action"), (body.get("id") or "").strip().lower() or None
        if kind in ("sourcebook", "chapter") and not target:
            return self._json({"error": "id required"}, 400)
        step = body.get("step") or "both"
        if kind not in ("handbook", "glossary", "pending", "sourcebook", "chapter") or step not in STEPS:
            return self._json({"error": "unknown action"}, 400)
        if kind in ("handbook", "glossary"):
            label = LABELS[kind]
        else:
            label = f"{STEP_LABELS[step]} " + (LABELS.get(kind) or f"{kind} {target}")
        if not RUNNER.start(label, _job(kind, target, step)):
            return self._json({"error": "a job is already running"}, 409)
        self._json({"ok": True})


class _Server(ThreadingHTTPServer):
    # On Windows, SO_REUSEADDR (the http.server default) lets a second server silently bind the same port
    # while the old one keeps answering. Take the port exclusively instead, so a second start fails loudly.
    allow_reuse_address = False

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def serve(port: int = 8765, open_browser: bool = True) -> None:
    global RUNNER
    load_settings(require_api=False)
    try:
        server = _Server(("127.0.0.1", port), Handler)
    except OSError:
        log.error("port %d is already in use: another `fca web` is probably still running. "
                  "Close it (Ctrl+C in its terminal) or use --port.", port)
        return
    RUNNER = JobRunner()
    url = f"http://127.0.0.1:{port}/"
    log.info("FCA web UI on %s  (Ctrl+C to stop)", url)
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    finally:
        RUNNER.stop.set()
        server.server_close()
