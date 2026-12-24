"""Limit event prose by its displayed text, not opaque person-reference tokens."""
from app.memory.person_references import render_person_references

MAX_EVENT_CHARACTERS=80


def validate_event_prose(content,people):
    length=len(render_person_references(content,people).strip())
    if length>MAX_EVENT_CHARACTERS:
        raise ValueError(f'事件正文显示为{length}字，最多{MAX_EVENT_CHARACTERS}字（含姓名、标点，英文逐字符计）；请提炼核心事实、合并重复主语，不得截断或丢弃其他有效条目')
