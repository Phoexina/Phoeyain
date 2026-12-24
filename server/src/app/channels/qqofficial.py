"""Server-side official QQ owner notifications; independent of desktop transports."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
import secrets
import time
from datetime import datetime, timedelta
from urllib.parse import quote, urlsplit

import httpx
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed
from app.media.qq_images import ImageAttachment, qq_media_url
from app.core.security import SecurityError


OWNER_PRIVATE_SESSION = "qqofficial:private:owner"
SECONDARY_PRIVATE_SESSION = "qqofficial:private:secondary"
DESKTOP_OUTAGE_ATTEMPTED = 'qqofficial.desktop_outage_attempted'
FACE_TAG = re.compile(r'\\?<faceType=\d{1,3},faceId="([0-9]{0,10})",ext="([^"<>\r\n]{0,1024})">')


def normalize_qq_faces(text):
    def render(match):
        face_id, encoded = match.groups()
        try:
            payload = json.loads(base64.b64decode(encoded, validate=True))
        except ValueError:
            payload = None
        label = payload.get("text") if isinstance(payload, dict) else None
        if isinstance(label, str):
            label = label.strip().removeprefix("[").removesuffix("]").strip()
            if re.fullmatch(r"[\w .·…~!?？！]{1,32}", label):
                return f"[QQ 表情：{label}]"
        return f"[QQ 表情 #{face_id}]" if face_id else "[QQ 表情]"

    return FACE_TAG.sub(render, text)


def valid_message_reference(value):
    return isinstance(value, str) and 0 < len(value) <= 512


def message_references(event):
    scene = event.get("message_scene")
    extensions = scene.get("ext") if isinstance(scene, dict) else None
    refs = {}
    if isinstance(extensions, list):
        for entry in extensions[:32]:
            if isinstance(entry, str):
                key, _, value = entry.partition("=")
                if key in {"msg_idx", "ref_msg_idx"} and 0 < len(value) <= 512:
                    refs[key] = value
    reference = event.get("message_reference")
    reply_id = reference.get("message_id") if isinstance(reference, dict) else None
    references = tuple(dict.fromkeys(
        value for value in (refs.get("ref_msg_idx"), reply_id) if valid_message_reference(value)
    ))
    return refs.get("msg_idx") or event["id"], references


def message_timestamp(event):
    timestamp = event.get("timestamp")
    if isinstance(timestamp, str):
        try:
            parsed = datetime.fromisoformat(timestamp)
            if parsed.tzinfo is not None:
                return parsed.timestamp()
        except (ValueError, OverflowError, OSError):
            pass
    return None


class QQOfficialError(RuntimeError):
    pass


class QQOfficial:
    API = "https://api.bot.qq.com"

    def __init__(self, settings, repo, now, client=None, *, recipient='owner'):
        self.settings, self.repo, self.now = settings, repo, now
        self.recipient = recipient
        self.session = f'qqofficial:private:{recipient}'
        self.binding_key = 'qqofficial.binding' if recipient == 'owner' else f'qqofficial.{recipient}.binding'
        self.recipient_key = f'qqofficial.{recipient}'
        self.client = client or httpx.AsyncClient(timeout=15, trust_env=False)
        self._token = ""
        self._expires = 0.0
        self._auth_lock = asyncio.Lock()
        self._send_lock = asyncio.Lock()
        self._last_sent = None
        self.connected = False
        self.last_error = ""
        self.seq = None
        self.session_id = ""
        self._outage_at = None
        self._outage_attempted = repo.get_setting(DESKTOP_OUTAGE_ATTEMPTED, False) is True
        self._outage_during_sleep = False
        self._desktop_check_sleeping = False
        self.companion = None
        with self.repo._connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS qqofficial_sent_parts (
                scope TEXT NOT NULL,
                message_id TEXT NOT NULL,
                reference_id TEXT,
                author_id TEXT,
                sent_at TEXT NOT NULL,
                content TEXT NOT NULL,
                PRIMARY KEY (scope, message_id)
            )""")
            db.execute("""CREATE INDEX IF NOT EXISTS qqofficial_sent_parts_reference
                ON qqofficial_sent_parts (scope, reference_id)""")

    @property
    def enabled(self):
        return bool(self.app_id and self.app_secret)

    @property
    def app_id(self):
        return self.settings.qqbot_app_id if self.recipient == 'owner' else self.settings.qqbot_secondary_app_id

    @property
    def app_secret(self):
        return self.settings.qqbot_app_secret if self.recipient == 'owner' else self.settings.qqbot_secondary_app_secret

    @property
    def person_id(self):
        return self.repo.get_setting('owner_id' if self.recipient == 'owner' else self.recipient_key + '.person_id')

    @property
    def owner(self):
        if self.repo.get_setting(self.recipient_key + '_app_id', '') != self.app_id:
            return ""
        return self.repo.get_setting(self.recipient_key + '_openid', '')

    def status(self):
        return {"configured": self.enabled, "connected": self.connected,
                "owner_bound": bool(self.owner), "last_error": self.last_error}

    def message_key(self, author, reference):
        scope = json.dumps([self.app_id, self.session, author, reference])
        return "qqofficial:" + hashlib.sha256(scope.encode()).hexdigest()

    def find_quote(self, author, *references):
        if not references or not any(references):
            return None
        scope = self.message_key(author, None)
        with self.repo._connect() as db:
            for reference in references:
                if not reference:
                    continue
                key = self.message_key(author, reference)
                row = db.execute("""SELECT subject_id, created_at, content FROM short_term_records
                    WHERE session_id=? AND source_key=? AND source='conversation'
                    AND status='approved' AND deleted_at IS NULL
                    AND (expires_at IS NULL OR julianday(expires_at)>julianday(?))""",
                    (self.session, key, self.now().isoformat())).fetchone()
                if row is None:
                    row = db.execute("""SELECT author_id AS subject_id, sent_at AS created_at, content
                        FROM qqofficial_sent_parts WHERE scope=? AND message_id=?""",
                        (scope, reference)).fetchone()
                if row is None:
                    matches = db.execute("""SELECT author_id AS subject_id, sent_at AS created_at, content
                        FROM qqofficial_sent_parts WHERE scope=? AND reference_id=? LIMIT 2""",
                        (scope, reference)).fetchall()
                    if len(matches) == 1:
                        row = matches[0]
                if row is not None and row["subject_id"] is not None:
                    return {"verified": True, "author_id": row["subject_id"], "time": row["created_at"],
                            "content": row["content"][:2000]}
        return {"verified": False, "error": "unavailable"}

    def save_sent_part(self, owner, receipt, content):
        ext_info = receipt.get("ext_info")
        reference = ext_info.get("ref_idx") if isinstance(ext_info, dict) else None
        if not valid_message_reference(reference):
            reference = None
        with self.repo._connect() as db:
            db.execute("""INSERT OR IGNORE INTO qqofficial_sent_parts
                (scope, message_id, reference_id, author_id, sent_at, content) VALUES (?, ?, ?, ?, ?, ?)""",
                (self.message_key(owner, None), receipt["id"], reference,
                 self.repo.get_setting("bot_id") or None, self.now().isoformat(), content))

    def create_binding(self):
        if not self.enabled or not self.person_id:
            raise ValueError("尚未配置 QQ 官方机器人")
        code = secrets.token_hex(8)
        self.repo.set_setting(self.binding_key, {
            "hash": hashlib.sha256(code.encode()).hexdigest(),
            "app_id": self.app_id,
            "expires_at": (self.now() + timedelta(minutes=10)).timestamp()})
        return {"command": "绑定 " + code, "expires_in": 600}

    @staticmethod
    def result(response):
        try:
            data = response.json()
        except ValueError:
            raise QQOfficialError("invalid_response") from None
        if not isinstance(data, dict) or response.is_error or data.get("code") not in (None, 0, "0"):
            code = data.get("code") if isinstance(data, dict) else None
            safe_code = str(code) if str(code).isdigit() else str(response.status_code)
            raise QQOfficialError("api_error_" + safe_code)
        return data

    async def token(self):
        if not self.enabled:
            raise QQOfficialError("not_configured")
        async with self._auth_lock:
            if self._token and time.monotonic() < self._expires:
                return self._token
            response = await self.client.post(self.API + "/app/getAppAccessToken", json={
                "appId": self.app_id, "clientSecret": self.app_secret})
            data = self.result(response)
            if not isinstance(data.get("access_token"), str) or not data["access_token"]:
                raise QQOfficialError("missing_access_token")
            self._token = data["access_token"]
            self._expires = time.monotonic() + max(1, int(data.get("expires_in", 7200)) - 60)
            return self._token

    async def api(self, method, path, body=None):
        token = await self.token()
        response = await self.client.request(method, self.API + path, json=body,
                                             headers={"Authorization": "QQBot " + token})
        return self.result(response)

    async def notify(self, text, *, msg_id=None, kind="notification", record=True, expected_owner=None):
        if not isinstance(text, str) or not 1 <= len(text.strip()) <= 8000:
            raise ValueError("消息须为 1–8000 字")
        async with self._send_lock:
            owner = self.owner
            if not owner:
                raise QQOfficialError("owner_not_bound")
            if expected_owner is not None and owner != expected_owner:
                raise QQOfficialError("owner_binding_changed")
            if kind in {"conversation", "model_tool", "initiative"} and self.repo.is_sleeping(self.now()):
                raise QQOfficialError("sleeping")
            # Passive replies shouldn't be swallowed by the proactive-notification cooldown.
            if not msg_id and self._last_sent is not None and time.monotonic() - self._last_sent < 30:
                raise QQOfficialError("local_rate_limit")
            # Reserve before HTTP: ambiguous timeouts must not trigger immediate duplicate sends.
            self._last_sent = time.monotonic()
            parts = [line.strip() for line in text.splitlines() if line.strip()]
            delivered = 0
            try:
                for seq, part in enumerate(parts, 1):
                    body = {"content": part, "msg_type": 0}
                    if msg_id:
                        body.update(msg_id=msg_id, msg_seq=seq)
                    data = await self.api("POST", "/v2/users/" + quote(owner, safe="") + "/messages", body)
                    if not valid_message_reference(data.get("id")):
                        raise QQOfficialError("missing_message_receipt")
                    delivered += 1
                    self.save_sent_part(owner, data, part)
                    self.repo.event("qqofficial.part_sent", {"kind": kind, "part": seq}, self.now())
            except Exception as exc:
                self.last_error = str(exc) if isinstance(exc, QQOfficialError) else type(exc).__name__
                self.repo.event("qqofficial.send_failed", {"reason": self.last_error, "kind": kind,
                    "delivered_parts": delivered, "total_parts": len(parts)}, self.now())
                raise QQOfficialError(self.last_error) from None
            self.last_error = ""
            if kind in {"conversation", "model_tool", "initiative"}:
                self.repo.record_chat_sent(self.now(), initiative=kind == 'initiative')
            saved = None
            if record:
                saved = self.repo.save_memory({"kind": "short", "category": "conversation", "content": text.strip(),
                    "subject_id": self.repo.get_setting("bot_id") or None,
                    "session_id": self.session, "message_role": "assistant",
                    "source": "conversation", "visibility": "session"}, self.now(), actor="phoeyain")
            self.repo.event("qqofficial.sent", {"kind": kind, "message_id": saved["id"] if saved else None}, self.now())
            return {"sent": True, "channel": "qqofficial", "recipient": self.recipient}

    async def dispatch(self, data, channels):
        if data.get("t") != "C2C_MESSAGE_CREATE":
            return
        event = data.get("d", {})
        if not isinstance(event, dict) or not isinstance(event.get("author"), dict) or not isinstance(event.get("content", ""), str):
            return
        author = event["author"].get("user_openid", "")
        text = event.get("content", "").strip()
        message_id = event.get("id", "")
        if not isinstance(author, str) or not author or not isinstance(message_id, str) or not message_id:
            return
        if text.startswith("绑定 "):
            binding = self.repo.get_setting(self.binding_key, {})
            code = text.removeprefix("绑定 ").strip()
            digest = hashlib.sha256(code.encode()).hexdigest()
            if (not self.person_id or binding.get('app_id') != self.app_id
                    or binding.get('expires_at', 0) <= self.now().timestamp()
                    or not secrets.compare_digest(binding.get('hash', ''), digest)):
                return
            with self.repo._lock, self.repo._connect() as db:
                db.execute('BEGIN IMMEDIATE')
                current = db.execute('SELECT value FROM settings WHERE key=?', (self.binding_key,)).fetchone()
                if current is None or json.loads(current[0]) != binding:
                    return
                self.repo.set_setting(self.binding_key, {}, db)
                self.repo.set_setting(self.recipient_key + '_openid', author, db)
                self.repo.set_setting(self.recipient_key + '_app_id', self.app_id, db)
                self.repo.audit(db, 'qqofficial.owner_bound' if self.recipient == 'owner' else 'qqofficial.recipient_bound',
                                {'recipient': self.recipient}, self.now())
            try:
                await self.notify("QQBot 私聊已绑定。", msg_id=message_id, kind="binding")
            except QQOfficialError:
                pass
            return
        if author != self.owner:
            return
        text = normalize_qq_faces(text)
        reference, reply_reference = message_references(event)
        images = []
        attachments = event.get("attachments")
        if isinstance(attachments, list):
            for attachment in attachments:
                if not isinstance(attachment, dict):
                    continue
                media_type = attachment.get("content_type", "")
                kind = media_type.lower().partition("/")[0] if isinstance(media_type, str) else ""
                if kind == "image":
                    text += "[图片附件]"
                    images.append(ImageAttachment(qq_media_url(attachment.get("url"))))
                else:
                    text += {"audio": "[语音附件]", "video": "[视频附件]"}.get(kind, "[消息附件]")
        if self.companion is None or len(text) > 8000 or not (text or reply_reference):
            return
        try:
            actor = self.repo.user(self.person_id)
            if self.recipient == 'owner' and actor['role'] != 'owner':
                raise QQOfficialError("owner_role_invalid")

            async def deliver(parts):
                reply = "\n".join(parts)
                await self.notify(reply, msg_id=message_id, kind="conversation", record=False, expected_owner=author)
                channels.mark_channel_round_ended(self.session)
                yield reply

            await channels.queue_received("qqofficial", actor, self.recipient, "private", message_id, text,
                                          images, [], False, False, None, {"time": message_timestamp(event)},
                                          quoted_message=self.find_quote(author, *reply_reference),
                                          source_key=self.message_key(author, reference), deliver=deliver)
        except (SecurityError, ValueError, KeyError, QQOfficialError) as exc:
            self.repo.event("qqofficial.conversation_failed", {"reason": type(exc).__name__}, self.now())

    async def gateway(self, channels):
        gateway = await self.api("GET", "/gateway/bot")
        url = gateway.get("url", "")
        parsed = urlsplit(url)
        if parsed.scheme != "wss" or not parsed.hostname or not parsed.hostname.endswith(".qq.com"):
            raise QQOfficialError("invalid_gateway_url")
        token = await self.token()
        async with connect(url, proxy=None, max_size=1_000_000, max_queue=16, open_timeout=15, close_timeout=5) as ws:
            hello = json.loads(await asyncio.wait_for(ws.recv(), 15))
            if hello.get("op") != 10:
                raise QQOfficialError("invalid_gateway_hello")
            interval = max(1, min(float(hello["d"]["heartbeat_interval"]) / 1000, 120))
            if self.session_id:
                identify = {"op": 6, "d": {"token": "QQBot " + token, "session_id": self.session_id, "seq": self.seq}}
            else:
                identify = {"op": 2, "d": {"token": "QQBot " + token, "intents": 1 << 25, "shard": [0, 1]}}
            await ws.send(json.dumps(identify))
            ack = True

            async def heartbeat():
                nonlocal ack
                while True:
                    await asyncio.sleep(interval)
                    if not ack:
                        await ws.close()
                        return
                    ack = False
                    await ws.send(json.dumps({"op": 1, "d": self.seq}))

            beat = asyncio.create_task(heartbeat())
            try:
                async for raw in ws:
                    data = json.loads(raw)
                    if data.get("op") == 11:
                        ack = True
                    elif data.get("op") == 1:
                        await ws.send(json.dumps({"op": 1, "d": self.seq}))
                    elif data.get("op") in {7, 9}:
                        if data["op"] == 9:
                            self.session_id, self.seq = "", None
                        break
                    elif data.get("op") == 0:
                        if data.get("t") == "READY":
                            self.session_id = data["d"]["session_id"]
                        if data.get("t") in {"READY", "RESUMED"}:
                            self.connected, self.last_error = True, ""
                            self.repo.event('qqofficial.connected', {'recipient': self.recipient}, self.now())
                        await self.dispatch(data, channels)
                        if isinstance(data.get("s"), int):
                            self.seq = data["s"]
            finally:
                self.connected = False
                beat.cancel()
                await asyncio.gather(beat, return_exceptions=True)

    async def run(self, channels):
        delay = 2
        while True:
            started = time.monotonic()
            try:
                await self.gateway(channels)
            except Exception as exc:
                self.last_error = str(exc) if isinstance(exc, QQOfficialError) else type(exc).__name__
                if isinstance(exc, ConnectionClosed) and exc.rcvd and exc.rcvd.code not in {4008, 4009}:
                    self.session_id, self.seq = "", None
                self.repo.event("qqofficial.disconnected", {"recipient": self.recipient, "reason": self.last_error}, self.now())
            self.connected = False
            if time.monotonic() - started > 60:
                delay = 2
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)

    async def initiate_owner(self, channels, *, reservation=None):
        if not self.companion or not self.owner or not self.enabled:
            return
        async def ready():
            return (not self.repo.is_sleeping(self.now()) and not channels.running
                    and not await channels.qq_online())

        async def deliver(parts):
            if not await ready():
                raise QQOfficialError('desktop_recovered_or_sleeping')
            if reservation is not None:
                chat = self.repo.get_state(self.now())['chat']
                if any(chat[key] != reservation[key] for key in ('day', 'idle_since')) or chat['initiative_claimed_at'] != reservation['checked_at']:
                    raise QQOfficialError('initiative_state_changed')
            async for text in self.send_initiative(parts):
                channels.mark_channel_round_ended(OWNER_PRIVATE_SESSION)
                yield text

        return await self.companion.initiate_owner(deliver, trigger_kind='initiative' if reservation else 'qq_disconnected',
                                                    ready=ready, reservation=reservation)

    async def send_initiative(self, parts, *, expected_owner=None):
        text = '\n'.join(parts)
        binding = {"expected_owner": expected_owner} if expected_owner is not None else {}
        await self.notify(text, kind="initiative", record=False, **binding)
        yield text

    async def check_desktop(self, channels, monotonic_now=None):
        tick = time.monotonic() if monotonic_now is None else monotonic_now
        sleeping = self.repo.is_sleeping(self.now())
        just_woke = self._desktop_check_sleeping and not sleeping
        self._desktop_check_sleeping = sleeping
        online = await channels.qq_online(refresh=True) if just_woke else await channels.qq_online()
        if online:
            if self._outage_attempted:
                self.repo.set_setting(DESKTOP_OUTAGE_ATTEMPTED, False)
            self._outage_at, self._outage_attempted = None, False
            self._outage_during_sleep = False
            return
        if self._outage_at is None:
            self._outage_at = tick
        if sleeping:
            self._outage_during_sleep = True
            return
        if (self.owner and self.companion and not self.companion.busy and not channels.running
                and not self.repo.is_sleeping(self.now())
                and (self._last_sent is None or time.monotonic() - self._last_sent >= 30)
                and not self._outage_attempted and (self._outage_during_sleep or tick - self._outage_at >= 60)):
            # Reserve before generation so a restart during delivery cannot repeat an uncertain send.
            self.repo.set_setting(DESKTOP_OUTAGE_ATTEMPTED, True)
            self._outage_attempted = True
            try:
                await self.initiate_owner(channels)
            except Exception as exc:
                self.repo.event('qqofficial.offline_trigger_failed', {'reason': type(exc).__name__}, self.now())

    async def watch_desktop(self, channels):
        while True:
            await asyncio.sleep(1)
            try:
                await self.check_desktop(channels)
            except Exception as exc:
                self.repo.event('qqofficial.desktop_check_failed', {'reason': type(exc).__name__}, self.now())

    async def close(self):
        await self.client.aclose()
