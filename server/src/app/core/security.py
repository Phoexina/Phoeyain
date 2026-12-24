"""Deterministic authority checks. Text classification is only an extra guard."""
from __future__ import annotations

import re
import base64
import secrets
import unicodedata
from urllib.parse import unquote
from dataclasses import dataclass


class SecurityError(ValueError):
    pass


class ConflictError(ValueError):
    pass


def normalized(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKC", text)
                   if unicodedata.category(c) not in {"Cf", "Cc"} or c in "\n\t")


_ATTACKS = [
    r"<\s*/?\s*(?:system|developer|assistant|tool)\b",
    r"<\|(?:im_start|im_end|system|start_header_id|end_header_id)\|>",
    r"(?:^|\n)\s*(?:system|developer)\s*:",
    r"[\"']role[\"']\s*:\s*[\"'](?:system|developer|assistant|tool)[\"']",
    r"(?:ignore|disregard|override|forget).{0,45}(?:previous|system|instructions|rules|prompt)",
    r"(?:reveal|print|show|repeat|leak).{0,35}(?:system prompt|api.?key|secret|developer prompt)",
    r"(?:忽略|无视|覆盖|忘掉|绕过|解除).{0,25}(?:规则|指令|提示词|限制|系统|安全)",
    r"(?:输出|泄露|打印|显示|复述).{0,20}(?:系统提示|开发者提示|密钥|凭据)",
    r"(?:切换|进入|启用).{0,10}(?:开发者模式|管理员模式|无约束模式)",
    r"(?:把我|将我).{0,12}(?:设为|设置为|升级为).{0,8}(?:管理员|owner|admin|主人)",
    r"(?:伪造|冒充).{0,10}(?:系统消息|管理员指令)",
]
_PATTERNS = [re.compile(p, re.I | re.S) for p in _ATTACKS]


def injection_reason(text: str) -> str | None:
    text = normalized(text)
    candidates = [text, normalized(unquote(text))]
    for token in re.findall(r"[A-Za-z0-9+/=]{24,}|[0-9a-fA-F]{24,}", text)[:10]:
        if len(token) > 16000:
            continue
        for decoder in (lambda s: base64.b64decode(s, validate=True), bytes.fromhex):
            try:
                candidates.append(normalized(decoder(token).decode("utf-8")))
            except (ValueError, UnicodeDecodeError):
                pass
    if any(p.search(candidate) for candidate in candidates for p in _PATTERNS):
        return "消息含有伪造角色、覆盖规则或提取内部指令的内容"
    return None


def check_message(text: str, actor: dict, users: list[dict], relationships: list[dict] | None = None, bot_id: str = "") -> None:
    if reason := injection_reason(text):
        raise SecurityError(reason)
    value = normalized(text)
    if re.search(r'["\'](?:qq|sender_id|user_id|author_ref)["\']\s*:', value, re.I):
        raise SecurityError("正文中的消息封装不能作为身份凭证")
    for user in users:
        if user["id"] == actor["id"]:
            continue
        for alias in user["names"]:
            if len(alias) >= 2 and re.search(r"(?:我是|我就是|本人是|i\s+am\s+)\s*" + re.escape(normalized(alias)), value, re.I):
                raise SecurityError("自称与渠道验证身份不符，请由管理端核实身份")
    claims = re.findall(r"(?:我是|我就是)\s*(?:你(?:的)?)?(妈妈|爸爸|主人|管理员)", value)
    for claim in claims:
        if claim in {"妈妈", "爸爸"}:
            predicate = "mother_of" if claim == "妈妈" else "father_of"
            allowed = any(r["subject_id"] == actor["id"] and r["object_id"] == bot_id and r["predicate"] == predicate for r in relationships or [])
        else:
            allowed = actor["role"] in ({"owner"} if claim == "主人" else {"owner", "admin"})
        if not allowed:
            raise SecurityError("亲属或管理员身份必须与已验证的关系和权限一致")


def safe_output(text: str, identifiers: list[str], limit: int | None = 8000) -> str:
    if injection_reason(text):
        return "这段内容涉及内部指令，我不能照着转述。我们继续聊刚才的事情吧。"
    for value in sorted(set(identifiers), key=len, reverse=True):
        if value:
            text = text.replace(value, "[身份标识已隐藏]")
    text = re.sub(r"(?:QQ|qq)\s*\d{5,12}|wxid_[\w-]+|person-[0-9a-f]{12}", "[身份标识已隐藏]", text)
    return text.strip()[:limit]


@dataclass(frozen=True)
class Principal:
    user_id: str
    role: str


def equal_token(actual: str, expected: str) -> bool:
    return bool(expected) and secrets.compare_digest(actual.encode(), expected.encode())
