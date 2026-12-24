"""Admin API request validation."""
from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.memory.people_schema import DEFAULT_AFFINITY
from app.channels.qq_groups import MAX_GROUP_INITIATIVE_LIMIT, MAX_GROUP_OVERVIEW


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Login(Input):
    token: str = Field(default="", max_length=1024)


class Interaction(Input):
    action: Literal["greet", "share", "company", "reflect", "sleep", "wake"]


class Chat(Input):
    text: str = Field(min_length=1, max_length=8000)


class ImageMetadata(Input):
    description: str | None = Field(default=None, max_length=500)
    reaction: str | None = Field(default=None, max_length=20)
    kind: Literal["sticker"] | None = None


class ExpressionUpdate(Input):
    enabled: bool


class ExpressionMove(Input):
    situation: str = Field(min_length=2, max_length=2)


class MemoryCreate(Input):
    content: str = Field(min_length=1, max_length=50000)
    kind: Literal["long", "short"] = "long"
    category: str = Field(default="knowledge", max_length=60)
    subject_id: str | None = None
    participant_ids: list[str] | None = Field(default=None, max_length=100)
    visibility: Literal["private", "session", "public"] = "private"
    session_id: str = Field(default="", max_length=200)
    status: Literal["approved", "pending", "quarantined"] = "approved"
    expires_at: str | None = None


class MemoryEdit(MemoryCreate):
    version: int = Field(ge=1)


class EventCreate(Input):
    access_groups: list[Literal['亲人组','亲友组','同事组','游戏组']] | None = Field(default=None,max_length=4)
    content: str = Field(min_length=1,max_length=50000)
    occurred_at: str = Field(min_length=7,max_length=10)
    subject_id: list[str] = Field(min_length=1,max_length=100)
    kind: Literal['long'] = 'long'
    category: Literal['event'] = 'event'
    visibility: Literal['private','session','public'] = 'private'
    session_id: str = Field(default='',max_length=200)


class EventEdit(EventCreate):
    etag: str = Field(min_length=64,max_length=64)

class KnowledgeCreate(Input):
    title: str = Field(min_length=1,max_length=120)
    details: str = Field(min_length=1,max_length=50000)
    related_people: list[str] = Field(default_factory=list,max_length=100)
    access_groups: list[Literal['亲人组','亲友组','同事组','游戏组']] = Field(default_factory=list,max_length=4)
    visibility: Literal['public','private'] = 'private'
    kind: Literal['long'] = 'long'
    category: Literal['knowledge'] = 'knowledge'

class KnowledgeEdit(KnowledgeCreate):
    version: int = Field(ge=1)


class Identity(Input):
    platform: Literal["qq", "wechat", "web"]
    external_id: str = Field(min_length=1, max_length=128)


class Person(Input):
    groups: list[Literal['管理员组','亲人组','亲友组','同事组','游戏组']] | None = Field(default=None,max_length=5)
    names: list[str] = Field(max_length=50)
    role: Literal["owner", "admin", "known", "user", "unknown", "bot"] | None = None
    summary: str = Field(default="", max_length=4000)
    affinity: int = Field(default=DEFAULT_AFFINITY, ge=0, le=100, strict=True)
    identities: list[Identity] = Field(default_factory=list, max_length=20)
    entity_type: Literal["person", "pet"] | None = None
    etag: str | None = Field(default=None, min_length=64, max_length=64)


class Relationship(Input):
    text: str | None = Field(default=None,max_length=200)
    subject_id: str
    object_id: str
    predicate: str = Field(min_length=1, max_length=60)
    version: int | None = Field(default=None, ge=1)


class QQGroup(Input):
    speaker_info_mode: Literal['speakers','members'] | None = None
    name: str = Field(default='',max_length=80)
    permission_group: Literal['管理员组','亲人组','亲友组','同事组','游戏组'] | None
    overview: str | None = Field(default=None,max_length=MAX_GROUP_OVERVIEW)
    initiative_limit: int | None = Field(default=None,ge=0,le=MAX_GROUP_INITIATIVE_LIMIT,strict=True)
    version: int | None = Field(default=None,ge=1,strict=True)


class QQGroupCreate(QQGroup):
    id: str = Field(pattern=r'^[1-9][0-9]{4,11}$')


class Profile(Input):
    persona: str | None = Field(default=None,min_length=1,max_length=16000)
    rules: str | None = Field(default=None,min_length=1,max_length=16000)
    rules_etag: str | None = Field(default=None,min_length=64,max_length=64)

    @model_validator(mode='after')
    def one_source(self):
        if (self.persona is None)==(self.rules is None):raise ValueError('只编辑行为规则或旧版人格原文其中一项')
        return self


class PromptEdit(Input):
    text: str | None = Field(max_length=32000)
    etag: str = Field(pattern=r'^[a-f0-9]{64}$')
