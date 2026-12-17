from fca import browse, load
from tests.test_pipeline import PRIN2, env, write  # noqa: F401 (fixture)


def test_navigation_detail_and_search(env):
    paths, conn = env
    write(paths.chapter_file("prin", "prin2"), PRIN2)
    load.run_load(conn, paths)

    root = browse.node_detail(conn, "")
    assert [c["id"] for c in root["children"]] == ["hls"]

    ch = browse.node_detail(conn, "prin1")
    assert [c["id"] for c in ch["children"]] == ["prin1s1"]
    assert [(g["id"], [p["id"] for p in g["provisions"]]) for g in ch["outline"]] == [
        ("prin1s1", ["prin1/prin1s1#p1", "prin1/prin1s1#p2"])]
    assert browse.node_detail(conn, "prinsch1")["outline"][0]["label"] == "Other provisions"
    assert [g["id"] for g in browse.node_detail(conn, "prin1s1")["outline"]] == ["prin1s1"]
    book = browse.node_detail(conn, "prin")
    assert {c["id"]: c["provisions"] for c in book["children"]}["prin3"] == 0
    assert browse.node_detail(conn, "prin3")["outline"] == []
    assert [c["id"] for c in browse.node_detail(conn, "prin1s1")["children"]] == ["prin1/prin1s1#p1", "prin1/prin1s1#p2"]
    assert [c["id"] for c in browse.node_detail(conn, "prinsch1")["children"]] == ["prinsch1#p3"]

    p = browse.node_detail(conn, "prin1/prin1s1#p1")
    assert p["title"] == "PRIN 1.1.1" and "Principles" in p["html"]
    assert [c["id"] for c in p["breadcrumbs"]] == ["hls", "prin", "prin1", "prin1s1"]
    assert p["breadcrumbs"][-1]["label"] == "PRIN 1.1 Application and purpose"
    out = {(e["rel"], e["id"]): e["exists"] for e in p["out"]}
    assert out[("USES_TERM", "G910")] is True
    assert out[("USES_TERM", "G999")] is False
    assert out[("RELATED_TO", "prin2/prin2s1#p16")] is True

    # incoming link resolves on the target provision
    assert [e["id"] for e in browse.node_detail(conn, "prin2/prin2s1#p16")["in"]] == ["prin1/prin1s1#p1"]
    # a term shows who uses it
    assert "prin1/prin1s1#p1" in [e["id"] for e in browse.node_detail(conn, "G910")["in"]]

    # links clicked inside HTML resolve, including a different section part
    assert browse.resolve(conn, link="/glossary/G910") == "G910"
    assert browse.resolve(conn, link="/handbook/prin2#p16") == "prin2/prin2s1#p16"
    assert browse.node_detail(conn, "nope") is None

    hits = browse.search(conn, "integ")
    assert [h["id"] for h in hits] == ["prin2/prin2s1#p16"]
    assert browse.search(conn, 'weird "quotes" (and) * stuff') == []
    assert browse.search(conn, "") == []
