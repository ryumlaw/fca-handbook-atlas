"""End-to-end load/fetch tests on small synthetic files (never the real data)."""
import json
from pathlib import Path

import pytest

from fca import fetch, load
from fca.config import Paths, Settings
from fca.db import connect


def node(entity, kind, name, contains, parts=(), modified="2026-01-01", deleted=None):
    return {"id": 1, "name": name, "type": kind, "contains": contains, "lastmodifieddate": modified,
            "entityId": entity, "parentEntityId": None, "isDeleted": deleted, "parts": list(parts)}


def make_tree(prin2_modified="2026-01-01", with_prin3=True):
    chapters = [
        # like the real tree: a section's `contains` is its own id, the citation starts its name
        node("prin1", "chapter", "PRIN 1 Introduction", "PRIN 1",
             [node("prin1s1", "section", "PRIN 1.1 Application and purpose", "prin1s1")]),
        node("prin2", "chapter", "PRIN 2 The Principles", "PRIN 2",
             [node("prin2s1", "section", "PRIN 2.1 The Principles", "PRIN 2.1")], modified=prin2_modified),
        node("prinsch1", "chapter", "PRIN Sch 1", "PRIN Sch 1"),
        node("gone", "chapter", "Deleted", "X", deleted=True),
    ]
    if with_prin3:
        chapters.append(node("prin3", "chapter", "PRIN 3", "PRIN 3"))
    return {"generated_at": "2026-12-14", "tree": [
        node("hls", "blocks", "High Level Standards", "HLS", [
            node("prin", "sourcebook", "PRIN Principles for Businesses", "PRIN", chapters)])]}


GLOSSARY = {"glossary": [
    {"Id": 1, "TermId": "G910", "Term": "Principle",
     "GlossaryHtml": '<p>see <a href="/glossary/G430">firm</a> and <a href="/handbook/prin2">PRIN 2</a></p>',
     "MetaData": [{"Tag": "Legal Instruments", "link": "api/files/instrument/2010/2010_11.pdf", "name": "FSA 2010/11"},
                  {"Tag": "Legal Instruments", "link": "api/files/instrument/2010/2010_11.pdf", "name": "dup"}]},
    {"Id": 2, "TermId": "G430", "Term": "firm", "GlossaryHtml": "<p>a firm</p>", "MetaData": []},
]}

PRIN1 = {"provision": [
    {"Id": 10, "ProvisionName": "PRIN 1.1.1", "ProvisionType": "Guidance", "ProvisionId": "p1",
     "Content": '<p>The <a href="/glossary/G910">Principles</a> (see <a href="/handbook/prin2">PRIN 2</a>), '
                '<a href="/handbook/prin3/prin3s1#p5">PRIN 3.1.5</a> <a href="/glossary/G999">nope</a></p>',
     "ProvisionDate": "2026-01-01", "SubSectionName": "Application", "SectionName": "Application",
     "TimeLine": None,
     "metaData": [{"Tag": "Glossary", "link": "ui/glossary/G910", "name": "Principles →²"},
                  {"Tag": "Related Taxonomy", "link": "ui/handbook/prin2/prin2s1#p16", "name": "PRIN 2.1.1"},
                  {"Tag": "Related Taxonomy", "link": "handbook/PRIN/weird/link/x", "name": "?"}]},
    {"Id": 11, "ProvisionName": "PRIN 1.1.2", "ProvisionType": "Rules", "ProvisionId": "p2",
     "Content": "<p>Rule text</p>", "metaData": []},
]}
PRIN2 = {"provision": [
    {"Id": 20, "ProvisionName": "PRIN 2.1.1", "ProvisionType": "Rules", "ProvisionId": "p16",
     "Content": "<p>Integrity</p>", "metaData": []}]}
PRINSCH1 = {"provision": [
    {"Id": 30, "ProvisionName": "PRIN Sch 1", "ProvisionType": "Guidance", "ProvisionId": "p3",
     "Content": "<p>Schedule</p>", "metaData": []}]}


def write(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\xef\xbb\xbf" + json.dumps(data, ensure_ascii=False).encode("utf-8"))  # BOM like the PS files


@pytest.fixture
def env(tmp_path):
    paths = Paths(tmp_path)
    write(paths.tree_file, make_tree())
    write(paths.glossary_file, GLOSSARY)
    write(paths.chapter_file("prin", "prin1"), PRIN1)
    write(paths.chapter_file("prin", "prinsch1"), PRINSCH1)
    conn = connect(paths.db_file)
    yield paths, conn
    conn.close()


def scalar(conn, sql, *args):
    return conn.execute(sql, args).fetchone()[0]


def test_first_load(env):
    paths, conn = env
    rep = load.run_load(conn, paths)
    assert not rep.failed
    assert [u for u, _ in rep.loaded] == ["tree", "glossary", "chapter:prin1", "chapter:prinsch1"]
    assert scalar(conn, "SELECT COUNT(*) FROM handbook_node WHERE kind='chapter'") == 4  # deleted one skipped
    assert scalar(conn, "SELECT COUNT(*) FROM term") == 2
    assert scalar(conn, "SELECT section_id FROM provision WHERE node_id='prin1/prin1s1#p1'") == "prin1s1"
    assert scalar(conn, "SELECT COUNT(*) FROM provision WHERE node_id='prinsch1#p3' AND section_id IS NULL") == 1
    assert scalar(conn, "SELECT body FROM text_fts WHERE kind='provision' AND node_id="
                        "(SELECT node_id FROM provision WHERE provision_id='p2')") == "Rule text"
    # metaData + href to the same term collapse into one edge
    assert scalar(conn, "SELECT COUNT(*) FROM edge WHERE src_id='prin1/prin1s1#p1' AND dst_id='G910'") == 1
    assert scalar(conn, "SELECT COUNT(*) FROM document") == 1
    assert scalar(conn, "SELECT COUNT(*) FROM text_fts WHERE text_fts MATCH 'integrity'") == 0
    assert scalar(conn, "SELECT COUNT(*) FROM text_fts WHERE text_fts MATCH 'schedule'") == 1

    reasons = dict(conn.execute("SELECT dst_id, reason FROM broken_links").fetchall())
    assert reasons == {
        "prin2/prin2s1#p16": "not fetched yet",
        "prin3/prin3s1#p5": "not fetched yet",
        "G999": "broken",
        "unknown:handbook/PRIN/weird/link/x": "not understood",
    }
    units = dict(conn.execute("SELECT unit_id, status FROM source_unit").fetchall())
    assert units["chapter:prin2"] == "pending" and units["chapter:prin1"] == "loaded"


def test_reload_is_incremental(env):
    paths, conn = env
    load.run_load(conn, paths)
    rep = load.run_load(conn, paths)
    assert rep.loaded == [] and rep.skipped == 4

    write(paths.chapter_file("prin", "prin2"), PRIN2)
    rep = load.run_load(conn, paths)
    assert [u for u, _ in rep.loaded] == ["chapter:prin2"]
    assert scalar(conn, "SELECT COUNT(*) FROM broken_links WHERE dst_id='prin2/prin2s1#p16'") == 0


def test_bad_unit_rolls_back_only_itself(env):
    paths, conn = env
    load.run_load(conn, paths)
    before = scalar(conn, "SELECT COUNT(*) FROM provision WHERE chapter_id='prin1'")
    paths.chapter_file("prin", "prin1").write_text('{"oops": 1}', encoding="utf-8")
    rep = load.run_load(conn, paths)
    assert [u for u, _ in rep.failed] == ["chapter:prin1"]
    assert scalar(conn, "SELECT COUNT(*) FROM provision WHERE chapter_id='prin1'") == before
    assert scalar(conn, "SELECT status FROM source_unit WHERE unit_id='chapter:prin1'") == "load_error"


def test_chapter_removed_from_tree(env):
    paths, conn = env
    load.run_load(conn, paths)
    write(paths.tree_file, make_tree(with_prin3=False))
    load.run_load(conn, paths)
    assert scalar(conn, "SELECT status FROM source_unit WHERE unit_id='chapter:prin3'") == "removed"


class FakeClient:
    def __init__(self, fail=()):
        self.calls, self.fail = [], set(fail)

    def post(self, endpoint, body, params=None):
        self.calls.append((endpoint, params))
        if params and params["chapter"] in self.fail:
            raise fetch.ApiError("HTTP 500: boom", 500)
        data = PRIN2 if params and params["chapter"] == "prin2" else {"provision": []}
        raw = json.dumps(data).encode()
        return raw, data


SETTINGS = Settings("http://x", "t", "2026-12-14", 0, 1, 1)


def test_fetch_selection_and_wave(env):
    paths, conn = env
    load.run_load(conn, paths)
    jobs = fetch.select_chapters(conn, paths)
    assert [(j.chapter_id, j.reason, j.sourcebook_code) for j in jobs] == [
        ("prin2", "missing", "PRIN"), ("prin3", "missing", "PRIN")]
    assert [j.chapter_id for j in fetch.select_chapters(conn, paths, limit=1)] == ["prin2"]

    client = FakeClient(fail={"prin3"})
    rep = fetch.fetch_chapters(client, SETTINGS, paths, conn, jobs, delay=0)
    assert rep.ok == ["prin2"] and [c for c, _ in rep.failed] == ["prin3"]
    assert client.calls[0] == ("get_latest_handbook_provisions", {"sourcebook": "PRIN", "chapter": "prin2"})
    assert paths.chapter_file("prin", "prin2").exists()
    assert not paths.chapter_file("prin", "prin3").exists()
    # the failed one is retried next time, the fetched one is not
    assert [(j.chapter_id, j.reason) for j in fetch.select_chapters(conn, paths)] == [("prin3", "missing")]

    load.run_load(conn, paths)
    assert scalar(conn, "SELECT status FROM source_unit WHERE unit_id='chapter:prin2'") == "loaded"


def test_stale_detection(env):
    paths, conn = env
    load.run_load(conn, paths)
    write(paths.tree_file, make_tree(prin2_modified="2999-01-01"))
    write(paths.chapter_file("prin", "prin2"), PRIN2)
    load.run_load(conn, paths)
    assert fetch.select_chapters(conn, paths, chapters=None, stale=False)[0].chapter_id == "prin3"
    stale = [(j.chapter_id, j.reason) for j in fetch.select_chapters(conn, paths, stale=True)]
    assert ("prin2", "stale") in stale
