"""Outbound-only desktop relay between local clients and the companion server."""
from __future__ import annotations

import argparse
import asyncio
import ipaddress
import json
import logging
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from websockets.asyncio.client import connect
from .normalize import FORWARD_ID

LOG = logging.getLogger("phoeyain.desktop")
MAX_SIZE = 1_000_000
IMAGE_FILE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,159}")


def validate_url(value: str, *, local: bool = False) -> str:
    if not isinstance(value, str):
        raise ValueError("WebSocket URL must be a string")
    url = urlsplit(value)
    if url.scheme not in {"ws", "wss"} or not url.hostname or url.username or url.password or url.query or url.fragment:
        raise ValueError("WebSocket URL must have no credentials, query or fragment")
    try:
        loopback = ipaddress.ip_address(url.hostname).is_loopback
    except ValueError:
        loopback = url.hostname.lower() == "localhost"
    if local and not loopback:
        raise ValueError("Desktop QQ/WeChat endpoint must be loopback")
    if not loopback and url.scheme != "wss":
        raise ValueError("Remote server requires wss; use ws only over a loopback SSH tunnel")
    return value


@dataclass(frozen=True)
class Link:
    channel: str
    remote_url: str
    local_url: str
    remote_token: str = field(repr=False)
    local_token: str = field(repr=False)
    bot_id: str = ""

    def __post_init__(self):
        if self.channel not in {"onebot", "wechat"}:
            raise ValueError("Unknown channel")
        validate_url(self.remote_url)
        validate_url(self.local_url, local=True)
        if not self.remote_token.strip() or not self.local_token.strip():
            raise ValueError("Both server and local transport tokens are required")
        if any(c in self.remote_token + self.local_token for c in "\r\n"):
            raise ValueError("Invalid token")
        if self.channel == "onebot" and not re.fullmatch(r"\d{5,12}", self.bot_id):
            raise ValueError("QQ bot_id must be explicitly configured")


def load_config(path: Path) -> list[Link]:
    config = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    server = config["server"]
    base = validate_url(server["url"]).rstrip("/")
    if urlsplit(base).path not in {"", "/"}:
        raise ValueError("server.url must be a WebSocket origin, without a path")
    links = []
    for name, channel in (("qq", "onebot"), ("wechat", "wechat")):
        item = config.get(name, {})
        if item.get("enabled", False):
            links.append(Link(channel, base + "/channels/" + channel, item["url"],
                              server["token"], item["token"], str(item.get("bot_id", ""))))
    if not links:
        raise ValueError("Enable at least one desktop transport")
    return links


def decode(raw) -> dict:
    if not isinstance(raw, str) or len(raw.encode("utf-8")) > MAX_SIZE:
        raise ValueError("Expected a bounded JSON text frame")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("Expected an object")
    return data


def inbound(link: Link, data: dict) -> bool:
    """Forward original authenticated metadata, never infer identity from text."""
    if link.channel == "onebot":
        if data.get("post_type") != "message":
            return False  # Heartbeats, own messages and API responses aren't conversations.
        if str(data.get("self_id", "")) != link.bot_id:
            raise ValueError("SnowLuma account does not match configured bot")
        return data.get("message_type") in {"group","private"}
    return data.get("type") == "message"


def outbound(link: Link, data: dict, *, allow_history=False, allow_forward=False) -> bool:
    """Allow plain-text group sends and narrowly scoped read-only group queries."""
    if link.channel == "onebot":
        if set(data) - {"action", "params", "echo"}:
            return False
        action = data.get("action")
        if action in {'get_status', 'get_login_info'} and isinstance(data.get('echo'), str) and data['echo'].startswith('qq-health:'):
            return data.get('params') == {} and bool(re.fullmatch(r'qq-health:[0-9a-f]{32}', data['echo']))
        if action in {'get_login_info','get_group_list'}:
            return data.get('params')=={} and isinstance(data.get('echo'),str) and bool(re.fullmatch(r'qq-groups:[0-9a-f]{32}',data['echo']))
        if action == 'get_group_member_list':
            params,echo=data.get('params'),data.get('echo')
            return (isinstance(params,dict) and set(params)=={'group_id'} and type(params['group_id']) is int
                    and bool(re.fullmatch(r'[1-9][0-9]{4,11}',str(params['group_id'])))
                    and isinstance(echo,str) and bool(re.fullmatch(r'qq-members:[0-9a-f]{32}',echo)))
        if action in {'get_group_msg_history', 'get_friend_msg_history'}:
            params, echo = data.get('params'), data.get('echo')
            key = 'group_id' if action == 'get_group_msg_history' else 'user_id'
            return (allow_history and isinstance(params, dict) and set(params) == {key, 'message_id', 'count', 'reverse_order'}
                    and type(params[key]) is int and bool(re.fullmatch(r'[1-9][0-9]{4,11}', str(params[key])))
                    and type(params['message_id']) is int and -(2**31) <= params['message_id'] < 2**31
                    and type(params['count']) is int and 1 <= params['count'] <= 50
                    and type(params['reverse_order']) is bool
                    and isinstance(echo, str) and bool(re.fullmatch(r'qq-history:[0-9a-f]{32}', echo)))
        if action == 'get_image':
            params, echo = data.get('params'), data.get('echo')
            return (isinstance(params, dict) and set(params) == {'file'} and isinstance(params['file'], str)
                    and bool(IMAGE_FILE.fullmatch(params['file'])) and isinstance(echo, str)
                    and bool(re.fullmatch(r'qq-image:[0-9a-f]{32}', echo)))
        if action == 'get_msg':
            params, echo = data.get('params'), data.get('echo')
            return (isinstance(params, dict) and set(params) == {'message_id'}
                    and type(params['message_id']) is int and -(2**63) <= params['message_id'] < 2**63
                    and isinstance(echo, str) and bool(re.fullmatch(r'qq-quote:[0-9a-f]{32}', echo)))
        if action == 'get_forward_msg':
            params, echo = data.get('params'), data.get('echo')
            return (allow_forward and isinstance(params, dict) and set(params) == {'id'}
                    and isinstance(params['id'], str) and bool(FORWARD_ID.fullmatch(params['id']))
                    and isinstance(echo, str) and bool(re.fullmatch(r'qq-forward:[0-9a-f]{32}', echo)))
        if 'echo' in data and (not isinstance(data['echo'], str) or not re.fullmatch(r'qq-send:[0-9a-f]{32}', data['echo'])):
            return False
        key = {"send_group_msg": "group_id","send_private_msg":"user_id"}.get(action)
        params = data.get("params")
        if not key or not isinstance(params, dict) or set(params) != {key, "message"}:
            return False
        if not re.fullmatch(r"\d{5,12}", str(params[key])):
            return False
        message = params["message"]
        return (isinstance(message, list) and 0 < len(message) <= 100
                and all(isinstance(p, dict) and set(p) == {"type", "data"}
                        and p["type"] == "text" and isinstance(p["data"], dict)
                        and set(p["data"]) == {"text"} and isinstance(p["data"]["text"], str)
                        and len(p["data"]["text"]) <= 16000 for p in message))
    return (set(data) <= {"type", "target_id", "text", "seq"}
            and data.get("type") == "send_text"
            and isinstance(data.get("target_id"), str) and 0 < len(data["target_id"]) <= 128
            and isinstance(data.get("text"), str) and len(data["text"]) <= 16000)


async def pump(source, destination, link: Link, *, to_server: bool, pending=None, image_files=None, reply_ids=None):
    pending=pending if pending is not None else {}
    image_files = image_files if image_files is not None else {}
    reply_ids = reply_ids if reply_ids is not None else {}
    async for raw in source:
        try:
            data = decode(raw)
            if link.channel=='onebot' and to_server and 'post_type' not in data:
                echo=data.get('echo')
                deadline = pending.pop(echo, 0) if isinstance(echo, str) else 0
                permitted = deadline > asyncio.get_running_loop().time()
            else:
                permitted = inbound(link, data) if to_server else outbound(link, data)
            if permitted and link.channel == 'onebot' and to_server and data.get('post_type') == 'message':
                segments = data.get('message')
                deadline = asyncio.get_running_loop().time() + 3600
                if isinstance(segments, str):
                    for ident in re.findall(r'\[CQ:reply,id=(-?\d{1,19})\]', segments):
                        reply_ids[int(ident)] = deadline
                if isinstance(segments, list):
                    for segment in segments:
                        if isinstance(segment, dict) and segment.get('type') == 'reply':
                            attachment = segment.get('data')
                            value = str(attachment.get('id', '')) if isinstance(attachment, dict) else ''
                            if re.fullmatch(r'-?\d{1,19}', value):
                                reply_ids[int(value)] = deadline
                        if not isinstance(segment, dict) or segment.get('type') != 'image':
                            continue
                        attachment = segment.get('data')
                        file = (attachment.get('file') or attachment.get('file_id')) if isinstance(attachment, dict) else None
                        if isinstance(file, str) and IMAGE_FILE.fullmatch(file):
                            image_files[file] = deadline
                    while len(image_files) > 1024:
                        image_files.pop(next(iter(image_files)))
                while len(reply_ids) > 1024:
                    reply_ids.pop(next(iter(reply_ids)))
            if permitted and not to_server and link.channel == 'onebot' and 'echo' in data:
                now=asyncio.get_running_loop().time()
                if data.get('action') == 'get_image' and image_files.get(data['params']['file'], 0) <= now:
                    raise ValueError('Image was not observed in an incoming group message')
                if data.get('action') == 'get_msg' and reply_ids.get(data['params']['message_id'], 0) <= now:
                    raise ValueError('Message was not quoted in an incoming group message')
                for echo in [e for e,deadline in pending.items() if deadline<now]:pending.pop(echo,None)
                if len(pending)>=16:raise ValueError('Too many pending QQ requests')
                pending[data['echo']]=now+20
        except (ValueError, TypeError, KeyError):
            LOG.warning("%s rejected invalid %s frame", link.channel, "event" if to_server else "command")
            continue
        if permitted:
            await destination.send(json.dumps(data, ensure_ascii=False))
        elif not to_server:
            LOG.warning("%s rejected unsupported command", link.channel)


async def relay_once(link: Link):
    options = dict(max_size=MAX_SIZE, max_queue=16, open_timeout=10,
                   close_timeout=5, ping_interval=20, ping_timeout=20, proxy=None)
    # Connect locally first: a missing desktop client must not claim the server channel.
    async with connect(link.local_url, additional_headers={"Authorization": "Bearer " + link.local_token}, **options) as local:
        async with connect(link.remote_url, additional_headers={"Authorization": "Bearer " + link.remote_token}, **options) as remote:
            LOG.info("%s connected", link.channel)
            pending, image_files, reply_ids = {}, {}, {}
            tasks = [asyncio.create_task(pump(local, remote, link, to_server=True, pending=pending, image_files=image_files, reply_ids=reply_ids)),
                     asyncio.create_task(pump(remote, local, link, to_server=False, pending=pending, image_files=image_files, reply_ids=reply_ids))]
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
    # No offline command queue or automatic resend: avoid duplicate real messages.


async def run_link(link: Link):
    delay = 1
    while True:
        started = asyncio.get_running_loop().time()
        try:
            await relay_once(link)
        except Exception as exc:
            # Exception text / URLs / payloads can contain credentials or personal data.
            LOG.warning("%s disconnected (%s); reconnecting", link.channel, type(exc).__name__)
        if asyncio.get_running_loop().time() - started > 60:
            delay = 1
        await asyncio.sleep(delay)
        delay = min(delay * 2, 30)


async def run(links: list[Link]):
    tasks = [asyncio.create_task(run_link(link)) for link in links]
    try:
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def main():
    parser = argparse.ArgumentParser(description="Phoeyain local QQ/WeChat transport gateway")
    parser.add_argument("--config", type=Path, default=Path("desktop.local.toml"))
    parser.add_argument("--check", action="store_true", help="Validate configuration without connecting")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        links = load_config(args.config)
    except (OSError, ValueError, KeyError, TypeError):
        parser.exit(2, "Invalid desktop configuration; check file, URLs, tokens and bot_id.\n")
    if args.check:
        print("Configured transports: " + ", ".join(link.channel for link in links))
        return
    try:
        asyncio.run(run(links))
    except KeyboardInterrupt:
        pass
