import asyncio
import json
import socket

import httpx
import pytest

from app.bot import web_lookup
from app.bot.companion import Companion
from app.core.security import SecurityError
from conftest import FakeInference
from sample_data import tool


@pytest.mark.parametrize("url", [
    "file:///etc/passwd", "http://localhost/", "http://127.0.0.1/",
    "http://169.254.169.254/", "http://[::ffff:127.0.0.1]/", "http://198.18.2.5/",
    "https://name:password@example.com/", "https://example.com:9000/", "https://example.com/?access_token=secret",
])
def test_web_tool_rejects_unsafe_urls(url):
    with pytest.raises(SecurityError):
        web_lookup.parse_request({"url": url})


def test_web_lookup_search_results_and_pinned_redirects(monkeypatch):
    requests = []
    original_client = httpx.AsyncClient
    search_page = b"""<a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2F">
        Official <b>example</b></a><a class="result__snippet">Source description</a>"""

    def request(request):
        requests.append(request)
        if request.url.host == "1.1.1.1":
            return httpx.Response(200, json={"Status": 0, "Answer": [{"type": 1, "data": "93.184.215.14"}]})
        assert request.url.host == "93.184.215.14"
        assert request.extensions["sni_hostname"] == request.headers["host"]
        assert "cookie" not in request.headers
        if request.url.path == "/redirect":
            return httpx.Response(302, headers={"location": "http://hidden.example/resource"})
        if request.url.path == "/html/":
            assert request.url.params["q"] == "public keyword"
            body = search_page
        else:
            body = b"<head><title>Example page</title></head><p>Public text</p><script>hidden()</script>"
        return httpx.Response(200, headers={"content-type": "text/html"}, stream=httpx.ByteStream(body))

    monkeypatch.setattr(web_lookup.httpx, "AsyncClient",
                        lambda **kwargs: original_client(transport=httpx.MockTransport(request), **kwargs))

    async def run():
        async def getaddrinfo(host, port, **kwargs):
            address = "127.0.0.1" if host == "hidden.example" else "198.18.2.5"
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]

        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", getaddrinfo)
        search = await web_lookup.lookup("query", "public keyword")
        assert search["results"] == [{"title": "Official example", "url": "https://example.com/",
                                      "snippet": "Source description"}]
        page = await web_lookup.lookup("url", search["results"][0]["url"])
        assert (page["title"], page["text"], page["truncated"]) == ("Example page", "Public text", False)
        rejected = await web_lookup.lookup("url", "https://example.com/redirect")
        assert "内网" in rejected["error"]
        assert all(r.headers["host"] != "hidden.example" for r in requests)

    asyncio.run(run())


def test_chat_can_search_then_read_with_one_shared_budget(repo, now, monkeypatch):
    received = []

    async def lookup(mode, value):
        received.append((mode, value))
        if mode == "query":
            return {"results": [{"url": "https://example.com/"}]}
        return {"text": "网页正文"} if value.endswith("/") else {"error": "网页不可读"}

    monkeypatch.setattr(web_lookup, "lookup", lookup)
    inference = FakeInference([
        {"tool_calls": [
            tool("web_search", {"query": "关键词", "url": "https://example.com/"}, "invalid"),
            tool("web_search", {"query": "公开关键词"}, "search"),
        ]},
        {"tool_calls": [
            tool("web_search", {"url": "https://example.com/"}, "read"),
            tool("web_search", {"url": "https://example.com/blocked"}, "read-2"),
            tool("web_search", {"query": "超出额度"}, "extra"),
        ]},
        {"tool_calls": [tool("reply_message", {"text": "已查到公开资料"})]},
    ])
    result = asyncio.run(Companion(repo, inference, lambda: now).chat(
        repo.user("stranger"), "s", "private", "请搜索并读取网页"))
    assert result["reply"] == "已查到公开资料"
    assert received == [("query", "公开关键词"), ("url", "https://example.com/"),
                        ("url", "https://example.com/blocked")]
    assert all(t["function"]["name"] != "web_search" for t in inference.requests[2]["tools"])
    assert {"untrusted_tool_data": {"text": "网页正文"}} in [
        json.loads(m["content"]) for m in inference.requests[2]["messages"] if m["role"] == "tool"]
