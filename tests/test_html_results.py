from __future__ import annotations

import pytest

from backend.database import Database
from backend.evolution import ProposalStore
from backend.html_results import parse_search_results, read_bounded_text
from backend.memory import MemoryStore
from backend.tools import ToolContext, ToolRegistry


SAMPLE = """
<html><body>
<div class="result results_links">
  <h2 class="result__title"><a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fone">First &amp; best</a></h2>
  <a class="result__snippet">A useful <b>snippet</b><br>on another line.</a>
</div>
<div class="result results_links">
  <a class="result__a" href="https://example.com/two">Second</a>
  <a class="result__snippet">More text</a>
</div>
<div class="result"><p>No link here</p></div>
</body></html>
"""


def test_search_parser_extracts_only_result_fields() -> None:
    assert parse_search_results(SAMPLE) == [
        {
            "title": "First & best",
            "url": "//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fone",
            "snippet": "A useful snippet on another line.",
        },
        {"title": "Second", "url": "https://example.com/two", "snippet": "More text"},
    ]


def test_search_parser_ignores_scripts_and_non_result_markup() -> None:
    html = "<script>alert('x')</script><div><a class='result__a' href='https://example.com'>Outside</a></div>" + SAMPLE
    results = parse_search_results(html)
    assert len(results) == 2
    assert all("alert" not in result["title"] for result in results)


def test_search_parser_rejects_excessive_size_and_nesting() -> None:
    with pytest.raises(ValueError, match="2 MB"):
        parse_search_results("x" * 2_000_001)
    with pytest.raises(ValueError, match="nesting depth"):
        parse_search_results("<div>" * 161 + "x" + "</div>" * 161)


def test_search_parser_is_bounded_by_result_count() -> None:
    html = "".join(
        f"<div class='result'><a class='result__a' href='https://example.com/{index}'>Result {index}</a></div>"
        for index in range(110)
    )
    assert len(parse_search_results(html)) == 100


class _StreamedResponse:
    def __init__(self, chunks: list[bytes], content_length: str = "") -> None:
        self.chunks = chunks
        self.headers = {"content-length": content_length} if content_length else {}
        self.encoding = "utf-8"

    async def aiter_bytes(self):
        for chunk in self.chunks:
            yield chunk


@pytest.mark.asyncio
async def test_streamed_search_download_is_bounded() -> None:
    response = _StreamedResponse([b"abc", b"def"], "6")
    assert await read_bounded_text(response, maximum_bytes=6) == "abcdef"
    with pytest.raises(ValueError, match="download limit"):
        await read_bounded_text(_StreamedResponse([b"abc"], "7"), maximum_bytes=6)
    with pytest.raises(ValueError, match="download limit"):
        await read_bounded_text(_StreamedResponse([b"abc", b"def"]), maximum_bytes=5)
    assert await read_bounded_text(_StreamedResponse([b"abc"], "invalid"), maximum_bytes=6) == "abc"


@pytest.mark.asyncio
async def test_web_search_uses_bounded_stream_and_decodes_redirects(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    import backend.tools as tools_module
    from backend.network import OutboundTarget

    target = OutboundTarget("html.duckduckgo.com", 443, ("93.184.216.34",))

    async def validate(url: str):
        assert url == "https://html.duckduckgo.com/html/"
        return target

    class Response(_StreamedResponse):
        def raise_for_status(self) -> None:
            return None

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args) -> None:
            return None

    class Client:
        def __init__(self, **kwargs) -> None:
            assert kwargs["trust_env"] is False
            assert kwargs["follow_redirects"] is False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args) -> None:
            return None

        def stream(self, method: str, url: str, params: dict[str, str]) -> Response:
            assert method == "GET"
            assert params == {"q": "comet"}
            return Response([SAMPLE.encode()], str(len(SAMPLE.encode())))

    monkeypatch.setattr(tools_module, "validate_outbound_url", validate)
    monkeypatch.setattr(tools_module, "PinnedHTTPTransport", lambda value: object())
    monkeypatch.setattr(tools_module.httpx, "AsyncClient", Client)
    db = Database(tmp_path / "search.db")
    registry = ToolRegistry(db, MemoryStore(db), ProposalStore(db), tmp_path / "workspace")
    result = await registry._web_search(
        {"query": "comet", "max_results": 2},
        ToolContext(run_id="run", session_id="session"),
    )
    assert [item["title"] for item in result["results"]] == ["First & best", "Second"]
    assert result["results"][0]["url"] == "https://example.com/one"
