"""Fetch raw JSON from the API into data/raw. Never writes content tables; only source_unit bookkeeping.

The chapter list comes from the DB (source_unit rows created when the tree is loaded), so the order is:
    fetch tree -> load -> fetch chapters -> load
"""
from __future__ import annotations

import hashlib
import logging
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import requests

from fca.api import ApiError, FcaClient, NotFoundError, save_atomic
from fca.config import Paths, Settings
from fca.load import mtime_iso, now_iso

log = logging.getLogger(__name__)

MAX_CONSECUTIVE_FAILURES = 5


def _mark_fetched(conn: sqlite3.Connection, unit_id: str, kind: str, file_path: str, raw: bytes) -> None:
    file_hash = hashlib.sha256(raw).hexdigest()
    conn.execute("INSERT OR IGNORE INTO source_unit(unit_id, kind, file_path) VALUES (?,?,?)",
                 (unit_id, kind, file_path))
    conn.execute(
        "UPDATE source_unit SET file_path = ?, fetched_at = ?, file_hash = ?, error = NULL,"
        " status = CASE WHEN loaded_hash = ? THEN 'loaded' ELSE 'fetched' END WHERE unit_id = ?",
        (file_path, now_iso(), file_hash, file_hash, unit_id),
    )


def fetch_tree(client: FcaClient, settings: Settings, paths: Paths, conn: sqlite3.Connection) -> None:
    raw, data = client.post("get_all_handbook_tree", {"timeline_date": settings.timeline_date})
    if not isinstance(data, dict) or not isinstance(data.get("tree"), list):
        raise ApiError("get_all_handbook_tree: response has no 'tree' list")
    save_atomic(raw, paths.tree_file)
    _mark_fetched(conn, "tree", "tree", paths.rel(paths.tree_file), raw)
    log.info("tree saved: %s (%d top-level blocks, %.1f MB)", paths.rel(paths.tree_file),
             len(data["tree"]), len(raw) / 1e6)


def fetch_glossary(client: FcaClient, settings: Settings, paths: Paths, conn: sqlite3.Connection,
                   filter_by: str | None = None) -> None:
    body = {"timeline_date": settings.timeline_date, "is_metadata_required": True}
    if filter_by:
        body["filter_by"] = filter_by
    raw, data = client.post("get_latest_glossary", body)
    if not isinstance(data, dict) or not isinstance(data.get("glossary"), list):
        raise ApiError("get_latest_glossary: response has no 'glossary' list")
    path = paths.glossary_file if not filter_by else paths.glossary_file.with_name(f"glossary_{filter_by}.json")
    save_atomic(raw, path)
    if not filter_by:  # only the full glossary is a load unit
        _mark_fetched(conn, "glossary", "glossary", paths.rel(path), raw)
    log.info("glossary saved: %s (%d terms, %.1f MB)", paths.rel(path), len(data["glossary"]), len(raw) / 1e6)


# ----------------------------------------------------------------------------- chapters

@dataclass
class ChapterJob:
    unit_id: str
    chapter_id: str
    sourcebook_id: str
    sourcebook_code: str   # value for the API 'sourcebook' parameter, e.g. 'PRIN'
    path: Path
    reason: str            # missing | error | stale | forced | requested


def select_chapters(conn: sqlite3.Connection, paths: Paths, *, sourcebooks: list[str] | None = None,
                    chapters: list[str] | None = None, force: bool = False, stale: bool = False,
                    limit: int | None = None) -> list[ChapterJob]:
    rows = conn.execute(
        "SELECT u.*, sb.contains AS sb_code FROM source_unit u"
        " LEFT JOIN handbook_node sb ON sb.node_id = u.sourcebook_id"
        " WHERE u.kind = 'chapter' AND u.status <> 'removed' ORDER BY u.seq"
    ).fetchall()
    if not rows:
        raise RuntimeError("no chapters in the DB: run `python -m fca fetch tree` then `python -m fca load` first")

    wanted_sb = {s.lower() for s in sourcebooks or []}
    wanted_ch = {c.lower() for c in chapters or []}
    known = {r["chapter_id"] for r in rows}
    for c in sorted(wanted_ch - known):
        log.warning("chapter %r is not in the tree; ignored", c)

    jobs: list[ChapterJob] = []
    for r in rows:
        sb_code = (r["sb_code"] or r["sourcebook_id"] or "").strip()
        if wanted_sb and r["sourcebook_id"] not in wanted_sb and sb_code.lower() not in wanted_sb:
            continue
        path = paths.abs(r["file_path"])
        exists = path.exists()
        if wanted_ch:
            if r["chapter_id"] not in wanted_ch:
                continue
            reason = "requested"
        elif force:
            reason = "forced"
        elif not exists:
            reason = "missing"
        elif r["status"] == "fetch_error":
            reason = "error"
        elif r["status"] == "not_available":
            continue
        elif stale and _is_stale(r, path):
            reason = "stale"
        else:
            continue
        jobs.append(ChapterJob(r["unit_id"], r["chapter_id"], r["sourcebook_id"], sb_code, path, reason))
    return jobs[:limit] if limit else jobs


def _is_stale(row: sqlite3.Row, path: Path) -> bool:
    fetched = row["fetched_at"] or mtime_iso(path)
    return bool(row["tree_last_modified"]) and row["tree_last_modified"] > fetched[:10]


@dataclass
class FetchReport:
    ok: list[str] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)
    aborted: str | None = None


def fetch_chapters(client: FcaClient, settings: Settings, paths: Paths, conn: sqlite3.Connection,
                   jobs: list[ChapterJob], delay: float | None = None,
                   stop: threading.Event | None = None) -> FetchReport:
    """Fetch chapters one at a time. `stop` (optional) ends the wave cleanly between two calls."""
    delay = settings.delay_seconds if delay is None else delay
    report = FetchReport()
    consecutive = 0
    for i, job in enumerate(jobs, 1):
        wait = delay if i > 1 else 0
        if stop is not None and stop.wait(wait):
            report.aborted = "stopped by user"
            log.warning("stopped by user after %d chapter(s)", i - 1)
            break
        if stop is None and wait > 0:
            time.sleep(wait)
        label = f"[{i}/{len(jobs)}] {job.chapter_id} ({job.reason})"
        try:
            raw, data = client.post(
                "get_latest_handbook_provisions",
                {"timeline_date": settings.timeline_date, "chapter_id": job.chapter_id, "is_metadata_required": True},
                params={"sourcebook": job.sourcebook_code, "chapter": job.chapter_id},
            )
            if not isinstance(data, dict) or not isinstance(data.get("provision"), list):
                raise ApiError("response has no 'provision' list")
            save_atomic(raw, job.path)
            _mark_fetched(conn, job.unit_id, "chapter", paths.rel(job.path), raw)
            n = len(data["provision"])
            (log.warning if n == 0 else log.info)("%s saved, %d provisions", label, n)
            report.ok.append(job.chapter_id)
            consecutive = 0
        except NotFoundError as exc:
            msg = f"{type(exc).__name__}: {exc}"
            log.info("%s skipped (no provisions available)", label)
            conn.execute("UPDATE source_unit SET status = 'not_available', error = NULL WHERE unit_id = ?",
                         (job.unit_id,))
            report.ok.append(job.chapter_id)
            consecutive = 0
        except (ApiError, requests.RequestException, OSError) as exc:
            msg = f"{type(exc).__name__}: {exc}"
            log.error("%s failed: %s", label, msg)
            conn.execute("UPDATE source_unit SET status = 'fetch_error', error = ? WHERE unit_id = ?",
                         (msg[:2000], job.unit_id))
            report.failed.append((job.chapter_id, msg))
            consecutive += 1
            if isinstance(exc, ApiError) and exc.fatal:
                report.aborted = f"authentication error ({exc.status}); check FCA_API_TOKEN"
            elif consecutive >= MAX_CONSECUTIVE_FAILURES:
                report.aborted = f"{consecutive} failures in a row; the API may be down"
            if report.aborted:
                log.error("stopping wave: %s", report.aborted)
                break
    return report
