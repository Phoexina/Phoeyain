"""Resolve desktop WeChat sticker files before sending image attachments upstream."""
import base64
from datetime import datetime
import hashlib
import http.client
from pathlib import Path
import re
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET

from .wechat_images import MAX_WECHAT_IMAGE_BYTES
from .wechat_transport import sticker_images


LEGACY_HOST = 'vweixinf.tc.qq.com'


def checked_image(data, digest):
    if len(data) > MAX_WECHAT_IMAGE_BYTES or hashlib.md5(data).hexdigest() != digest:
        return None
    if data.startswith(b'\xff\xd8\xff'):
        mime = 'image/jpeg'
    elif data.startswith(b'\x89PNG\r\n\x1a\n'):
        mime = 'image/png'
    elif data.startswith((b'GIF87a', b'GIF89a')):
        mime = 'image/gif'
    elif data.startswith(b'RIFF') and data[8:12] == b'WEBP':
        mime = 'image/webp'
    else:
        return None
    return {'mime': mime, 'data_b64': base64.b64encode(data).decode('ascii')}


def legacy_sticker(url, digest):
    if len(url) > 4096:
        return None
    parsed = urlsplit(url)
    if (parsed.scheme not in {'http', 'https'} or parsed.hostname != LEGACY_HOST
            or parsed.username or parsed.password or parsed.port not in {None, 80, 443}):
        return None
    path = parsed.path or '/'
    if parsed.query:
        path += '?' + parsed.query
    # This native CDN also serves HTTP-only sticker records. Never follow a
    # redirect or accept bytes that differ from the native sticker digest.
    cls = http.client.HTTPSConnection if parsed.scheme == 'https' else http.client.HTTPConnection
    with_connection = cls(LEGACY_HOST, timeout=4)
    try:
        with_connection.request('GET', path)
        with with_connection.getresponse() as response:
            if response.status == 200:
                return checked_image(response.read(MAX_WECHAT_IMAGE_BYTES + 1), digest)
    finally:
        with_connection.close()


def resolve_sticker(row, profile):
    fallback = sticker_images(row)
    try:
        emoji = ET.fromstring(row.get('content') or '').find('.//emoji')
        if emoji is None:
            return fallback
        digest = emoji.get('md5', '').lower()
        if not re.fullmatch(r'[0-9a-f]{32}', digest):
            return fallback
        month = datetime.fromtimestamp(row['create_time']).strftime('%Y-%m')
        cached = Path(profile) / 'cache' / month / 'Emoticon' / digest[:2] / digest
        if cached.is_file() and cached.stat().st_size <= MAX_WECHAT_IMAGE_BYTES:
            attachment = checked_image(cached.read_bytes(), digest)
            if attachment:
                return [attachment]
        attachment = legacy_sticker(emoji.get('cdnurl', ''), digest)
        return [attachment] if attachment else fallback
    except (ET.ParseError, OSError, ValueError, TypeError, KeyError, http.client.HTTPException):
        return fallback
