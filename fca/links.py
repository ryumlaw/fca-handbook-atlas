"""Normalise and classify links found in metaData entries and in HTML hrefs.

Rules (after stripping a leading '/', 'ui/' and a handbook.fca.org.uk host):
    glossary/{TermId}                   -> term
    handbook/{chapter}                  -> chapter
    handbook/{chapter}/{section}        -> section
    handbook/{chapter}/{section}#{pid}  -> provision '{chapter}/{section}#{pid}'
    handbook/{chapter}#{pid}            -> provision '{chapter}#{pid}'
    glossary/... or handbook/... that does not fit -> unknown
    anything else                       -> document 'doc:{normalised link}'
"""
from __future__ import annotations

import re
from typing import NamedTuple
from urllib.parse import urlsplit

HANDBOOK_HOSTS = {"www.handbook.fca.org.uk", "handbook.fca.org.uk"}
HANDBOOK_KINDS = {"chapter", "section", "provision"}

_ID = re.compile(r"[a-z0-9]+", re.I)

TAG_REL = {
    "glossary": "USES_TERM",
    "related taxonomy": "RELATED_TO",
    "legal instruments": "MADE_BY",
    "consultation papers": "CONSULTED_IN",
    "policy statements": "POLICY",
    "external links": "EXTERNAL",
    "feedback on this rule": "FEEDBACK",
}


class Target(NamedTuple):
    kind: str            # term | chapter | section | provision | document | unknown
    node_id: str
    chapter: str | None  # chapter that must be loaded for the target to exist


def provision_key(chapter: str, section: str | None, pid: str) -> str:
    return f"{chapter}/{section}#{pid}" if section else f"{chapter}#{pid}"


def normalise(link: str | None) -> str:
    s = (link or "").strip()
    if s.lower().startswith(("http://", "https://")):
        u = urlsplit(s)
        if u.netloc.lower() not in HANDBOOK_HOSTS:
            return s
        s = u.path + (f"#{u.fragment}" if u.fragment else "")
    s = s.lstrip("/")
    if s.lower().startswith("ui/"):
        s = s[3:].lstrip("/")
    return s


def classify(link: str | None) -> Target | None:
    """Return the link's target, or None for links that point nowhere (empty, '#x', mailto:)."""
    n = normalise(link)
    if not n or n.startswith("#") or n.lower().startswith(("mailto:", "javascript:", "tel:")):
        return None
    path, _, frag = n.partition("#")
    path = path.split("?", 1)[0].rstrip("/")
    frag = frag.strip()
    parts = path.split("/")
    head = parts[0].lower()

    if head == "glossary":
        if len(parts) == 2 and _ID.fullmatch(parts[1]):
            return Target("term", parts[1], None)
        return Target("unknown", f"unknown:{n}", None)

    if head == "handbook":
        ids = [p.lower() for p in parts[1:]]
        if len(ids) in (1, 2) and all(_ID.fullmatch(p) for p in ids):
            chapter = ids[0]
            section = ids[1] if len(ids) == 2 else None
            if frag:
                return Target("provision", provision_key(chapter, section, frag), chapter)
            if section:
                return Target("section", section, chapter)
            return Target("chapter", chapter, chapter)
        return Target("unknown", f"unknown:{n}", None)

    return Target("document", f"doc:{n}", None)


def rel_for_meta(tag: str | None, src_kind: str, target: Target) -> str:
    if target.kind == "term":
        return "DEFINED_USING" if src_kind == "term" else "USES_TERM"
    rel = TAG_REL.get((tag or "").strip().lower())
    if rel == "RELATED_TO" and src_kind == "term" and target.kind in HANDBOOK_KINDS:
        return "USED_IN"  # a glossary term's "Related Taxonomy" lists where the term is used
    if rel and rel != "USES_TERM":
        return rel
    return "RELATED_TO" if target.kind in HANDBOOK_KINDS else "OTHER"


def rel_for_href(src_kind: str, target: Target) -> str:
    if target.kind == "term":
        return "DEFINED_USING" if src_kind == "term" else "USES_TERM"
    if target.kind == "document":
        return "EXTERNAL"
    return "CROSS_REFS"
