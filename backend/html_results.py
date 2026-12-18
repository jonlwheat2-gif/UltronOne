"""Bounded, dependency-free parser for DuckDuckGo's basic HTML results."""
from __future__ import annotations

from html.parser import HTMLParser
from typing import Any

MAX_SEARCH_RESPONSE_BYTES = 2_000_000
_VOID_ELEMENTS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}


def _classes(attributes: list[tuple[str, str | None]]) -> set[str]:
    return {part for key, value in attributes if key.lower() == "class" for part in (value or "").split()}


def _attribute(attributes: list[tuple[str, str | None]], name: str) -> str:
    return next((value or "" for key, value in attributes if key.lower() == name), "")


def _text(parts: list[str]) -> str:
    return " ".join("".join(parts).split())


class _ResultParser(HTMLParser):
    def __init__(self, maximum_depth: int = 160) -> None:
        super().__init__(convert_charrefs=True)
        self.maximum_depth = maximum_depth
        self.depth = 0
        self.result_depth = 0
        self.field_depth = 0
        self.field = ""
        self.current: dict[str, Any] | None = None
        self.results: list[dict[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in _VOID_ELEMENTS:
            if tag == "br" and self.current is not None and self.field:
                self.current[self.field].append(" ")
            return
        self.depth += 1
        if self.depth > self.maximum_depth:
            raise ValueError("Search response exceeds the maximum HTML nesting depth.")
        classes = _classes(attrs)
        if self.current is None and "result" in classes:
            self.current = {"title": [], "snippet": [], "href": ""}
            self.result_depth = self.depth
        if self.current is None:
            return
        if "result__a" in classes:
            self.field = "title"
            self.field_depth = self.depth
            self.current["href"] = _attribute(attrs, "href")
        elif "result__snippet" in classes:
            self.field = "snippet"
            self.field_depth = self.depth

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in _VOID_ELEMENTS or self.depth == 0:
            return
        if self.current is not None and self.field and self.depth == self.field_depth:
            self.field = ""
        if self.current is not None and self.depth == self.result_depth:
            title = _text(self.current["title"])
            href = str(self.current["href"] or "").strip()
            if title and href and len(self.results) < 100:
                self.results.append({
                    "title": title[:500],
                    "url": href,
                    "snippet": _text(self.current["snippet"])[:1200],
                })
            self.current = None
            self.field = ""
        self.depth -= 1

    def handle_data(self, data: str) -> None:
        if self.current is not None and self.field:
            self.current[self.field].append(data)


async def read_bounded_text(response: Any, *, maximum_bytes: int = MAX_SEARCH_RESPONSE_BYTES) -> str:
    """Read an HTTPX-style streamed response without unbounded buffering."""
    content_length = response.headers.get("content-length", "")
    try:
        declared_size = int(content_length)
    except (TypeError, ValueError):
        declared_size = 0  # Actual streamed bytes are still counted below.
    if declared_size > maximum_bytes:
        raise ValueError("Search response exceeds the 2 MB download limit.")
    chunks: list[bytes] = []
    size = 0
    async for chunk in response.aiter_bytes():
        size += len(chunk)
        if size > maximum_bytes:
            raise ValueError("Search response exceeds the 2 MB download limit.")
        chunks.append(chunk)
    encoding = response.encoding or "utf-8"
    try:
        return b"".join(chunks).decode(encoding, errors="replace")
    except LookupError:
        return b"".join(chunks).decode("utf-8", errors="replace")


def parse_search_results(html: str, *, maximum_characters: int = MAX_SEARCH_RESPONSE_BYTES) -> list[dict[str, str]]:
    if len(html) > maximum_characters:
        raise ValueError("Search response exceeds the 2 MB parsing limit.")
    parser = _ResultParser()
    parser.feed(html)
    parser.close()
    return parser.results
