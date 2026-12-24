"""Read public web text and search results for a chat tool."""
import asyncio
import ipaddress
import re
import socket
from html.parser import HTMLParser
from urllib.parse import parse_qs, unquote, urlsplit

import httpx

from app.storage.call_log import sanitized
from app.core.security import SecurityError, normalized, safe_output


SEARCH_URL = "https://html.duckduckgo.com/html/"
FAKE_IP_RANGE = ipaddress.IPv4Network("198.18.0.0/15")
MAX_QUERY_LENGTH = 250
MAX_URL_LENGTH = 2048
MAX_BODY_BYTES = 768 * 1024
MAX_PAGE_TEXT = 6000
MAX_REDIRECTS = 4
TEXT_TYPES = {"text/html", "application/xhtml+xml", "text/plain"}
REQUEST_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9",
    "Accept-Encoding": "identity",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Connection": "close",
}
PRIVATE_PARAMETERS = {"api_key", "apikey", "access_token", "refresh_token", "token", "password",
                      "authorization", "app_secret", "client_secret", "signature", "x-amz-signature"}


def validate_url(value: str) -> httpx.URL:
    if len(value) > MAX_URL_LENGTH or re.search(r"[\s\x00-\x1f\x7f\\]", value):
        raise SecurityError("网址格式无效")
    try:
        url = httpx.URL(value)
    except httpx.InvalidURL as exc:
        raise SecurityError("网址格式无效") from exc
    default_ports = {"https": 443, "http": 80}
    if (url.scheme not in default_ports or url.port not in {None, default_ports[url.scheme]}
            or url.userinfo or "@" in urlsplit(value).netloc or not url.host):
        raise SecurityError("只支持公开的 HTTP/HTTPS 网址")
    host = url.raw_host.decode("ascii")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        if (not re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z0-9-]+", host, flags=re.I)
                or host.endswith((".localhost", ".local", ".internal", ".home.arpa"))):
            raise SecurityError("只支持公开域名或公网地址")
    else:
        if not public_address(address):
            raise SecurityError("不能访问本机或内网地址")
    decoded = unquote(value)
    if PRIVATE_PARAMETERS.intersection(key.casefold() for key in url.params) or sanitized(decoded) != decoded:
        raise SecurityError("网址包含访问凭据")
    return url.copy_with(fragment=None)


def parse_request(args: dict) -> tuple[str, str]:
    if not isinstance(args, dict) or len(args) != 1:
        raise SecurityError("请只提供 query 或 url 其中一项")
    mode, value = next(iter(args.items()))
    if mode not in {"query", "url"} or not isinstance(value, str) or not value.strip():
        raise SecurityError("请提供搜索词或公开网址")
    value = value.strip()
    if mode == "url":
        return mode, str(validate_url(value))
    if len(value) > MAX_QUERY_LENGTH or value.startswith("!") or re.search(r"[\x00-\x1f\x7f]", value):
        raise SecurityError("请使用不超过 250 字的公开搜索词")
    return mode, value


def check_outbound(value, identifiers, redact_groups):
    text = normalized(unquote(value))
    if (sanitized(text) != text or safe_output(text, identifiers, limit=None) != text.strip()
            or redact_groups(text) != text or re.search(r"flag\{[^}]*\}", text, re.I)):
        raise SecurityError("联网请求不能包含私人标识、内部资料或凭据")


def public_address(address):
    if not address.is_global or address.is_multicast or address.is_reserved:
        return False
    if isinstance(address, ipaddress.IPv6Address):
        return (address in ipaddress.IPv6Network("2000::/3") and address.sixtofour is None
                and address.teredo is None and address.scope_id is None)
    return True


async def public_dns(client, hostname):
    for record_type in (1, 28):
        response = await client.get("https://1.1.1.1/dns-query",
            params={"name": hostname, "type": record_type},
            headers={"Host": "cloudflare-dns.com", "Accept": "application/dns-json", "Connection": "close"},
            extensions={"sni_hostname": "cloudflare-dns.com"})
        response.raise_for_status()
        answer = response.json()
        if answer.get("Status") != 0:
            break
        addresses = [ipaddress.ip_address(record["data"]) for record in answer.get("Answer", [])
                     if record["type"] == record_type]
        if addresses:
            return addresses
    return []


async def resolve_public(client, url: httpx.URL) -> str:
    port = url.port or (443 if url.scheme == "https" else 80)
    hostname = url.raw_host.decode("ascii")
    endpoints = await asyncio.get_running_loop().getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    addresses = [ipaddress.ip_address(endpoint[4][0]) for endpoint in endpoints]
    if addresses and all(address in FAKE_IP_RANGE for address in addresses):
        addresses = await public_dns(client, hostname)
    if not addresses or any(not public_address(address) for address in addresses):
        raise SecurityError("网址解析到本机或内网地址")
    return str(min(addresses, key=lambda address: address.version))


async def fetch_text(value: str) -> tuple[str, str, str, bool]:
    url = validate_url(value)
    async with httpx.AsyncClient(timeout=5, trust_env=False) as client:
        for _ in range(MAX_REDIRECTS + 1):
            client.cookies.clear()
            address = await resolve_public(client, url)
            # Connect to the checked IP, with the original domain for HTTP and TLS.
            headers = {**REQUEST_HEADERS, "Host": url.netloc.decode("ascii")}
            client.cookies.clear()
            async with client.stream("GET", url.copy_with(host=address), headers=headers,
                                     extensions={"sni_hostname": url.raw_host.decode("ascii")}) as response:
                if response.has_redirect_location:
                    location = response.headers["location"]
                    if re.search(r"[\s\x00-\x1f\x7f\\]", location):
                        raise SecurityError("重定向网址格式无效")
                    url = validate_url(str(url.join(location)))
                    continue
                response.raise_for_status()
                content_type = response.headers.get("content-type", "").partition(";")[0].strip().lower()
                if content_type not in TEXT_TYPES or response.headers.get("content-encoding", "identity") != "identity":
                    raise ValueError("该网页没有可读取的文本格式")
                body = bytearray()
                truncated = False
                async for chunk in response.aiter_raw(chunk_size=16384):
                    remaining = MAX_BODY_BYTES - len(body)
                    body.extend(chunk[:remaining])
                    if len(chunk) > remaining:
                        truncated = True
                        break
                charset = response.charset_encoding
                if not charset:
                    match = re.search(rb'charset\s*=\s*["\x27]?([a-z0-9_.-]+)', body[:8192], re.I)
                    charset = match[1].decode() if match else "utf-8-sig"
                try:
                    text = body.decode(charset, errors="replace")
                except (LookupError, ValueError):
                    text = body.decode("utf-8-sig", errors="replace")
                return str(url), content_type, text, truncated
    raise ValueError("网页重定向次数过多")


def clean(text: str) -> str:
    return " ".join(text.split())


class SearchResults(HTMLParser):
    def __init__(self):
        super().__init__()
        self.results = []
        self.current = None
        self.field = None
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        attrs = dict(attrs)
        classes = (attrs.get("class") or "").split()
        self.field = None
        if "result__a" in classes:
            self.current = None
            href = attrs.get("href") or ""
            try:
                parts = urlsplit(href)
                if parts.netloc in {"duckduckgo.com", "html.duckduckgo.com"} and parts.path == "/l/":
                    href = parse_qs(parts.query).get("uddg", [""])[0]
                url = str(validate_url(href))
            except ValueError:
                return
            self.current = {"title": "", "url": url, "snippet": ""}
            self.results.append(self.current)
            self.field = "title"
        elif self.current is not None and "result__snippet" in classes:
            self.field = "snippet"
        self.parts.clear()

    def handle_data(self, data):
        if self.field:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.field:
            self.current[self.field] = clean("".join(self.parts))[:400]
            self.field = None


class PageText(HTMLParser):
    hidden_tags = {"script", "style", "noscript", "svg", "template", "nav", "footer"}
    break_tags = {"p", "div", "br", "li", "tr", "article", "section", "main", "h1", "h2", "h3", "h4", "h5", "h6"}

    def __init__(self):
        super().__init__()
        self.hidden = []
        self.in_head = False
        self.in_title = False
        self.title = []
        self.meta = {}
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in self.hidden_tags:
            self.hidden.append(tag)
        if self.hidden:
            return
        if tag == "head":
            self.in_head = True
        elif tag == "title":
            self.in_title = True
        elif tag == "meta":
            attrs = dict(attrs)
            key = (attrs.get("property") or attrs.get("name") or "").lower()
            if key in {"og:title", "og:description", "description"} and attrs.get("content"):
                self.meta.setdefault(key, clean(attrs["content"])[:500])
        elif tag in self.break_tags:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if self.hidden:
            if self.hidden[-1] == tag:
                self.hidden.pop()
        elif tag == "head":
            self.in_head = False
        elif tag == "title":
            self.in_title = False
        elif tag in self.break_tags:
            self.parts.append("\n")

    def handle_data(self, data):
        if self.hidden:
            return
        if self.in_title:
            self.title.append(data)
        elif not self.in_head:
            self.parts.append(data)


async def lookup(mode: str, value: str) -> dict:
    try:
        async with asyncio.timeout(10):
            if mode == "query":
                search_url = str(httpx.URL(SEARCH_URL, params={"q": value, "kl": "cn-zh"}))
                _, _, source, _ = await fetch_text(search_url)
                parser = SearchResults()
                parser.feed(source)
                results = [result for result in parser.results if result["title"]][:5]
                if not results and "no-results" not in source:
                    return {"error": "搜索服务暂未返回可读取的结果"}
                return {"query": value, "provider": "DuckDuckGo", "results": results}
            url, content_type, source, truncated = await fetch_text(value)
        title = description = ""
        if content_type == "text/plain":
            text = source.strip()
        else:
            page = PageText()
            page.feed(source)
            title = page.meta.get("og:title") or clean("".join(page.title))[:250]
            description = page.meta.get("og:description") or page.meta.get("description", "")
            text = "\n".join(line for part in "".join(page.parts).splitlines() if (line := clean(part)))
        if not text and not description:
            return {"error": "未取得可读正文"}
        return {"url": url, "title": title, "description": description,
                "text": text[:MAX_PAGE_TEXT], "truncated": truncated or len(text) > MAX_PAGE_TEXT}
    except httpx.HTTPStatusError as exc:
        return {"error": f"访问失败，网站返回 HTTP {exc.response.status_code}"}
    except (httpx.RequestError, TimeoutError, OSError):
        return {"error": "网页或搜索服务暂时无法连接"}
    except httpx.InvalidURL:
        return {"error": "网址格式无效"}
    except AssertionError:
        return {"error": "网页格式无法解析"}
    except ValueError as exc:
        return {"error": str(exc)}
