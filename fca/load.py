"""Load raw JSON files into SQLite, one unit of work per transaction.

A unit ('tree', 'glossary', 'chapter:{id}') is (re)loaded when the sha256 of its file differs from
`source_unit.loaded_hash`. Loading a unit deletes the rows and outgoing edges it produced last time and
inserts the new ones; an error rolls back that unit only.
"""
from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from fca.config import Paths
from fca.db import transaction
from fca.htmltext import parse_html
from fca.links import Target, classify, provision_key, rel_for_href, rel_for_meta

log = logging.getLogger(__name__)

TREE_KIND = {"blocks": "block", "block": "block"}


# ----------------------------------------------------------------------------- helpers

def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def read_json(path: Path) -> Any:
    return json.loads(path.read_bytes().decode("utf-8-sig"))


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def mtime_iso(path: Path) -> str:
    return datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat(timespec="seconds")


def _norm(s: str | None) -> str:
    return " ".join((s or "").upper().split())


class EdgeWriter:
    """Inserts edges (deduplicated by PK) and the document rows that external links need."""

    def __init__(self, conn: sqlite3.Connection, unit_id: str):
        self.conn = conn
        self.unit_id = unit_id
        self.count = 0

    def add(self, src_id: str, src_kind: str, target: Target, rel: str, raw_link: str | None = None,
            doc_type: str | None = None, doc_name: str | None = None) -> None:
        if target.node_id == src_id:
            return
        if target.kind == "document":
            self.conn.execute(
                "INSERT INTO document(node_id, doc_type, name, url) VALUES (?,?,?,?) "
                "ON CONFLICT(node_id) DO UPDATE SET "
                " doc_type = COALESCE(document.doc_type, excluded.doc_type),"
                " name = COALESCE(document.name, excluded.name)",
                (target.node_id, doc_type, doc_name, target.node_id[4:]),
            )
        cur = self.conn.execute(
            "INSERT OR IGNORE INTO edge(src_id, src_kind, dst_id, dst_kind, dst_chapter, rel, raw_link, unit_id) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (src_id, src_kind, target.node_id, target.kind, target.chapter, rel, raw_link, self.unit_id),
        )
        self.count += cur.rowcount

    def add_meta(self, src_id: str, src_kind: str, metadata: list | None) -> None:
        for md in metadata or []:
            if not isinstance(md, dict):
                continue
            target = classify(md.get("link"))
            if target:
                self.add(src_id, src_kind, target, rel_for_meta(md.get("Tag"), src_kind, target),
                         md.get("link"), doc_type=md.get("Tag"), doc_name=md.get("name"))

    def add_hrefs(self, src_id: str, src_kind: str, hrefs: list[str]) -> None:
        for href in hrefs:
            target = classify(href)
            if target:
                self.add(src_id, src_kind, target, rel_for_href(src_kind, target), href, doc_type="Link")


def _fts(conn: sqlite3.Connection, node_id: str, kind: str, unit_id: str, title: str | None, body: str) -> None:
    conn.execute("INSERT INTO text_fts(node_id, kind, unit_id, title, body) VALUES (?,?,?,?,?)",
                 (node_id, kind, unit_id, title or "", body))


def _clear_unit(conn: sqlite3.Connection, unit_id: str) -> None:
    conn.execute("DELETE FROM text_fts WHERE unit_id = ?", (unit_id,))
    conn.execute("DELETE FROM edge WHERE unit_id = ?", (unit_id,))


# ----------------------------------------------------------------------------- tree

def load_tree(conn: sqlite3.Connection, paths: Paths, data: dict) -> dict:
    if not isinstance(data, dict) or not isinstance(data.get("tree"), list):
        raise ValueError("tree file has no 'tree' list")
    _clear_unit(conn, "tree")
    conn.execute("DELETE FROM handbook_node")
    edges = EdgeWriter(conn, "tree")
    chapters: list[tuple[str, str | None, str | None]] = []
    stats = {"nodes": 0, "skipped": 0, "duplicates": 0}

    def walk(nodes: list, parent_id: str | None, parent_kind: str | None,
             sourcebook_id: str | None, chapter_id: str | None, depth: int) -> None:
        for order, node in enumerate(nodes or []):
            if not isinstance(node, dict) or node.get("isDeleted"):
                stats["skipped"] += 1
                continue
            node_id = str(node.get("entityId") or "").strip().lower()
            if not node_id:
                stats["skipped"] += 1
                continue
            kind = TREE_KIND.get(node.get("type"), node.get("type") or "unknown")
            sb = node_id if kind == "sourcebook" else sourcebook_id
            ch = node_id if kind == "chapter" else chapter_id
            cur = conn.execute(
                "INSERT OR IGNORE INTO handbook_node(node_id, kind, label, contains, parent_id, sort_order, depth,"
                " last_modified, sourcebook_id, chapter_id) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (node_id, kind, node.get("name"), node.get("contains"), parent_id, order, depth,
                 node.get("lastmodifieddate"), sb, ch),
            )
            if cur.rowcount == 0:
                stats["duplicates"] += 1
                log.warning("tree: duplicate entityId %r ignored", node_id)
                continue
            stats["nodes"] += 1
            if parent_id:
                edges.add(parent_id, parent_kind, Target(kind, node_id, ch), "CONTAINS")
            if kind == "chapter":
                chapters.append((node_id, sb, node.get("lastmodifieddate")))
            walk(node.get("parts"), node_id, kind, sb, ch, depth + 1)

    walk(data["tree"], None, None, None, None, 0)
    stats["chapters"] = len(chapters)
    stats["removed_chapters"] = _sync_chapter_units(conn, paths, chapters)
    return stats


def _sync_chapter_units(conn: sqlite3.Connection, paths: Paths,
                        chapters: list[tuple[str, str | None, str | None]]) -> int:
    """Create/refresh one source_unit per chapter in the tree; retire chapters that left the tree."""
    current = set()
    for seq, (chapter_id, sourcebook_id, last_modified) in enumerate(chapters):
        unit_id = f"chapter:{chapter_id}"
        current.add(unit_id)
        file_path = paths.rel(paths.chapter_file(sourcebook_id or "_unknown", chapter_id))
        conn.execute(
            "INSERT INTO source_unit(unit_id, kind, sourcebook_id, chapter_id, file_path, seq, tree_last_modified, status)"
            " VALUES (?, 'chapter', ?, ?, ?, ?, ?, 'pending')"
            " ON CONFLICT(unit_id) DO UPDATE SET sourcebook_id = excluded.sourcebook_id,"
            "  chapter_id = excluded.chapter_id, file_path = excluded.file_path, seq = excluded.seq,"
            "  tree_last_modified = excluded.tree_last_modified,"
            "  status = CASE WHEN source_unit.status = 'removed' THEN 'pending' ELSE source_unit.status END",
            (unit_id, sourcebook_id, chapter_id, file_path, seq, last_modified),
        )
    removed = 0
    for row in conn.execute("SELECT unit_id, chapter_id FROM source_unit WHERE kind = 'chapter' AND status <> 'removed'").fetchall():
        if row["unit_id"] not in current:
            _clear_unit(conn, row["unit_id"])
            conn.execute("DELETE FROM provision WHERE chapter_id = ?", (row["chapter_id"],))
            conn.execute("UPDATE source_unit SET status = 'removed', loaded_hash = NULL WHERE unit_id = ?",
                         (row["unit_id"],))
            removed += 1
    return removed


# ----------------------------------------------------------------------------- glossary

def load_glossary(conn: sqlite3.Connection, data: dict) -> dict:
    if not isinstance(data, dict) or not isinstance(data.get("glossary"), list):
        raise ValueError("glossary file has no 'glossary' list")
    _clear_unit(conn, "glossary")
    conn.execute("DELETE FROM term")
    edges = EdgeWriter(conn, "glossary")
    stats = {"terms": 0, "skipped": 0, "duplicates": 0}
    for t in data["glossary"]:
        term_id = str((t or {}).get("TermId") or "").strip()
        if not term_id:
            stats["skipped"] += 1
            continue
        html = t.get("GlossaryHtml") or ""
        text, hrefs = parse_html(html)
        cur = conn.execute(
            "INSERT OR IGNORE INTO term(node_id, term, definition_html) VALUES (?,?,?)",
            (term_id, t.get("Term"), html),
        )
        if cur.rowcount == 0:
            stats["duplicates"] += 1
            continue
        stats["terms"] += 1
        _fts(conn, term_id, "term", "glossary", t.get("Term"), text)
        edges.add_meta(term_id, "term", t.get("MetaData") or t.get("metaData"))
        edges.add_hrefs(term_id, "term", hrefs)
    stats["edges"] = edges.count
    return stats


# ----------------------------------------------------------------------------- chapter

def _section_lookup(conn: sqlite3.Connection, chapter_id: str) -> tuple[dict, dict]:
    by_cite, by_label = {}, {}
    for r in conn.execute("SELECT node_id, contains, label FROM handbook_node WHERE chapter_id = ? AND kind = 'section'",
                          (chapter_id,)):
        if r["contains"]:
            by_cite.setdefault(_norm(r["contains"]), r["node_id"])
        if r["label"]:
            by_label.setdefault(_norm(r["label"]), r["node_id"])
    return by_cite, by_label


def match_section(provision_name: str | None, section_name: str | None,
                  by_cite: dict, by_label: dict) -> str | None:
    """'PRIN 1.1.1' -> section whose `contains` is 'PRIN 1.1'; else match on the section's name."""
    name = _norm(provision_name)
    if "." in name:
        cite = name.rsplit(".", 1)[0]
        hit = by_cite.get(cite)
        if hit:
            return hit
        # in the real tree a section's `contains` is its id, and the citation starts its name:
        # 'PRIN 1.1 Application and purpose'
        for label, node_id in by_label.items():
            if label == cite or label.startswith(cite + " "):
                return node_id
    sec = _norm(section_name)
    if sec:
        if sec in by_label:
            return by_label[sec]
        for label, node_id in by_label.items():
            if label.endswith(" " + sec):
                return node_id
    return None


def load_chapter(conn: sqlite3.Connection, chapter_id: str, data: dict) -> dict:
    provisions = data.get("provision") if isinstance(data, dict) else None
    if not isinstance(provisions, list):
        raise ValueError("chapter file has no 'provision' list")
    unit_id = f"chapter:{chapter_id}"
    _clear_unit(conn, unit_id)
    conn.execute("DELETE FROM provision WHERE chapter_id = ?", (chapter_id,))
    by_cite, by_label = _section_lookup(conn, chapter_id)
    edges = EdgeWriter(conn, unit_id)
    stats = {"provisions": 0, "no_section": 0, "duplicates": 0, "skipped": 0}
    seen_pids: set[str] = set()
    for p in provisions:
        pid = str((p or {}).get("ProvisionId") or "").strip()
        if not pid:
            stats["skipped"] += 1
            continue
        if pid in seen_pids:
            stats["duplicates"] += 1
            continue
        seen_pids.add(pid)
        section_id = match_section(p.get("ProvisionName"), p.get("SectionName"), by_cite, by_label)
        if section_id is None:
            stats["no_section"] += 1
        key = provision_key(chapter_id, section_id, pid)
        html = p.get("Content") or ""
        text, hrefs = parse_html(html)
        conn.execute(
            "INSERT INTO provision(node_id, chapter_id, section_id, provision_id, name, type, effective_date,"
            " subsection, content_html) VALUES (?,?,?,?,?,?,?,?,?)",
            (key, chapter_id, section_id, pid, p.get("ProvisionName"), p.get("ProvisionType"),
             p.get("ProvisionDate"), p.get("SubSectionName"), html),
        )
        stats["provisions"] += 1
        parent_id, parent_kind = (section_id, "section") if section_id else (chapter_id, "chapter")
        edges.add(parent_id, parent_kind, Target("provision", key, chapter_id), "CONTAINS")
        title = " ".join(x for x in (p.get("ProvisionName"), p.get("SubSectionName")) if x)
        _fts(conn, key, "provision", unit_id, title, text)
        edges.add_meta(key, "provision", p.get("metaData") or p.get("MetaData"))
        edges.add_hrefs(key, "provision", hrefs)
    stats["edges"] = edges.count
    return stats


# ----------------------------------------------------------------------------- orchestration

@dataclass
class LoadReport:
    loaded: list[tuple[str, dict]] = field(default_factory=list)
    skipped: int = 0
    failed: list[tuple[str, str]] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)


def _ensure_unit(conn: sqlite3.Connection, unit_id: str, kind: str, file_path: str) -> sqlite3.Row:
    conn.execute("INSERT OR IGNORE INTO source_unit(unit_id, kind, file_path) VALUES (?,?,?)",
                 (unit_id, kind, file_path))
    return conn.execute("SELECT * FROM source_unit WHERE unit_id = ?", (unit_id,)).fetchone()


def _run_unit(conn: sqlite3.Connection, row: sqlite3.Row, path: Path, force: bool,
              loader: Callable[[Any], dict], report: LoadReport) -> None:
    unit_id = row["unit_id"]
    file_hash = sha256_file(path)
    conn.execute("UPDATE source_unit SET file_hash = ?, fetched_at = COALESCE(fetched_at, ?),"
                 " status = CASE WHEN status = 'pending' THEN 'fetched' ELSE status END WHERE unit_id = ?",
                 (file_hash, mtime_iso(path), unit_id))
    if not force and file_hash == row["loaded_hash"] and row["status"] == "loaded":
        report.skipped += 1
        return
    try:
        with transaction(conn):
            stats = loader(read_json(path))
            conn.execute("UPDATE source_unit SET loaded_hash = ?, loaded_at = ?, status = 'loaded', error = NULL"
                         " WHERE unit_id = ?", (file_hash, now_iso(), unit_id))
    except Exception as exc:  # noqa: BLE001 - one bad unit must not stop the others
        log.error("load %s failed: %s", unit_id, exc)
        conn.execute("UPDATE source_unit SET status = 'load_error', error = ? WHERE unit_id = ?",
                     (f"{type(exc).__name__}: {exc}"[:2000], unit_id))
        report.failed.append((unit_id, str(exc)))
        return
    log.info("loaded %-28s %s", unit_id, " ".join(f"{k}={v}" for k, v in stats.items()))
    report.loaded.append((unit_id, stats))


def run_load(conn: sqlite3.Connection, paths: Paths, force: bool = False,
             chapters: set[str] | None = None) -> LoadReport:
    """Load tree, then glossary, then every chapter whose file changed. `chapters` limits the chapter step.

    `force` reloads unchanged files too; when `chapters` is given it applies to those chapters only,
    not to the (large) tree and glossary.
    """
    report = LoadReport()
    force_top = force and chapters is None

    for unit_id, path, loader in (
        ("tree", paths.tree_file, lambda data: load_tree(conn, paths, data)),
        ("glossary", paths.glossary_file, lambda data: load_glossary(conn, data)),
    ):
        row = _ensure_unit(conn, unit_id, unit_id, paths.rel(path))
        if path.exists():
            _run_unit(conn, row, path, force_top, loader, report)
        else:
            report.missing.append(unit_id)

    rows = conn.execute("SELECT * FROM source_unit WHERE kind = 'chapter' AND status <> 'removed' ORDER BY seq").fetchall()
    for row in rows:
        if chapters is not None and row["chapter_id"] not in chapters:
            continue
        path = paths.abs(row["file_path"])
        if not path.exists():
            continue
        _run_unit(conn, row, path, force,
                  lambda data, ch=row["chapter_id"]: load_chapter(conn, ch, data), report)

    conn.execute("DELETE FROM document WHERE node_id NOT IN (SELECT dst_id FROM edge WHERE dst_kind = 'document')")
    return report
