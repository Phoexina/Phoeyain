"""Fetch supported image attachments from authenticated QQ message metadata."""
from __future__ import annotations

import asyncio
import base64
import re
from dataclasses import dataclass, replace
from urllib.parse import urljoin, urlsplit

import httpx


MAX_IMAGE_BYTES = 10_000_000


@dataclass(frozen=True)
class ImageAttachment:
    url: str | None
    file_id: str | None = None
    inline: DownloadedImage | None = None
    source_label: str | None = None
    native_sticker: bool = False


@dataclass(frozen=True)
class DownloadedImage:
    mime: str
    content: bytes

    def part(self):
        data = base64.b64encode(self.content).decode("ascii")
        return {"type": "image_url", "image_url": {"url": f"data:{self.mime};base64,{data}"}}


def onebot_image(attachment):
    file = attachment.get("file") or attachment.get("file_id")
    url = qq_media_url(attachment.get("url")) or qq_media_url(file)
    file_id = file if isinstance(file, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,159}", file) else None
    return ImageAttachment(url, file_id)


def wechat_image(attachment, *, legacy_sticker=False):
    native_sticker = attachment.get('native_sticker', legacy_sticker)
    if type(native_sticker) is not bool:
        raise ValueError('Invalid WeChat sticker metadata')
    if 'data_b64' not in attachment:
        return replace(onebot_image(attachment), native_sticker=native_sticker)
    value=attachment['data_b64']
    if not isinstance(value,str) or len(value)>((MAX_IMAGE_BYTES+2)//3)*4:raise ValueError('WeChat photo too large')
    try:data=base64.b64decode(value,validate=True)
    except ValueError:raise ValueError('Invalid WeChat photo encoding') from None
    mime=image_mime(data)
    if len(data)>MAX_IMAGE_BYTES or not mime or mime!=attachment.get('mime'):raise ValueError('Invalid WeChat photo type')
    label=attachment.get('source_label')
    if label is not None and (not isinstance(label,str) or len(label)>100):raise ValueError('Invalid media label')
    return ImageAttachment(None,inline=DownloadedImage(mime,data),source_label=label,native_sticker=native_sticker)


def qq_media_url(value):
    if not isinstance(value, str) or not value or len(value) > 4096:
        return None
    if value.startswith("//"):
        value = "https:" + value
    try:
        parsed = urlsplit(value)
        host = parsed.hostname or ""
        if (parsed.scheme not in {"http", "https"} or parsed.username or parsed.password
                or parsed.port not in {None, 80, 443}
                or not (host.endswith(".qpic.cn") or host in {"multimedia.nt.qq.com.cn", "multimedia.nt.qq.com", "gxh.vip.qq.com", "wxapp.tc.qq.com"})):
            return None
    except ValueError:
        return None
    return parsed._replace(scheme="https", netloc=host, fragment="").geturl()


def image_mime(data):
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    return None


async def download_image(client, url):
    try:
        async with asyncio.timeout(12):
            for _ in range(3):
                url = qq_media_url(url)
                if url is None:
                    return None
                async with client.stream("GET", url) as response:
                    if response.is_redirect and response.headers.get("location"):
                        url = urljoin(url, response.headers["location"])
                        continue
                    response.raise_for_status()
                    length = response.headers.get("content-length", "")
                    if length.isdigit() and int(length) > MAX_IMAGE_BYTES:
                        return None
                    data = bytearray()
                    async for chunk in response.aiter_bytes(chunk_size=65536):
                        if len(data) + len(chunk) > MAX_IMAGE_BYTES:
                            return None
                        data.extend(chunk)
                    mime = image_mime(data)
                    return DownloadedImage(mime, bytes(data)) if mime else None
    except (TimeoutError, ValueError, httpx.HTTPError, httpx.InvalidURL):
        return None
    return None


async def fetch_image(client, attachment, refresh=None):
    if attachment.inline is not None:return attachment.inline
    image = await download_image(client, attachment.url)
    if image is None and refresh and attachment.file_id:
        try:
            url = await refresh(attachment.file_id)
        except ValueError:
            return None
        if url != attachment.url:
            image = await download_image(client, url)
    return image
