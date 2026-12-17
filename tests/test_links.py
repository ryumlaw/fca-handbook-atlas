from fca.htmltext import parse_html
from fca.links import Target, classify, normalise, rel_for_href, rel_for_meta


def test_normalise_prefixes():
    assert normalise("ui/glossary/G4654s") == "glossary/G4654s"
    assert normalise("/glossary/G4657s") == "glossary/G4657s"
    assert normalise("/ui/handbook/prin2") == "handbook/prin2"
    assert normalise("https://www.handbook.fca.org.uk/handbook/PRIN/2/1.html#x") == "handbook/PRIN/2/1.html#x"
    assert normalise("https://example.com/a.pdf") == "https://example.com/a.pdf"


def test_classify_handbook_examples():
    assert classify("ui/glossary/G4654s") == Target("term", "G4654s", None)
    assert classify("/glossary/G4657s") == Target("term", "G4657s", None)
    assert classify("/handbook/prin2") == Target("chapter", "prin2", "prin2")
    assert classify("handbook/prin2/prin2s1") == Target("section", "prin2s1", "prin2")
    assert classify("handbook/prin2/prin2s1#p16") == Target("provision", "prin2/prin2s1#p16", "prin2")
    assert classify("ui/handbook/secn5/secn5s8#p44838") == Target("provision", "secn5/secn5s8#p44838", "secn5")
    assert classify("handbook/prinsch1#p3") == Target("provision", "prinsch1#p3", "prinsch1")


def test_classify_documents_and_noise():
    assert classify("api/files/instrument/2010/2010_11.pdf") == Target(
        "document", "doc:api/files/instrument/2010/2010_11.pdf", None)
    assert classify("https://example.com/x").kind == "document"
    assert classify("handbook/PRIN/2/1.html").kind == "unknown"
    assert classify("glossary/") .kind == "unknown"
    for noise in (None, "", "#top", "mailto:a@b.c"):
        assert classify(noise) is None


def test_relations():
    term = Target("term", "G1", None)
    prov = Target("provision", "a#p1", "a")
    doc = Target("document", "doc:x", None)
    assert rel_for_meta("Glossary", "provision", term) == "USES_TERM"
    assert rel_for_meta("Glossary", "term", term) == "DEFINED_USING"
    assert rel_for_meta("Related Taxonomy", "provision", prov) == "RELATED_TO"
    assert rel_for_meta("Related Taxonomy", "term", prov) == "USED_IN"
    assert rel_for_meta("Legal Instruments", "term", doc) == "MADE_BY"
    assert rel_for_meta("Something new", "term", doc) == "OTHER"
    assert rel_for_href("provision", prov) == "CROSS_REFS"
    assert rel_for_href("provision", doc) == "EXTERNAL"


def test_parse_html():
    text, hrefs = parse_html('<div><p>The <a href="/glossary/G910">Principles</a>&nbsp;apply.</p>'
                             '<p>See <a href="/handbook/prin2">PRIN 2</a></p></div>')
    assert text == "The Principles apply.\nSee PRIN 2"
    assert hrefs == ["/glossary/G910", "/handbook/prin2"]
