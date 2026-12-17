"""Progress and data-quality summary."""
from __future__ import annotations

import sqlite3


def _rows(conn: sqlite3.Connection, sql: str, *args) -> list[sqlite3.Row]:
    return conn.execute(sql, args).fetchall()


def report(conn: sqlite3.Connection, samples: int = 10) -> str:
    out: list[str] = []
    add = out.append

    add("== Units")
    for r in _rows(conn, "SELECT kind, status, COUNT(*) n FROM source_unit GROUP BY kind, status ORDER BY kind, status"):
        add(f"  {r['kind']:<9} {r['status']:<12} {r['n']:>6}")
    stale = conn.execute("SELECT COUNT(*) FROM stale_chapters").fetchone()[0]
    add(f"  stale chapters (tree changed since fetch): {stale}")

    add("\n== Chapters by sourcebook (loaded / total)")
    sb_rows = _rows(conn,
        "SELECT u.sourcebook_id sb, SUM(u.status = 'loaded') loaded, COUNT(*) total"
        " FROM source_unit u WHERE u.kind = 'chapter' AND u.status <> 'removed'"
        " GROUP BY u.sourcebook_id HAVING loaded > 0 ORDER BY u.sourcebook_id")
    for r in sb_rows:
        add(f"  {r['sb']:<10} {r['loaded']:>4} / {r['total']}")
    if not sb_rows:
        add("  (none loaded yet)")

    add("\n== Rows")
    for r in _rows(conn, "SELECT kind, COUNT(*) n FROM handbook_node GROUP BY kind ORDER BY MIN(depth)"):
        add(f"  handbook_node.{r['kind']:<12} {r['n']:>8}")
    for table in ("provision", "term", "document", "edge"):
        add(f"  {table:<26} {conn.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]:>8}")
    no_sec = conn.execute("SELECT COUNT(*) FROM provision WHERE section_id IS NULL").fetchone()[0]
    add(f"  provisions without a section {no_sec:>5}")

    add("\n== Edges by relation")
    for r in _rows(conn, "SELECT rel, COUNT(*) n FROM edge GROUP BY rel ORDER BY n DESC"):
        add(f"  {r['rel']:<14} {r['n']:>8}")

    add("\n== Broken links")
    by_reason = _rows(conn, "SELECT reason, COUNT(*) n FROM broken_links GROUP BY reason ORDER BY n DESC")
    if not by_reason:
        add("  none")
    for r in by_reason:
        add(f"  {r['reason']:<16} {r['n']:>8}")
    waiting = _rows(conn,
        "SELECT dst_chapter, COUNT(*) n FROM broken_links WHERE reason = 'not fetched yet' AND dst_chapter IS NOT NULL"
        " GROUP BY dst_chapter ORDER BY n DESC LIMIT ?", samples)
    if waiting:
        add("  most-wanted chapters not loaded yet: " + ", ".join(f"{r['dst_chapter']} ({r['n']})" for r in waiting))
    for reason in ("broken", "not understood"):
        rows = _rows(conn, "SELECT src_id, dst_id, raw_link FROM broken_links WHERE reason = ? LIMIT ?", reason, samples)
        if rows:
            add(f"  sample '{reason}':")
            for r in rows:
                add(f"    {r['src_id']} -> {r['dst_id']}   (raw: {r['raw_link']})")

    errors = _rows(conn, "SELECT unit_id, status, error FROM source_unit WHERE status IN ('fetch_error', 'load_error')"
                         " ORDER BY unit_id LIMIT ?", samples)
    if errors:
        add("\n== Errors")
        for r in errors:
            add(f"  {r['unit_id']:<24} {r['status']:<11} {(r['error'] or '')[:150]}")
    return "\n".join(out)
