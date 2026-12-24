"""Incoming message types and platform content parsing."""
from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlsplit, urlunsplit

from app.media.qq_images import ImageAttachment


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
