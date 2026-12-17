"""HTML -> plain text, and extraction of <a href> links (stdlib only)."""
from __future__ import annotations

import re
from html.parser import HTMLParser

_BLOCK = {
    "p", "div", "li", "ol", "ul", "br", "tr", "table", "section", "dl", "dt", "dd",
    "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "pre",
}
_CELL = {"td", "th"}
_SKIP = {"script", "style"}
_SPACES = re.compile(r"[ \t\r\f\v ]+")


class _Parser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.hrefs: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP:
            self._skip += 1
        elif tag in _BLOCK:
            self.parts.append("\n")
        elif tag in _CELL:
            self.parts.append(" ")
        if tag == "a":
            href = dict(attrs).get("href")
            if href:
                self.hrefs.append(href)

    def handle_endtag(self, tag):
        if tag in _SKIP:
            self._skip = max(0, self._skip - 1)
        elif tag in _BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def parse_html(html: str | None) -> tuple[str, list[str]]:
    """Return (plain text, hrefs in document order)."""
    if not html:
        return "", []
    p = _Parser()
    p.feed(html)
    p.close()
    lines = (_SPACES.sub(" ", line).strip() for line in "".join(p.parts).split("\n"))
    return "\n".join(line for line in lines if line), p.hrefs
