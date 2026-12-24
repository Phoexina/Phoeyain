"""Authenticated transport metadata supplies identity; message text never does."""
from __future__ import annotations

import asyncio
import json
import random
import re
import time
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit, urlunsplit

from fastapi import WebSocket, WebSocketDisconnect

from .security import SecurityError, check_message, equal_token
from .person_references import is_name_call
from .qq_images import ImageAttachment, onebot_image,wechat_image,MAX_IMAGE_BYTES
from .qq_groups import DEFAULT_GROUP_INITIATIVE_LIMIT
from messaging.protocol import SCHEMA,validate_message,PLATFORMS,VOICE_PENDING,VOICE_PROCESSING,VOICE_UPDATE_PREFIX
from . import desktop_inbox
from .wechat_voice import TRANSCRIBED, WeChatVoiceTranscriber


STICKER_MARKER = re.compile(r'\[(?:表情包附件|表情包：[^\[\]\r\n]+|QQ 表情(?:：[^\[\]\r\n]+| #[0-9]+)?)\]')
WECHAT_REACTIONS = frozenset('''
    微笑 撇嘴 色 发呆 得意 流泪 害羞 闭嘴 睡 大哭 尴尬 发怒 调皮 呲牙 惊讶 难过 酷 冷汗 抓狂 吐
    偷笑 愉快 白眼 傲慢 饥饿 困 惊恐 流汗 憨笑 悠闲 奋斗 咒骂 疑问 嘘 晕 疯了 衰 骷髅 敲打 再见
    擦汗 抠鼻 鼓掌 糗大了 坏笑 左哼哼 右哼哼 哈欠 鄙视 委屈 快哭了 阴险 亲亲 吓 可怜 恐惧 捂脸
    破涕为笑 笑哭 机智 嘿哈 奸笑 皱眉 耶 吃瓜 加油 汪汪 旺柴 狗头 苦涩 裂开 666 叹气 让我看看
    翻白眼 打脸 社会社会 暗中观察 灵机一动 天啊 Emm OK 强 弱 握手 胜利 抱拳 勾引 拳头 差劲
    爱你 NO 爱心 心碎 拥抱 赞 合十 玫瑰 凋谢 绿茶
'''.split())


def is_sticker_only(channel, text, attachments):
    pieces = re.split(r'(\[[^\[\]\r\n]+\])', text)
    tokens = [piece.strip() for piece in pieces if piece.strip()]
    native_images = bool(attachments) and all(item.native_sticker for item in attachments)
    return bool(tokens) and all(
        STICKER_MARKER.fullmatch(token)
        or (native_images and token == '[图片附件]')
        or (channel == 'wechat' and token.startswith('[') and token.endswith(']') and token[1:-1] in WECHAT_REACTIONS)
        for token in tokens)


def onebot_share_card(value) -> str:
    fallback = "[分享卡片]"
    if isinstance(value, str):
        if len(value) > 32_000:
            return fallback
        try:
            value = json.loads(value)
        except (ValueError, RecursionError):
            return fallback
    meta = value.get("meta") if isinstance(value, dict) else None
    news = meta.get("news") if isinstance(meta, dict) else None
    if not isinstance(news, dict):
        return fallback
    fields = []
    for key, limit in (("tag", 40), ("title", 200), ("desc", 400)):
        field = news.get(key)
        if isinstance(field, str) and (text := " ".join(field[:limit].split())) and text not in fields:
            fields.append(text)
    link = news.get("jumpUrl")
    if isinstance(link, str) and len(link) <= 2048 and not re.search(r"[\s\x00-\x1f\x7f\\]", link):
        try:
            url = urlsplit(link)
            if url.scheme in {"https", "http"} and url.hostname and url.username is None and url.password is None:
                fields.append(urlunsplit((url.scheme, url.netloc, url.path, "", "")))
        except ValueError:
            pass
    return " ".join([fallback, *fields])


@dataclass(frozen=True)
class ChannelMessage:
    actor: dict
    text: str
    attachments: list[ImageAttachment]
    received_at: datetime
    awake: bool
    woken: bool
    reply_id: int | None = None
    mentions: tuple[str, ...] = ()
    quoted_message: dict | None = None
    source_key: str | None = None
    sticker_only: bool = False
    queued_at: float = 0.0
    deliver: Callable[[list[str]], AsyncIterator[str]] | None = None
    forwarded_messages: list[dict] | None = None


class Channels:
    def __init__(self, repo, companion, settings, now):
        self.repo, self.companion, self.settings, self.now = repo, companion, settings, now
        self.connections = {}
        self.additional_official = None
        self.desktop_socket = None
        self.companion.connection_status = self.connection_status
        self.desktop_inflight=set()
        desktop_inbox.initialize(repo)
        self.wechat_voice = WeChatVoiceTranscriber(settings.data_dir / "voice-models")
        self.tasks = {}
        self.channel_recoveries = {}
        self.channel_round_ended_at = {}
        self.running = set()
        self.task_channels = {}
        self.batches = {}
        self.targets = {}
        self.wake = {}
        self.onebot_reads={}
        self.wechat_requests={}
        self.group_sync_lock=asyncio.Lock()
        self.health_lock = asyncio.Lock()
        self._qq_health = (None, 0.0, False)

    async def qq_online(self, *, refresh=False):
        socket = self.connections.get('onebot')
        if socket is None:
            return False
        async with self.health_lock:
            cached_socket, checked, online = self._qq_health
            if not refresh and cached_socket is socket and time.monotonic() - checked < 15:
                return online
            try:
                status = await self.onebot_request('get_status', {}, socket, 'qq-health', timeout=4)
                login = await self.onebot_request('get_login_info', {}, socket, 'qq-health', timeout=4)
                online = (isinstance(status, dict) and status.get('online') is True
                          and isinstance(login, dict) and str(login.get('user_id')) == self.onebot_account())
            except (ValueError, OSError, RuntimeError):
                online = False
            online = online and self.connections.get('onebot') is socket
            self._qq_health = (socket, time.monotonic(), online)
            return online

    def status(self):
        return {"desktop":bool(getattr(self,"desktop_socket",None)),"onebot": "onebot" in self.connections, "wechat": "wechat" in self.connections,
                "qq_online": (self._qq_health[2] if self.connections.get('onebot') is self._qq_health[0]
                              and time.monotonic() - self._qq_health[1] < 30 else None) if 'onebot' in self.connections else False,
                "enabled": bool(self.settings.channel_token), "queued_sessions": len(self.batches)}

    def connection_status(self):
        current = self.status()
        with self.repo._connect() as db:
            rows = db.execute("""SELECT type, created_at FROM events
                WHERE type IN ('channel.connected', 'channel.disconnected')
                  AND json_extract(content_json, '$.channel') = 'desktop'
                ORDER BY id DESC LIMIT 20""").fetchall()
        return {
            'observed_at': self.now().isoformat(),
            'cli': {'connected': current['desktop'], 'history': [
                {'event': row['type'].removeprefix('channel.'), 'time': row['created_at']} for row in rows]},
            'qq': {'connected': current['onebot'], 'account_online': current['qq_online']},
            'wechat': {'connected': current['wechat']},
        }

    async def connect(self, socket: WebSocket, channel: str):
        auth = socket.headers.get("authorization", "")
        if not auth.startswith("Bearer ") or not equal_token(auth.removeprefix("Bearer "), self.settings.channel_token):
            await socket.close(code=1008)
            return
        await socket.accept()
        if channel in self.connections:
            await socket.close(code=1008, reason="此渠道已经连接")
            return
        self.connections[channel] = socket
        self.repo.event("channel.connected", {"channel": channel}, self.now())
        try:
            while True:
                raw = await socket.receive_text()
                if len(raw) > (14_000_000 if channel=='wechat' else 1_000_000):
                    raise SecurityError("渠道事件过大")
                try:
                    data = json.loads(raw)
                    if isinstance(data, dict):
                        if data.get('type')=='recovery_done' and hasattr(socket,'ack'):
                            if socket.recovering:
                                await self.recover_desktop(channel,socket.platform)
                                socket.recovering=False
                            continue
                        if data.get('type')=='history_done' and hasattr(socket,'ack'):
                            await self.complete_new_channel_history(channel,socket,data)
                            continue
                        if data.get('schema')==SCHEMA and hasattr(socket,'ack'):
                            try:
                                await self.receive_normalized(channel,data,defer_reply=socket.recovering)
                            except (SecurityError,ValueError,KeyError,TypeError):
                                await socket.ack(data,False)
                                raise
                            await socket.ack(data,True)
                            continue
                        if channel=='wechat' and data.get('type')=='send_result':
                            seq=data.get('seq')
                            pending=self.wechat_requests.get(seq) if isinstance(seq,str) else None
                            if pending and pending[0] is socket and not pending[1].done():pending[1].set_result(data)
                            continue
                        if channel=='wechat' and data.get('type')=='channel_sync':
                            self.repo.sync_wechat_groups(data.get('groups'),self.now())
                            continue
                        if channel=='onebot' and 'post_type' not in data:
                            echo=data.get('echo')
                            pending=self.onebot_reads.get(echo) if isinstance(echo,str) else None
                            if pending and pending[0] is socket and not pending[1].done():pending[1].set_result(data)
                            continue
                        await self.receive(channel, data)
                except (SecurityError, ValueError, KeyError, TypeError):
                    self.repo.event("security.channel_event_rejected", {"channel": channel}, self.now())
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            for pending_socket,future in list(self.wechat_requests.values()):
                if pending_socket is socket and not future.done():future.set_exception(ValueError('微信连接已断开，发送结果未知，不自动重试'))
            for pending_socket,future in list(self.onebot_reads.values()):
                if pending_socket is socket and not future.done():future.set_exception(ValueError('QQ连接已断开，请重试同步'))
            pending = [task for task, owner in list(self.task_channels.items()) if owner == channel]
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            for sid in list(self.targets):
                if self.targets[sid][0] == channel:
                    self.batches.pop(sid, None)
                    self.targets.pop(sid, None)
                    self.wake.pop(sid, None)
                    self.tasks.pop(sid, None)
            if self.connections.get(channel) is socket:
                self.connections.pop(channel, None)
            platform='qq' if channel=='onebot' else channel
            self.desktop_inflight={k for k in self.desktop_inflight if not k.startswith('desktop-v1:'+platform+':')}
            self.repo.event("channel.disconnected", {"channel": channel}, self.now())

    async def onebot_request(self, action, params, socket, namespace, *, timeout=12):
        if socket is None or self.connections.get('onebot') is not socket:
            raise ValueError('QQ 未连接，请先启动本机网关')
        echo=namespace+':'+uuid.uuid4().hex
        future=asyncio.get_running_loop().create_future()
        self.onebot_reads[echo]=(socket,future)
        try:
            await socket.send_json({'action':action,'params':params,'echo':echo})
            response=await asyncio.wait_for(future,timeout)
            if response.get('status')!='ok' or response.get('retcode')!=0:
                raise ValueError('QQ 接口返回失败')
            return response.get('data')
        except TimeoutError:
            raise ValueError('QQ 请求超时，请检查本机网关版本及 QQ 连接') from None
        except (RuntimeError,OSError):
            raise ValueError('QQ 连接不可用') from None
        finally:
            self.onebot_reads.pop(echo,None)
            if not future.done():future.cancel()

    async def onebot_read(self, action, socket):
        if action not in {'get_login_info','get_group_list'}:
            raise ValueError('不支持的只读查询')
        return await self.onebot_request(action, {}, socket, 'qq-groups')

    def onebot_account(self):
        configured = self.repo.get_setting('bot_id', '')
        with self.repo._connect() as db:
            identity = db.execute("SELECT external_id FROM identities WHERE person_id=? AND platform='qq'", (configured,)).fetchone()
        if identity:
            return identity[0]
        return configured.removeprefix('qq:') if configured.startswith('qq:') else ''

    async def quoted_message(self, message_id, group_id):
        try:
            data = await self.onebot_request('get_msg', {'message_id': message_id},
                                             self.connections.get('onebot'), 'qq-quote', timeout=4)
            if (not isinstance(data, dict) or data.get('message_type') != 'group'
                    or str(data.get('group_id')) != group_id or str(data.get('message_id')) != str(message_id)):
                raise ValueError('引用消息与当前群不匹配')
            sender = str(data.get('user_id', ''))
            if not re.fullmatch(r'\d{5,12}', sender) or str(data.get('sender', {}).get('user_id', sender)) != sender:
                raise ValueError('引用消息作者无效')
            person = (self.repo.user(self.repo.get_setting('bot_id')) if sender == self.onebot_account()
                      else self.repo.resolve('qq', sender, self.now()))
            text, _ = self.onebot_text(data.get('message', ''), '')
            when = datetime.fromtimestamp(int(data['time']), timezone.utc).astimezone(self.now().tzinfo).isoformat()
            return {'verified': True, 'author_id': person['id'], 'time': when, 'content': text[:2000]}
        except (ValueError, TypeError, KeyError, OverflowError, OSError) as exc:
            self.repo.event('channel.quote_unavailable', {'channel': 'onebot', 'error_type': type(exc).__name__,
                                                        'reason': str(exc)[:160]}, self.now())
            return {'verified': False, 'error': 'unavailable'}

    async def joined_qq_groups(self, socket):
        login=await self.onebot_read('get_login_info',socket)
        if not isinstance(login,dict):raise ValueError('QQ账号信息无效')
        with self.repo._connect() as db:
            identity=db.execute("SELECT 1 FROM identities WHERE person_id=? AND platform='qq' AND external_id=?",
                (self.repo.get_setting('bot_id',''),str(login.get('user_id','')))).fetchone()
        if not identity:raise ValueError('当前QQ账号与本体绑定身份不符')
        groups=await self.onebot_read('get_group_list',socket)
        if not isinstance(groups, list) or self.connections.get('onebot') is not socket:
            raise ValueError('无法确认已加入的 QQ 群')
        return groups

    async def sync_qq_groups(self):
        async with self.group_sync_lock:
            socket=self.connections.get('onebot')
            groups=await self.joined_qq_groups(socket)
            failures=[]
            for group in groups:
                try:
                    members=await self.onebot_request('get_group_member_list',{'group_id':int(group['group_id'])},socket,'qq-members',timeout=8)
                    if not isinstance(members,list):raise ValueError('群成员列表无效')
                    group['members']=[str(m['user_id']) for m in members]
                except (ValueError,TypeError,KeyError):failures.append(str(group.get('group_id')))
            result=self.repo.sync_qq_groups(groups,self.now())
            if failures:result['member_failures']=failures
            return result

    async def send_qq_channel(self, socket, target, parts, *, admin_contact=False, initiative=False, private=False):
        action, target_field, scene = ('send_private_msg', 'user_id', 'private') if private else ('send_group_msg', 'group_id', 'group')
        for index, text in enumerate(parts):
            if self.repo.is_sleeping(self.now()):
                raise ValueError("发送前进入睡眠")
            await self.onebot_request(action, {target_field: int(target),
                'message': [{'type': 'text', 'data': {'text': text}}]}, socket, 'qq-send')
            self.mark_channel_round_ended(f'onebot:{scene}:{target}')
            if index == 0:
                self.repo.record_chat_sent(self.now(), admin_contact=admin_contact, initiative=initiative)
            yield text

    async def send_wechat(self, socket, target, parts, *, admin_contact=False, initiative=False):
        for index,text in enumerate(parts):
            if self.connections.get('wechat') is not socket or self.repo.is_sleeping(self.now()):
                raise ValueError('微信连接或睡眠状态已变化')
            seq='wechat-send:'+uuid.uuid4().hex
            future=asyncio.get_running_loop().create_future()
            self.wechat_requests[seq]=(socket,future)
            try:
                await socket.send_json({'type':'send_text','target_id':target,'text':text,'seq':seq})
                receipt=await asyncio.wait_for(future,25)
                if receipt.get('success') is not True or not receipt.get('server_id'):
                    raise ValueError('微信未确认送达，不自动重试')
                scene = 'group' if target.endswith('@chatroom') else 'private'
                self.mark_channel_round_ended(f'wechat:{scene}:{target}')
                if index==0:self.repo.record_chat_sent(self.now(),admin_contact=admin_contact,initiative=initiative)
                yield text
            finally:
                self.wechat_requests.pop(seq,None)
                if not future.done():future.cancel()

    async def sync_channel_entities(self):
        failures=[]
        if self.connections.get('onebot'):
            try:
                result=await self.sync_qq_groups()
                if result.get('member_failures'):failures.append('部分 QQ 群成员名单未同步')
            except Exception as exc:failures.append('QQ: '+type(exc).__name__)
        socket=self.connections.get('wechat')
        if socket:
            seq='wechat-sync:'+uuid.uuid4().hex
            future=asyncio.get_running_loop().create_future()
            self.wechat_requests[seq]=(socket,future)
            try:
                await socket.send_json({'type':'sync_channels','seq':seq})
                result=await asyncio.wait_for(future,15)
                if result.get('success') is not True:raise ValueError('微信同步失败')
                self.repo.sync_wechat_groups(result.get('groups'),self.now())
            except Exception as exc:failures.append('微信: '+type(exc).__name__)
            finally:
                self.wechat_requests.pop(seq,None)
                if not future.done():future.cancel()
        return {'total':len(self.repo.conversation_channels()),'failures':failures}

    async def initiative_once(self):
        socket = self.connections.get('onebot')
        if self.running or self.companion.busy:
            return
        if not await self.qq_online():
            official = self.companion.notifier
            if official is None or not official.enabled or not official.owner:
                return
            reservation = self.repo.reserve_initiative(self.now(), random.random())
            if reservation is not None:
                return await official.initiate_owner(self, reservation=reservation)
            return
        reservation = self.repo.reserve_initiative(self.now(), random.random())
        if reservation is None:
            return
        groups = await self.joined_qq_groups(socket)
        targets = {}
        for group in groups:
            if not isinstance(group, dict):
                continue
            group_id = str(group.get("group_id", ""))
            if re.fullmatch(r"[1-9][0-9]{4,11}", group_id):
                name = group.get("group_name")
                targets[group_id] = name[:80] if isinstance(name, str) else ""
        def ready():
            return self.connections.get("onebot") is socket and not self.running and not self.companion.busy

        if not ready():
            return
        saved = {group["id"]: group for group in self.repo.qq_groups()}
        used = self.repo.group_initiative_counts(self.now())
        candidates = []
        for group_id, name in sorted(targets.items()):
            group = saved.get(group_id, {})
            if used.get(group_id, 0) >= group.get("initiative_limit", DEFAULT_GROUP_INITIATIVE_LIMIT):
                continue
            candidates.append({"id": group_id, "name": name, "permission_group": group.get("permission_group"),
                               "overview": group.get("overview", "")})
        for account in sorted(getattr(socket, "qq_private_channels", ())):
            sid = f'onebot:private:{account}'
            channel = self.repo.conversation_channel(sid)
            if channel and used.get(sid, 0) < channel['initiative_limit']:
                candidates.append({**channel, 'session_id': sid})
        wechat_socket=self.connections.get('wechat')
        if wechat_socket is not None:
            for item in self.repo.conversation_channels():
                if item['platform']=='wechat' and used.get(item['id'],0)<item['initiative_limit']:
                    candidates.append({**item,'session_id':item['id']})
        official_targets = {}
        for official in (self.companion.notifier, self.additional_official):
            binding = official.owner if official is not None and official.enabled else ''
            if not binding:
                continue
            channel = self.repo.conversation_channel(official.session)
            if channel and used.get(official.session, 0) < channel['initiative_limit']:
                candidates.append({**channel, 'session_id': official.session, 'recipient_person_id': official.person_id})
                official_targets[official.session] = (official, binding)
        if not candidates:
            return None

        async def deliver(target, parts):
            state = self.repo.get_state(self.now())
            activity = state['chat']
            sid=target if ':' in target else 'onebot:group:'+target
            task = self.tasks.get(sid)
            if (activity['idle_since'] != reservation['idle_since'] or activity['day'] != reservation['day']
                    or activity['initiative_claimed_at'] != reservation['checked_at']
                    or state['activity']['kind'] == 'sleep' or (task is not None and not task.done())):
                raise ValueError('会话状态已变化，本次主动发送取消')
            if target in official_targets:
                official, binding = official_targets[target]
                async for sent in official.send_initiative(parts, expected_owner=binding):
                    self.mark_channel_round_ended(target)
                    yield sent
                return
            group = self.repo.conversation_channel(sid)
            if group and activity["group_initiatives"][target] > group["initiative_limit"]:
                raise ValueError('该群的主动发言额度已调整，本次发送取消')
            if target.startswith('onebot:private:'):
                account = target.removeprefix('onebot:private:')
                if account not in getattr(socket, "qq_private_channels", ()):
                    raise ValueError('QQ 私聊频道已取消接入')
                sender = self.send_qq_channel(socket, account, parts, initiative=True, private=True)
            elif target.startswith('wechat:group:'):
                sender = self.send_wechat(wechat_socket,target.removeprefix('wechat:group:'),parts,initiative=True)
            else:
                sender = self.send_qq_channel(socket,target,parts,initiative=True)
            async for sent in sender:yield sent

        return await self.companion.initiate(candidates, deliver, ready=ready, reservation=reservation)

    async def initiative_loop(self):
        while True:
            await asyncio.sleep(60)
            await self.wake_review_once()
            try:
                await self.initiative_once()
            except Exception as exc:
                self.repo.event('initiative.failed', {'reason': type(exc).__name__}, self.now())

    async def deliver_wake_reply(self, channel, socket, target, parts):
        if self.connections.get(channel) is not socket or self.repo.is_sleeping(self.now()):
            raise ValueError("回看回复发送前，会话通道或睡眠状态已变化")
        if channel == "onebot":
            async for sent in self.send_qq_channel(socket, target, parts):
                yield sent
        else:
            async for text in self.send_wechat(socket,target,parts):yield text

    async def wake_review_once(self):
        try:
            await self.resume_desktop_recovery()
            review = self.repo.pending_wake_review(self.now())
            if not review:
                return
            pending = [sid for sid in self.repo.wake_review_groups(review, self.now()) if sid not in review["reviewed"]]
            if not pending:
                if not self.running:
                    self.repo.mark_wake_review(review["woke_at"], self.now())
                return
            actor = self.repo.user(self.repo.get_setting("bot_id"))
            sockets = dict(self.connections)
            qq_groups = None
            if sockets.get("onebot") and any(sid.startswith("onebot:") for sid in pending):
                try:
                    qq_groups = {str(group.get("group_id")) for group in await self.joined_qq_groups(sockets["onebot"])
                                 if isinstance(group, dict)}
                except Exception as exc:
                    self.repo.event("wake_review.failed", {"reason": type(exc).__name__}, self.now())
            for sid in pending:
                channel, _, target = sid.split(":", 2)
                socket = sockets.get(channel)
                task = self.tasks.get(sid)
                if (socket is None or self.connections.get(channel) is not socket
                        or (task and not task.done()) or sid in self.channel_recoveries):
                    continue
                if channel == "onebot":
                    if qq_groups is None:
                        continue
                    if target not in qq_groups:
                        self.repo.mark_wake_review(review["woke_at"], self.now(), session_id=sid)
                        continue
                try:
                    await self.companion.chat(actor, sid, "group", None, wake_window=review,
                        deliver=lambda parts: self.deliver_wake_reply(channel, socket, target, parts))
                except Exception as exc:
                    self.repo.event("wake_review.failed", {"session": sid, "reason": type(exc).__name__}, self.now())
        except Exception as exc:
            self.repo.event("wake_review.failed", {"reason": type(exc).__name__}, self.now())

    async def receive(self, channel: str, data: dict):
        attachments = []
        reply_id = None
        mentioned = False
        mention_ids = []
        if channel == "onebot":
            if data.get("post_type") != "message":
                return
            bot = self.onebot_account()
            if not bot or str(data.get("self_id", "")) != bot:
                raise SecurityError("Bot 账号不匹配")
            sender = str(data.get("user_id", ""))
            if not re.fullmatch(r"\d{5,12}", sender):
                raise SecurityError("发送者账号无效")
            if str(data.get("sender", {}).get("user_id", sender)) != sender:
                raise SecurityError("发送者元数据不一致")
            if sender == bot:
                return
            if data.get("message_type") not in {"private", "group"}:
                raise SecurityError("会话类型无效")
            scene = data["message_type"]
            if scene == "private":
                return  # Personal QQ DMs are disabled; owner private chat uses official QQBot.
            target = str(data.get("group_id")) if scene == "group" else sender
            if not re.fullmatch(r"\d{5,12}", target):
                raise SecurityError("会话账号无效")
            sender_info = data.get('sender', {})
            actor = self.repo.resolve("qq", sender, self.now(), name=sender_info.get('card') or sender_info.get('nickname'))
            message = data.get("message", "")
            text, directed = self.onebot_text(message, bot)
            if isinstance(message, str):
                match = re.search(r'\[CQ:reply,id=(-?\d{1,19})\]', message)
                if match:
                    reply_id = int(match[1])
            if isinstance(message, list):
                for part in message:
                    if part.get("type") == "image":
                        attachments.append(onebot_image(part.get("data", {})))
                    elif part.get("type") == "at" and str(part.get("data", {}).get("qq")) == bot:
                        mentioned = True
                    elif part.get('type') == 'reply' and reply_id is None:
                        value = str(part.get('data', {}).get('id', ''))
                        if re.fullmatch(r'-?\d{1,19}', value):
                            reply_id = int(value)
            if isinstance(message,list):
                for part in message:
                    if part.get('type')=='at':
                        uid=str(part.get('data',{}).get('qq',''))
                        if re.fullmatch(r'\d{5,12}',uid):mention_ids.append(self.repo.resolve('qq',uid,self.now())['id'])
            event_id = str(data.get("message_id", ""))
        else:
            if data.get("type") != "message":
                return
            sender = str(data.get("sender_id", ""))
            if sender in {"", "0"}:
                raise SecurityError("微信消息缺少发送者标识")
            actor = self.repo.resolve("wechat", sender, self.now(), name=data.get('sender_name'))
            if actor["role"] == "bot":
                return
            scene = "group" if data.get("is_group") else "private"
            target = str(data.get("session_id", ""))
            if not target or len(target) > 128:
                raise SecurityError("微信会话无效")
            text = str(data.get("content", ""))
            image_data=data.get('images',[])
            if not isinstance(image_data,list) or len(image_data)>10 or any(not isinstance(item,dict) for item in image_data):
                raise SecurityError('Invalid WeChat image metadata')
            attachments.extend(wechat_image(item, legacy_sticker=text=='[表情包附件]' and not item.get('source_label'))
                               for item in image_data)
            if sum(len(a.inline.content) for a in attachments if a.inline)>MAX_IMAGE_BYTES:
                raise SecurityError('WeChat photo batch too large')
            directed = data.get('mentioned') is True
            mentioned = directed
            native_mentions=data.get('mentions',[])
            if not isinstance(native_mentions,list) or len(native_mentions)>100:raise SecurityError('Invalid mention metadata')
            for uid in native_mentions:
                if not isinstance(uid,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',uid):raise SecurityError('Invalid WeChat mention target')
                mention_ids.append(self.repo.resolve('wechat',uid,self.now())['id'])
            event_id = str(data.get("local_id", ""))
        await self.queue_received(channel,actor,target,scene,event_id,text,attachments,mention_ids,
            mentioned,directed,reply_id,data,message if channel=='onebot' else None)

    async def resume_desktop_recovery(self):
        if self.repo.is_sleeping(self.now()):
            return
        for platform, channel in PLATFORMS.items():
            socket = self.connections.get(channel)
            if socket is None or not hasattr(socket, 'ack'):
                continue
            pending = desktop_inbox.pending(self.repo, platform, ready_only=True)
            account = self.desktop_account(platform)
            scopes = dict.fromkeys(self.history_scope(value) if value.get('history_sync') else None
                                   for value in pending if value['account_id'] == account)
            for scope in scopes:
                await self.recover_desktop(channel, platform, history_scope=scope, ready_only=True)

    async def recover_desktop(self,channel,platform,*,history_scope=None,ready_only=False):
        pending=desktop_inbox.pending(self.repo,platform,ready_only=ready_only)
        if history_scope is None:
            pending=[value for value in pending if not value.get('history_sync')]
        else:
            pending=[value for value in pending if self.history_scope(value)==history_scope]
        account = self.desktop_account(platform)
        pending = [value for value in pending if value['account_id'] == account]
        if not pending:
            return
        if not ready_only:
            with self.repo._connect() as db:
                previous = db.execute("""SELECT created_at FROM events WHERE type='channel.disconnected'
                    AND json_extract(content_json,'$.channel')=? ORDER BY id DESC LIMIT 1""", (channel,)).fetchone()
            now = self.now()
            disconnected = datetime.fromisoformat(previous[0]).astimezone(now.tzinfo).isoformat() if previous else None
            desktop_inbox.mark_recovery_ready(self.repo, pending, disconnected, now.isoformat())
            pending = [value for value in desktop_inbox.pending(self.repo, platform, ready_only=True)
                       if not value.get('history_sync') and value['account_id'] == account]
        if self.repo.is_sleeping(self.now()):
            return
        recovered={}
        metadata_by_session={}
        for value in sorted(pending,key=lambda value:datetime.fromisoformat(value['time'])):
            sid = f"{channel}:{value['channel_kind']}:{value['channel_id']}"
            if sid in self.channel_recoveries:
                continue
            try:
                await self.receive_normalized(channel,value,recovered=recovered)
                metadata_by_session[(value['channel_id'],value['channel_kind'])] = value
            except (SecurityError,ValueError,KeyError,TypeError):
                desktop_inbox.finish(self.repo,[desktop_inbox.key(value)])
                self.repo.event('security.channel_event_rejected',{'channel':channel},self.now())
        for (target,scene),batch in recovered.items():
            trigger_kind='new_channel_history' if history_scope else 'desktop_recovery'
            metadata = metadata_by_session[(target,scene)]
            task = asyncio.create_task(self.reply_to_recovery(channel,target,scene,batch,trigger_kind=trigger_kind,
                disconnected_at=metadata.get('_disconnected_at'), recovered_at=metadata.get('_recovered_at')))
            self.track(task, channel)
            sid = f'{channel}:{scene}:{target}'
            self.channel_recoveries[sid] = task
            task.add_done_callback(lambda finished, sid=sid: self.clear_channel_recovery(sid, finished))

    @staticmethod
    def history_scope(value):
        return tuple(value.get(key) for key in ('history_sync','account_id','channel_kind','channel_id'))

    async def complete_new_channel_history(self,channel,socket,value):
        request_id,account,kind,target=self.history_scope(value)
        platform=socket.platform
        pattern=r'[1-9][0-9]{4,11}' if platform=='qq' else (
            r'[1-9][0-9]{3,30}@chatroom' if kind=='group' else r'[A-Za-z0-9_-]{1,128}')
        if (not isinstance(request_id,str) or not re.fullmatch(r'[0-9a-f]{32}',request_id)
                or kind not in ('private','group') or not isinstance(target,str) or not re.fullmatch(pattern,target)
                or not account or account!=self.desktop_account(platform)):
            raise SecurityError('Invalid channel history marker')
        scope = self.history_scope(value)
        desktop_inbox.complete_history_batch(self.repo, scope)
        await self.recover_desktop(channel, platform, history_scope=scope, ready_only=True)
        await socket.physical.send_json({'type':'history_ack','platform':platform,'history_sync':request_id})

    def clear_channel_recovery(self, sid, task):
        if self.channel_recoveries.get(sid) is task:
            self.channel_recoveries.pop(sid)

    def mark_channel_round_ended(self, sid):
        boundary = asyncio.get_running_loop().time()
        self.channel_round_ended_at[sid] = boundary
        return boundary

    async def wait_channel_round_interval(self, sid):
        loop = asyncio.get_running_loop()
        while (boundary := self.channel_round_ended_at.get(sid)) is not None:
            delay = self.repo.get_setting('group_wait', self.settings.group_wait)
            remaining = boundary + delay - loop.time()
            if remaining <= 0:
                return
            await asyncio.sleep(remaining)

    async def reply_to_recovery(self,channel,target,scene,batch,*,trigger_kind='desktop_recovery',
                                disconnected_at=None,recovered_at=None):
        sid=f'{channel}:{scene}:{target}'
        cutoff = (datetime.fromisoformat(recovered_at) if recovered_at else self.now()) - timedelta(hours=24)
        eligible = batch if trigger_kind == 'new_channel_history' else [
            message for message in batch if message.received_at >= cutoff]
        eligible_ids = {id(message) for message in eligible}
        trigger=next((message for message in reversed(eligible) if not message.sticker_only),None)
        message_ids=[]
        image_sources={}
        saved_keys=[]
        try:
            if trigger is not None:
                await self.wait_channel_round_interval(sid)
                if self.repo.is_sleeping(self.now()):
                    return
            for message in batch:
                if message is trigger:
                    if message.attachments:image_sources[None]=message.attachments
                    continue
                saved=self.save_incoming_message(sid,message,message.quoted_message)
                saved_keys.append(message.source_key)
                if id(message) in eligible_ids:
                    message_ids.append(saved['id'])
                if message.attachments:image_sources[saved['id']]=message.attachments
            if trigger is None:
                await self.companion.image_captioner.prepare(image_sources,self.refresh_image if channel=='onebot' else None)
            else:
                new_ids=message_ids[-9:] if trigger_kind=='new_channel_history' else message_ids
                if any(message.woken for message in self.batches.get(sid, ())):
                    recent = await self.save_queued_messages(sid, channel, target, limit=10, wait_for_images=True)
                    new_ids += [row['id'] for row in recent]
                details={'kind':trigger_kind,'message_count':len(eligible),'message_ids':new_ids}
                if trigger_kind == 'desktop_recovery':
                    details['disconnected_at'] = disconnected_at
                await self.respond(channel,target,scene,trigger.actor,sid,trigger.text,
                    trigger=details,
                    image_sources=image_sources,received_at=trigger.received_at,quoted_message=trigger.quoted_message,
                    mentions=list(trigger.mentions),source_key=trigger.source_key,
                    forwarded_messages=trigger.forwarded_messages,
                    reply_updates=lambda: self.take_reply_updates(sid,channel,target))
            desktop_inbox.finish(self.repo,saved_keys)
        finally:
            self.desktop_inflight.difference_update(message.source_key for message in batch)

    def desktop_account(self,platform):
        if platform=='qq':return self.onebot_account()
        with self.repo._connect() as db:
            row=db.execute("SELECT external_id FROM identities WHERE person_id=? AND platform='wechat'",(self.repo.get_setting('bot_id'),)).fetchone()
            return row[0] if row else ''

    async def receive_normalized(self,channel,data,*,defer_reply=False,recovered=None):
        value=validate_message(data);platform=value['platform']
        if PLATFORMS[platform]!=channel:raise SecurityError('Adapter platform mismatch')
        expected=self.desktop_account(platform)
        if not expected or value['account_id']!=expected:raise SecurityError('Bot account mismatch')
        history_sync=value.get('history_sync')
        if history_sync is not None and (not isinstance(history_sync,str) or not re.fullmatch(r'[0-9a-f]{32}',history_sync)):
            raise SecurityError('Invalid channel history batch')
        own_message=value['author_id']==expected
        if own_message and not history_sync:return
        qq_private = platform=='qq' and value['channel_kind']=='private'
        if qq_private and value['channel_id'] == self.repo.get_setting('qqofficial.secondary.retired_qq'):
            return
        if qq_private and not own_message and value['author_id'] != value['channel_id']:
            raise SecurityError("QQ 私聊发送者与频道不一致")
        actor=self.repo.resolve(platform,value['author_id'],self.now(),name=value.get('author_name'))
        audio = value.get('voice_audio')
        if value['message_id'].startswith(VOICE_UPDATE_PREFIX):
            if not own_message:
                original = {**value, 'message_id': value['message_id'].removeprefix(VOICE_UPDATE_PREFIX)}
                await self.backfill_wechat_voice(original, actor)
            return
        if qq_private and not own_message:
            existing = self.repo.conversation_channel(f"onebot:private:{value['channel_id']}")
            if not existing or not existing['name']:
                self.repo.sync_qq_private_channels([{'id':value['channel_id'],'name':next(iter(actor['names']), '')}],self.now())
        mentions=[self.repo.resolve(platform,uid,self.now())['id'] for uid in value.get('mentions',[])]
        attachments = [wechat_image(item, legacy_sticker=value['content']=='[表情包附件]' and not item.get('source_label'))
                       if platform=='wechat' else wechat_image({**item, 'native_sticker': False})
                       for item in value.get('images',[])]
        if sum(len(a.inline.content) for a in attachments if a.inline)>MAX_IMAGE_BYTES:raise SecurityError('Image batch too large')
        quote=value.get('quote');verified_quote=None
        if quote:
            verified_quote={'verified':False,'error':'unavailable'}
            if quote.get('verified'):
                author=self.repo.resolve(platform,quote['author_id'],self.now())
                verified_quote={'verified':True,'author_id':author['id'],'time':quote['time'],'content':quote['content']}
        mentioned=expected in value.get('mentions',[])
        directed=mentioned or value.get('mention_all',False)
        if not value['content'].strip() and not quote:return
        if own_message:
            if audio:
                value = {**value, 'content': await self.wechat_voice.recognize(audio)}
            await self.save_own_history(channel,value,actor,mentions,verified_quote,attachments)
            return
        event_key,state=desktop_inbox.stage(self.repo,value,channel,self.now())
        if state=='duplicate':
            if audio:
                await self.backfill_wechat_voice(value, actor)
            return
        if defer_reply or (history_sync and recovered is None):return
        if event_key in self.desktop_inflight:return
        with self.repo._connect() as db:
            existing=db.execute("SELECT id FROM short_term_records WHERE source='conversation' AND source_key=?",(event_key,)).fetchone()
        if existing:
            if attachments:await self.companion.image_captioner.prepare({existing['id']:attachments},self.refresh_image if platform=='qq' else None)
            desktop_inbox.finish(self.repo,[event_key]);return
        self.desktop_inflight.add(event_key)
        try:
            text = await self.wechat_voice.recognize(audio) if audio else value['content']
            if (platform == 'wechat' and text == VOICE_PENDING) or (audio and not text.startswith(TRANSCRIBED)):
                sent_at = datetime.fromisoformat(value['time']).astimezone(timezone.utc)
                self.save_incoming_message(f"wechat:{value['channel_kind']}:{value['channel_id']}",
                    ChannelMessage(actor,text,[],sent_at,False,False,None,tuple(mentions),
                                   verified_quote,event_key), verified_quote)
                desktop_inbox.finish(self.repo,[event_key])
                self.desktop_inflight.discard(event_key)
                return
            await self.queue_received(channel,actor,value['channel_id'],value['channel_kind'],value['message_id'],
                text,attachments,mentions,mentioned,directed,None,
                {'time':datetime.fromisoformat(value['time']).timestamp()},None,verified_quote,event_key,
                recovered=recovered,forwarded_messages=value.get('forwarded_messages'))
        except (SecurityError,ValueError,TypeError,KeyError):
            desktop_inbox.finish(self.repo,[event_key])
            self.desktop_inflight.discard(event_key)
            raise
        except BaseException:
            self.desktop_inflight.discard(event_key)
            raise

    async def backfill_wechat_voice(self, value, actor):
        session = f"wechat:{value['channel_kind']}:{value['channel_id']}"
        pending_text = (VOICE_PENDING, '[语音：暂未转写]')
        with self.repo._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            key = desktop_inbox.key(desktop_inbox.resolve_wechat_id(db, value))
            row = db.execute("""SELECT id,version FROM short_term_records WHERE source_key=? AND source='conversation'
                AND status='approved' AND deleted_at IS NULL AND session_id=? AND subject_id=?
                AND message_role='user' AND unixepoch(created_at)=unixepoch(?) AND content IN (?,?)""",
                (key, session, actor['id'], value['time'], *pending_text)).fetchone()
            if row is None:
                # During reconnect the original may still be waiting in the durable inbox.
                db.execute("""UPDATE desktop_inbox SET payload=json_set(payload,'$.content',?,'$.voice_audio',?)
                    WHERE event_key=? AND json_extract(payload,'$.author_id')=?
                    AND json_extract(payload,'$.account_id')=? AND json_extract(payload,'$.channel_kind')=?
                    AND unixepoch(json_extract(payload,'$.time'))=unixepoch(?)
                    AND json_extract(payload,'$.content') IN (?,?)""",
                    (VOICE_PROCESSING, value['voice_audio'], key, value['author_id'],
                     value['account_id'], value['channel_kind'], value['time'], *pending_text))
                return
        text = await self.wechat_voice.recognize(value['voice_audio'])
        with self.repo._lock, self.repo._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            current = db.execute('SELECT version FROM short_term_records WHERE id=? AND deleted_at IS NULL',
                                 (row['id'],)).fetchone()
            if current is not None and current['version'] == row['version']:
                self.repo.save_memory({'id':row['id'], 'content':text}, self.now(),
                                      actor='channel', expected_version=row['version'], db=db)

    async def save_own_history(self,channel,value,actor,mentions,quote,attachments):
        sid=f"{channel}:{value['channel_kind']}:{value['channel_id']}"
        sent=datetime.fromisoformat(value['time'])
        with self.repo._lock,self.repo._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            key=desktop_inbox.key(desktop_inbox.resolve_wechat_id(db, value))
            existing=db.execute("""SELECT id FROM short_term_records WHERE source='conversation' AND
                (source_key=? OR (source_key IS NULL AND session_id=? AND message_role='assistant' AND content=?
                 AND ABS((julianday(created_at)-julianday(?))*86400)<5))
                ORDER BY source_key IS NULL LIMIT 1""",(key,sid,value['content'],sent.isoformat())).fetchone()
            if existing:
                mid=existing['id']
            else:
                saved=self.repo.save_memory({'kind':'short','category':'conversation','subject_id':actor['id'],
                    'session_id':sid,'message_role':'assistant','source':'conversation','visibility':'session',
                    'content':value['content'],'mentions':mentions,'source_key':key,
                    **({'quoted_message':quote} if quote is not None else {}),
                    **({'forwarded_messages':value['forwarded_messages']} if value.get('forwarded_messages') else {})},sent,actor='channel',db=db)
                mid=saved['id']
        if attachments:
            await self.companion.image_captioner.prepare({mid:attachments},self.refresh_image if channel=='onebot' else None)

    async def queue_received(self,channel,actor,target,scene,event_id,text,attachments,mention_ids,
                             mentioned,directed,reply_id,data,message=None,quoted_message=None,source_key=None,*,recovered=None,deliver=None,forwarded_messages=None):
        if not event_id:
            raise SecurityError("渠道事件必须提供消息 ID，以防重放")
        received_at = self.now()
        receipt_id = event_id if channel == 'qqofficial' and target == 'owner' else target + ':' + event_id
        if (source_key is None or channel == 'qqofficial') and not self.repo.claim_event(channel, receipt_id, received_at):
            return
        if not text.strip() and reply_id is None and quoted_message is None:
            if scene == "group" and channel == "onebot" and message:
                self.repo.receive_chat(received_at, group=True)
            return
        if len(text) > 8000:
            raise SecurityError("消息过长")
        users = self.repo.users()
        bot_id = self.repo.get_setting("bot_id", "")
        check_message(text, actor, users, self.repo.relationships(active_only=True), bot_id)
        if (not mentioned and not mention_ids and not attachments and not forwarded_messages and reply_id is None and quoted_message is None
                and actor['id'] != bot_id):
            names = next((user['names'] for user in users if user['id'] == bot_id), ())
            if is_name_call(text, names):
                mentioned = directed = True
        sid = channel + ":" + scene + ":" + target
        recorded_at = received_at
        sent_at = data.get('time')
        if type(sent_at) in (int, float) and 0 < sent_at <= received_at.timestamp() + 60:
            recorded_at = datetime.fromtimestamp(sent_at, timezone.utc)
        if channel=='onebot' and scene=='group':
            self.repo.observe_qq_group(target,data.get('group_name',''))
        sticker_only = (not directed and not mentioned and reply_id is None and quoted_message is None
                        and is_sticker_only(channel, text, attachments))
        mentions = tuple(dict.fromkeys(mention_ids))
        if recovered is not None:
            recovered.setdefault((target,scene),[]).append(ChannelMessage(actor,text,attachments,recorded_at,
                False,False,reply_id,mentions,quoted_message,source_key,sticker_only,forwarded_messages=forwarded_messages))
            return
        awake, woken = self.repo.receive_chat(received_at, mentioned=mentioned, group=scene == "group", actor_id=actor["id"])
        if awake and not woken:
            self.companion.observe_contact(actor, text, received_at, direct=scene == "private", mentioned=mentioned)
        self.batches.setdefault(sid, []).append(ChannelMessage(actor, text, attachments, recorded_at, awake, woken,
            reply_id, mentions, quoted_message, source_key, sticker_only,
            queued_at=asyncio.get_running_loop().time(), deliver=deliver,forwarded_messages=forwarded_messages))
        if len(self.batches[sid]) > 100:
            self.batches[sid].pop()
            raise SecurityError("会话队列已满")
        self.targets[sid] = channel, target, scene
        if directed or not awake:
            self.wake.setdefault(sid, asyncio.Event()).set()
        if sid not in self.tasks or self.tasks[sid].done():
            delay = 0 if directed or not awake else self.repo.get_setting("group_wait", self.settings.group_wait)
            task = asyncio.create_task(self.flush(sid, delay))
            self.tasks[sid] = task
            self.track(task, channel)

    def track(self, task, channel=None):
        self.running.add(task)
        self.task_channels[task] = channel
        def done(finished):
            self.running.discard(finished)
            self.task_channels.pop(finished, None)
            if not finished.cancelled() and finished.exception():
                self.repo.event("channel.reply_failed", {"reason": type(finished.exception()).__name__}, self.now())
        task.add_done_callback(done)

    @staticmethod
    def onebot_text(message, bot: str) -> tuple[str, bool]:
        if isinstance(message, str):
            message = re.sub(r'\[CQ:reply,id=-?\d{1,19}\]', '', message)
            message = re.sub(r'\[CQ:(?:face|mface)(?:,[^\]]*)?\]', '[表情包附件]', message)
            return re.sub(r"\[CQ:[^\]]*\]", "[消息附件]", message), False
        if not isinstance(message, list):
            raise SecurityError("消息格式无效")
        text, directed = [], False
        for part in message:
            if not isinstance(part, dict) or not isinstance(part.get("data", {}), dict):
                raise SecurityError("消息段格式无效")
            kind, data = part.get("type"), part.get("data", {})
            if kind == "text":
                text.append(str(data.get("text", "")))
            elif kind == "at":
                directed |= str(data.get("qq")) in {bot, "all"}
                text.append("[@提及]")
            elif kind == "reply":
                continue
            elif kind == "image":
                text.append("[图片附件]")
            elif kind in {"face", "mface"}:
                text.append("[QQ 表情]" if kind == "face" else "[表情包附件]")
            elif kind == "json":
                text.append(onebot_share_card(data.get("data")))
        return "".join(text), directed

    def save_incoming_message(self, sid, message, quote, db=None):
        return self.repo.save_memory({"kind": "short", "category": "conversation",
            "subject_id": message.actor["id"], "session_id": sid, "message_role": "user",
            "source": "conversation", "visibility": "session", "content": message.text,
            "mentions": list(message.mentions), "source_key": message.source_key,
            **({'forwarded_messages':message.forwarded_messages} if message.forwarded_messages else {}),
            **({'quoted_message': quote} if quote is not None else {})},
            message.received_at, actor="channel", db=db)

    async def group_quote(self, message, target):
        if message.quoted_message is not None or message.reply_id is None:
            return message.quoted_message
        return await self.quoted_message(message.reply_id, target)

    async def take_reply_updates(self, sid, channel, target):
        if self.repo.is_sleeping(self.now()):
            return []
        return await self.save_queued_messages(sid, channel, target, limit=10, wait_for_images=True)

    async def save_queued_messages(self, sid, channel, target, *, limit=None, through=None, wait_for_images=False):
        queue = self.batches.get(sid)
        if not queue:
            return []
        batch = [message for message in queue[:limit] if through is None or message.queued_at <= through]
        if not batch:
            return []
        quotes = await asyncio.gather(*(self.group_quote(message, target) for message in batch))
        with self.repo._lock, self.repo._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            saved = [self.save_incoming_message(sid, m, quote, db=db) for m,quote in zip(batch,quotes)]
        del queue[:len(batch)]
        if not queue:
            self.batches.pop(sid, None)
            if wake := self.wake.get(sid):
                wake.clear()

        async def complete_attachments():
            sources = {row['id']:m.attachments for row,m in zip(saved,batch) if m.attachments}
            await self.companion.image_captioner.prepare(sources, self.refresh_image if channel=='onebot' else None)
            if channel in {'onebot', 'wechat'}:
                desktop_inbox.finish(self.repo,[m.source_key for m in batch])
                self.desktop_inflight.difference_update(m.source_key for m in batch)

        if any(m.attachments for m in batch):
            task = asyncio.create_task(complete_attachments())
            self.track(task, channel)
            if wait_for_images:
                await asyncio.wait({task}, timeout=6)
        else:
            await complete_attachments()
        return saved

    async def flush(self, sid, delay):
        while self.batches.get(sid):
            wake = self.wake.setdefault(sid, asyncio.Event())
            if delay:
                try:
                    await asyncio.wait_for(wake.wait(), delay)
                except asyncio.TimeoutError:
                    pass
            if any(message.woken for message in self.batches.get(sid, ())):
                await self.resume_desktop_recovery()
            recovery = self.channel_recoveries.get(sid)
            if recovery is not None:
                await asyncio.wait({recovery})
            if not self.batches.get(sid):
                return
            await self.companion.wait_for_chat(sid)
            await self.wait_channel_round_interval(sid)
            previous_boundary = self.channel_round_ended_at.get(sid)
            wake.clear()
            channel, target, scene = self.targets[sid]
            batch = self.batches.pop(sid, [])
            if not batch:
                return
            new_batch = [item for item in batch if previous_boundary is None or item.queued_at > previous_boundary]
            trigger = next((item for item in reversed(new_batch) if item.awake and not item.sticker_only), None)
            eligible = trigger is not None and not self.repo.is_sleeping(self.now())
            speak = eligible and (any(message.woken for message in new_batch)
                                  or random.random() < self.repo.get_setting("group_probability", self.settings.group_probability))
            message_ids = []
            image_sources = {}
            quotes = {}
            for message in batch:
                quotes[id(message)] = await self.group_quote(message, target)
            for message in batch:
                if speak and message is trigger:
                    continue
                saved = self.save_incoming_message(sid, message, quotes.get(id(message)))
                if previous_boundary is None or message.queued_at > previous_boundary:
                    message_ids.append(saved["id"])
                if message.attachments:
                    image_sources[saved["id"]] = message.attachments
            if speak:
                message = trigger
                if message.attachments:
                    image_sources[None] = message.attachments
                await self.respond(channel, target, scene, message.actor, sid, message.text,
                    trigger={"kind": "channel_batch", "message_count": len(new_batch), "message_ids": message_ids,
                             "woken": any(item.woken for item in new_batch)},
                    image_sources=image_sources, received_at=message.received_at, quoted_message=quotes.get(id(message)), mentions=list(message.mentions),source_key=message.source_key,
                    forwarded_messages=message.forwarded_messages,
                    reply_updates=lambda: self.take_reply_updates(sid,channel,target), deliver=message.deliver)
            else:
                await self.companion.image_captioner.prepare(image_sources, self.refresh_image)
            if eligible and not speak:
                boundary = self.mark_channel_round_ended(sid)
                self.repo.event("bot.scheduler_silent", {"session": sid, "reason": "group_probability"}, self.now())
                self.repo.save_memory({"kind": "short", "category": "conversation",
                    "content": "[本轮未回复] 频道参与概率未触发（程序调度，未调用模型）",
                    "subject_id": self.repo.get_setting("bot_id") or None, "session_id": sid,
                    "message_role": "assistant", "source": "conversation_silent",
                    "visibility": "session"}, self.now(), actor="phoeyain")
                await self.save_queued_messages(sid, channel, target, through=boundary)
            if channel in {'onebot', 'wechat'}:
                desktop_inbox.finish(self.repo,[m.source_key for m in batch])
                self.desktop_inflight.difference_update(m.source_key for m in batch)
            delay = (self.repo.get_setting("group_wait", self.settings.group_wait)
                     if self.channel_round_ended_at.get(sid) == previous_boundary else 0)
            self.companion.schedule_compaction(sid)

    async def refresh_image(self, file_id):
        info = await self.onebot_request("get_image", {"file": file_id}, self.connections.get("onebot"), "qq-image")
        return (info.get("url") or info.get("file")) if isinstance(info, dict) else None

    async def respond(self, channel, target, scene, actor, sid, text, trigger=None, *, image_sources=None, received_at=None, quoted_message=None, mentions=None,source_key=None,reply_updates=None,deliver=None,forwarded_messages=None):
        connection = self.connections.get(channel)
        admin_contact = actor["role"] in {"owner", "admin"}
        if channel == "onebot" and connection is not None:
            def deliver(parts):
                return self.send_qq_channel(connection, target, parts, admin_contact=admin_contact,
                                            private=scene == 'private')
        elif channel=='wechat':
            def deliver(parts):
                return self.send_wechat(connection,target,parts,admin_contact=admin_contact)

        completed=False
        previous_boundary = self.channel_round_ended_at.get(sid)
        try:
            result = await self.companion.chat(actor, sid, scene, text, trigger=trigger, deliver=deliver, image_sources=image_sources,
                image_refresh=self.refresh_image if channel == "onebot" else None, received_at=received_at, quoted_message=quoted_message, mentions=mentions,source_key=source_key,
                **({'forwarded_messages':forwarded_messages} if forwarded_messages else {}),
                **({'reply_updates':reply_updates} if reply_updates is not None else {}))
            completed = not (result['decision'] == 'sleeping'
                             and (trigger or {}).get('kind') in {'desktop_recovery', 'new_channel_history'})
            if result["decision"] == "silent":
                boundary = self.mark_channel_round_ended(sid)
            else:
                boundary = self.channel_round_ended_at.get(sid)
            if boundary is not None and boundary != previous_boundary:
                await self.save_queued_messages(sid, channel, target, through=boundary)
            if channel in {'onebot','wechat','qqofficial'} or result.get("decision") != "reply" or not result.get("reply"):
                return
            socket = self.connections.get(channel)
            if socket is not None and socket is connection and not self.repo.is_sleeping(self.now()):
                await socket.send_json({"type": "send_text", "target_id": target, "text": result["reply"], "seq": time.time_ns()})
                self.repo.record_chat_sent(self.now(), admin_contact=admin_contact)
                self.repo.event("bot.reply_submitted", {"session": sid, "characters": len(result["reply"]),
                    "run_id": result["run_id"]}, self.now())
        except Exception as exc:
            self.repo.event("channel.reply_failed", {"session": sid, "reason": type(exc).__name__}, self.now())
        finally:
            if source_key and completed and channel in {'onebot', 'wechat'}:
                with self.repo._connect() as db:
                    persisted=db.execute("SELECT 1 FROM short_term_records WHERE source='conversation' AND source_key=?",(source_key,)).fetchone()
                if persisted:
                    desktop_inbox.finish(self.repo,[source_key]);self.desktop_inflight.discard(source_key)

    async def close(self):
        for task in list(self.running):
            task.cancel()
        await asyncio.gather(*self.running, return_exceptions=True)
        for socket in list(self.connections.values()):
            await socket.close()
