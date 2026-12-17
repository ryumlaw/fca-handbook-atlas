"""Read-only queries for the Browse page: node detail (with links in/out) and full-text search."""
from __future__ import annotations

import re
import sqlite3

from fca.links import classify

EDGE_LIMIT = 300


def _label(conn: sqlite3.Connection, node_id: str) -> tuple[str | None, str | None]:
    """(kind, label) of any node, or (None, None) if it is not in the DB."""
    for sql in ("SELECT kind, label FROM handbook_node WHERE node_id = ?",
                "SELECT 'provision', name FROM provision WHERE node_id = ?",
                "SELECT 'term', term FROM term WHERE node_id = ?",
                "SELECT 'document', COALESCE(name, url) FROM document WHERE node_id = ?"):
        r = conn.execute(sql, (node_id,)).fetchone()
        if r:
            return r[0], r[1]
    return None, None


def _provision_by_pid(conn: sqlite3.Connection, chapter: str | None, node_id: str) -> str | None:
    """Links may use a different section part than our key: fall back to chapter + ProvisionId."""
    pid = node_id.rsplit("#", 1)[-1]
    r = conn.execute("SELECT node_id FROM provision WHERE chapter_id = ? AND provision_id = ?", (chapter, pid)).fetchone()
    return r[0] if r else None


def resolve(conn: sqlite3.Connection, node_id: str | None = None, link: str | None = None) -> str | None:
    """Turn an id or a raw link (from the HTML) into a node id present in the DB."""
    if link is not None:
        target = classify(link)
        if target is None:
            return None
        node_id = target.node_id
        if target.kind == "provision" and _label(conn, node_id)[0] is None:
            return _provision_by_pid(conn, target.chapter, node_id) or node_id
    return node_id


def _breadcrumbs(conn: sqlite3.Connection, start: str | None) -> list[dict]:
    crumbs, seen = [], set()
    while start and start not in seen:
        seen.add(start)
        r = conn.execute("SELECT node_id, kind, label, contains, parent_id FROM handbook_node WHERE node_id = ?",
                         (start,)).fetchone()
        if not r:
            break
        # sections have their own id in `contains` (e.g. 'prin1s1'), so only use it when it is a real citation
        cite = r["contains"] if r["contains"] and r["contains"].lower() != r["node_id"] else None
        crumbs.append({"id": r["node_id"], "kind": r["kind"], "label": cite or r["label"]})
        start = r["parent_id"]
    return crumbs[::-1]


def _edges(conn: sqlite3.Connection, sql: str, args: tuple, other: str) -> list[dict]:
    out = []
    for r in conn.execute(sql + f" LIMIT {EDGE_LIMIT}", args):
        kind, label = _label(conn, r[other])
        out.append({"rel": r["rel"], "id": r[other], "kind": kind or r[f"{other[:3]}_kind"],
                    "label": label, "exists": kind is not None})
    return out


def _outline(conn: sqlite3.Connection, chapter_id: str, section_id: str | None = None) -> list[dict]:
    """Provisions of a chapter (or one section), grouped by section in handbook order, with their HTML."""
    where, args = ("p.section_id = ?", (section_id,)) if section_id else ("p.chapter_id = ?", (chapter_id,))
    groups: list[dict] = []
    for r in conn.execute(
            "SELECT p.node_id, p.name, p.type, p.subsection, p.content_html, p.section_id, s.label AS section_label"
            " FROM provision p LEFT JOIN handbook_node s ON s.node_id = p.section_id"
            f" WHERE {where} ORDER BY s.sort_order IS NULL, s.sort_order, p.rowid", args):
        if not groups or groups[-1]["id"] != r["section_id"]:
            groups.append({"id": r["section_id"], "label": r["section_label"] or "Other provisions", "provisions": []})
        groups[-1]["provisions"].append({"id": r["node_id"], "name": r["name"], "type": r["type"],
                                         "subsection": r["subsection"], "html": r["content_html"]})
    return groups


def _child_info(conn: sqlite3.Connection, child: dict) -> dict:
    """Add provision count + status to chapter children (shown on sourcebook pages)."""
    if child["kind"] == "chapter":
        child["provisions"] = conn.execute("SELECT COUNT(*) FROM provision WHERE chapter_id = ?",
                                           (child["id"],)).fetchone()[0]
        u = conn.execute("SELECT status FROM source_unit WHERE unit_id = ?", (f"chapter:{child['id']}",)).fetchone()
        child["status"] = u[0] if u else None
    return child


def node_detail(conn: sqlite3.Connection, node_id: str | None) -> dict | None:
    if not node_id:  # root: list the blocks
        children = [{"id": r["node_id"], "kind": r["kind"], "label": r["label"]} for r in conn.execute(
            "SELECT node_id, kind, label FROM handbook_node WHERE parent_id IS NULL ORDER BY sort_order")]
        return {"id": "", "kind": "root", "title": "FCA Handbook Atlas", "children": children,
                "breadcrumbs": [], "out": [], "in": []}

    d: dict = {"id": node_id, "children": [], "html": None, "text": None, "meta": {}}
    h = conn.execute("SELECT * FROM handbook_node WHERE node_id = ?", (node_id,)).fetchone()
    p = None if h else conn.execute("SELECT * FROM provision WHERE node_id = ?", (node_id,)).fetchone()
    t = None if h or p else conn.execute("SELECT * FROM term WHERE node_id = ?", (node_id,)).fetchone()
    doc = None if h or p or t else conn.execute("SELECT * FROM document WHERE node_id = ?", (node_id,)).fetchone()

    if h:
        d.update(kind=h["kind"], title=h["label"], breadcrumbs=_breadcrumbs(conn, h["parent_id"]))
        d["meta"] = {"last modified": h["last_modified"]}
        d["children"] = [{"id": r["node_id"], "kind": r["kind"], "label": r["label"]} for r in conn.execute(
            "SELECT node_id, kind, label FROM handbook_node WHERE parent_id = ? ORDER BY sort_order", (node_id,))]
        prov_sql = ("SELECT node_id, name, type, subsection FROM provision WHERE section_id = ? ORDER BY rowid"
                    if h["kind"] == "section" else
                    "SELECT node_id, name, type, subsection FROM provision WHERE chapter_id = ? AND section_id IS NULL"
                    " ORDER BY rowid")
        d["children"] += [{"id": r["node_id"], "kind": "provision",
                           "label": " · ".join(x for x in (r["name"], r["type"], r["subsection"]) if x)}
                          for r in conn.execute(prov_sql, (node_id,))]
        d["children"] = [_child_info(conn, c) for c in d["children"]]
        if h["kind"] == "chapter":
            u = conn.execute("SELECT status FROM source_unit WHERE unit_id = ?", (f"chapter:{node_id}",)).fetchone()
            d["meta"]["status"] = u["status"] if u else None
            d["outline"] = _outline(conn, node_id)
        elif h["kind"] == "section":
            d["outline"] = _outline(conn, h["chapter_id"], node_id)
    elif p:
        d.update(kind="provision", title=p["name"], html=p["content_html"],
                 breadcrumbs=_breadcrumbs(conn, p["section_id"] or p["chapter_id"]))
        d["meta"] = {"type": p["type"], "subsection": p["subsection"], "date": p["effective_date"]}
    elif t:
        d.update(kind="term", title=t["term"], html=t["definition_html"],
                 breadcrumbs=[{"id": "", "kind": "glossary", "label": "Glossary"}])
        d["meta"] = {"term id": t["node_id"]}
    elif doc:
        d.update(kind="document", title=doc["name"] or doc["url"], breadcrumbs=[])
        d["meta"] = {"type": doc["doc_type"], "link": doc["url"]}
    else:
        return None

    d["out"] = _edges(conn, "SELECT rel, dst_id, dst_kind FROM edge WHERE src_id = ? AND rel <> 'CONTAINS'"
                            " ORDER BY rel, dst_id", (node_id,), "dst_id")
    if d["kind"] == "provision":
        pid = node_id.rsplit("#", 1)[-1]
        d["in"] = _edges(conn, "SELECT rel, src_id, src_kind FROM edge WHERE rel <> 'CONTAINS' AND (dst_id = ?"
                               " OR (dst_kind = 'provision' AND dst_chapter = ? AND substr(dst_id, instr(dst_id, '#') + 1) = ?))"
                               " ORDER BY rel, src_id", (node_id, p["chapter_id"], pid), "src_id")
    else:
        d["in"] = _edges(conn, "SELECT rel, src_id, src_kind FROM edge WHERE dst_id = ? AND rel <> 'CONTAINS'"
                               " ORDER BY rel, src_id", (node_id,), "src_id")
    d["meta"] = {k: v for k, v in d["meta"].items() if v}
    return d


_WORD = re.compile(r"[\w.]+", re.UNICODE)


def search(conn: sqlite3.Connection, q: str, limit: int = 50) -> list[dict]:
    """Full-text search over provisions and terms. Every word must match; the last one as a prefix."""
    words = _WORD.findall(q or "")
    if not words:
        return []
    query = " ".join(f'"{w}"' for w in words[:-1]) + f' "{words[-1]}"*'
    rows = conn.execute(
        "SELECT node_id, kind, title, snippet(text_fts, 4, char(2), char(3), ' … ', 14) AS snip"
        " FROM text_fts WHERE text_fts MATCH ? ORDER BY rank LIMIT ?", (query.strip(), limit)).fetchall()
    return [{"id": r["node_id"], "kind": r["kind"], "label": r["title"], "snippet": r["snip"]} for r in rows]


def graph_data(conn: sqlite3.Connection, node_id: str, max_edges: int = 300) -> dict:
    """Get a node and its neighbors for graph visualization. Excludes CONTAINS edges (too verbose)."""
    kind, label = _label(conn, node_id)
    if kind is None:
        return {"error": f"node not found: {node_id}"}

    nodes = {node_id: {"id": node_id, "kind": kind, "label": label}}
    links = []

    # Outgoing edges (what this node points to)
    for edge in conn.execute(
            "SELECT rel, dst_id, dst_kind FROM edge WHERE src_id = ? AND rel <> 'CONTAINS' LIMIT ?",
            (node_id, max_edges)):
        dst_kind, dst_label = _label(conn, edge["dst_id"])
        nodes[edge["dst_id"]] = {"id": edge["dst_id"], "kind": dst_kind or edge["dst_kind"],
                                 "label": dst_label or edge["dst_id"]}
        links.append({"source": node_id, "target": edge["dst_id"], "rel": edge["rel"]})

    # Incoming edges (what points to this node)
    for edge in conn.execute(
            "SELECT rel, src_id, src_kind FROM edge WHERE dst_id = ? AND rel <> 'CONTAINS' LIMIT ?",
            (node_id, max_edges)):
        src_kind, src_label = _label(conn, edge["src_id"])
        nodes[edge["src_id"]] = {"id": edge["src_id"], "kind": src_kind or edge["src_kind"],
                                 "label": src_label or edge["src_id"]}
        links.append({"source": edge["src_id"], "target": node_id, "rel": edge["rel"]})

    return {"nodes": list(nodes.values()), "links": links}


def full_graph_data(conn: sqlite3.Connection) -> dict:
    """Provisions + glossary terms and their links (no CONTAINS edges).

    Each node's "block" is its sourcebook (the graph colours and groups by sourcebook).
    "groups" maps each sourcebook to its label and its top-level module; "modules" lists
    the top-level modules in handbook order, with their names.
    """
    labels = {r["node_id"]: r["label"] for r in conn.execute("SELECT node_id, label FROM handbook_node")}
    parents = {r["node_id"]: (r["kind"], r["parent_id"]) for r in conn.execute(
        "SELECT node_id, kind, parent_id FROM handbook_node")}
    modules = [{"id": r["node_id"], "label": r["label"]} for r in conn.execute(
        "SELECT node_id, label FROM handbook_node WHERE kind = 'block' ORDER BY sort_order")]

    def module_of(sourcebook_id: str | None) -> str | None:
        node = sourcebook_id
        while node in parents:
            kind, parent = parents[node]
            if kind == "block":
                return node
            node = parent
        return None

    nodes = {}
    chapter_sourcebook: dict[str, str | None] = {}
    for r in conn.execute("SELECT p.node_id, p.name, p.chapter_id FROM provision p"):
        chapter_id = r["chapter_id"]
        if chapter_id not in chapter_sourcebook:
            parent = parents.get(chapter_id, (None, None))[1] if chapter_id else None
            chapter_sourcebook[chapter_id] = parent  # a chapter's parent is its sourcebook
        nodes[r["node_id"]] = {
            "id": r["node_id"],
            "kind": "provision",
            "label": r["name"],
            "block": chapter_sourcebook[chapter_id] or "unassigned",
        }

    for r in conn.execute("SELECT node_id, term FROM term"):
        nodes[r["node_id"]] = {"id": r["node_id"], "kind": "term", "label": r["term"], "block": "glossary"}

    groups = {}
    for n in nodes.values():
        sb = n["block"]
        if sb not in groups:
            groups[sb] = {"label": "Glossary" if sb == "glossary" else labels.get(sb, sb),
                          "module": module_of(sb)}

    links = []
    for r in conn.execute("SELECT src_id, dst_id, rel FROM edge WHERE rel <> 'CONTAINS'"):
        if r["src_id"] in nodes and r["dst_id"] in nodes:
            links.append({"source": r["src_id"], "target": r["dst_id"], "rel": r["rel"]})

    return {"nodes": list(nodes.values()), "links": links, "groups": groups, "modules": modules}


def stats(conn: sqlite3.Connection) -> dict:
    """Get database statistics: node counts by level and total edge count."""
    result = {}

    # Count nodes by kind from handbook_node
    # The FCA glossary is a separate sourcebook (loaded with "Fetch & load glossary"), so leave it out of these counts.
    for kind in ("sourcebook", "block", "chapter", "section"):
        count = conn.execute("SELECT COUNT(*) FROM handbook_node WHERE kind = ?"
                             " AND (sourcebook_id IS NULL OR sourcebook_id <> 'glossary')", (kind,)).fetchone()[0]
        result[kind] = count

    # Count provisions
    result["provision"] = conn.execute("SELECT COUNT(*) FROM provision").fetchone()[0]

    # Count glossary terms
    result["term"] = conn.execute("SELECT COUNT(*) FROM term").fetchone()[0]

    # Count all edges
    result["edges"] = conn.execute("SELECT COUNT(*) FROM edge").fetchone()[0]

    return result
