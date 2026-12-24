from __future__ import annotations

import asyncio
import hmac
import ipaddress
import logging
import secrets
import sqlite3
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, model_validator
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .channels import Channels
from .qqofficial import OWNER_PRIVATE_SESSION, SECONDARY_PRIVATE_SESSION, QQOfficial
from .prompts import forwarded_for_display, qq_people_by_account, scrub_prompt_text
from .avatar import ARTWORKS, AvatarAssets
from .companion import Companion
from .config import ROOT, Settings
from .inference import BackendUnavailable, Inference
from .image_archive import photo_message_text
from .maintenance import maintenance_loop
from .daily_memory import daily_loop
from .expression_learning import (
    delete_expression, list_items as list_expressions, list_situations as expression_situations,
    move_expression, nightly_learning_loop, set_enabled as set_expression_enabled,
)
from .migration import import_v1
from .memory_normalization import normalize_legacy_documents
from .organization import organize_records
from .event_links import link_events
from .event_classification import is_relationship_statement
from .person_references import token_for
from .people_schema import DEFAULT_AFFINITY
from .repository import Repository
from .security import ConflictError, Principal, SecurityError, equal_token
from .persona import persona_mood,persona_profile,save_rules
from .tool_docs import profile_tool_docs
from .qq_groups import (
    DEFAULT_GROUP_INITIATIVE_LIMIT, MAX_GROUP_INITIATIVE_LIMIT, MAX_GROUP_OVERVIEW,
    VOICE_TEST_CHANNEL, voice_test_session,
)

WEB_SESSION_LIFETIME = timedelta(days=7)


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


def local_client(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def same_origin(origin: str | None, url) -> bool:
    if not origin:
        return True
    parsed = urlsplit(origin)
    scheme = "https" if url.scheme in {"https", "wss"} else "http"
    return parsed.scheme == scheme and parsed.netloc == url.netloc


def create_app(settings: Settings | None = None, repo: Repository | None = None, inference=None) -> FastAPI:
    settings = settings or Settings()
    repo = repo or Repository(settings.data_dir / "phoeyain.db", settings.short_hours)
    clock = lambda: datetime.now(ZoneInfo(settings.timezone))
    normalize_legacy_documents(repo, clock())  # Transactional, backed-up schema/data upgrade.
    organize_records(repo, clock())
    link_events(repo, clock())
    if not repo.users() and not repo.get_setting("bot_id") and not settings.v1_path:
        repo.save_user({"id": "self", "names": ["Phoeyain", "小啾"], "role": "bot"}, clock())
    if not repo.get_setting("owner_id"):
        if not any(u["id"] == "local-owner" for u in repo.users()):
            repo.save_user({"id": "local-owner", "names": ["本机管理者"], "role": "owner"}, clock())
        repo.set_setting("owner_id", "local-owner")
    if inference is None:
        recent_models = {}
        for stage in ("planner", "reply", "vision"):
            model = repo.get_setting("model.recent." + stage)
            if isinstance(model, str) and model:
                recent_models[stage] = model

        def record_model(stage, model):
            try:
                repo.set_setting("model.recent." + stage, model)
            except sqlite3.Error:
                logging.getLogger(__name__).warning("Could not persist recent model for %s", stage, exc_info=True)

        inference = Inference(settings, recent_models=recent_models, record_model=record_model, repo=repo)
    companion = Companion(repo, inference, clock)
    channels = Channels(repo, companion, settings, clock)
    official = QQOfficial(settings, repo, clock)
    secondary_official = QQOfficial(settings, repo, clock, recipient='secondary')
    companion.notifier = official
    official.companion = companion
    secondary_official.companion = companion
    channels.additional_official = secondary_official
    official_bots = {'owner': official, 'secondary': secondary_official}
    avatar = AvatarAssets(settings.data_dir)
    sockets: set[WebSocket] = set()
    login_attempts: dict[str, list[float]] = {}

    async def broadcast(payload):
        for socket in list(sockets):
            try:
                principal(socket.cookies.get("phoeyain_session"))
                await socket.send_json(payload)
            except Exception:
                sockets.discard(socket)
                try:
                    await socket.close(code=1008)
                except Exception:
                    pass

    async def ticker():
        while True:
            await asyncio.sleep(60)
            await broadcast({"type": "pet.state", "state": repo.get_state(clock())})

    @asynccontextmanager
    async def lifespan(app):
        tasks = [asyncio.create_task(ticker()), asyncio.create_task(maintenance_loop(repo, settings, clock)),
                 asyncio.create_task(daily_loop(repo, companion.inference, clock,
                                               busy=lambda: companion.busy or bool(channels.running))),
                 asyncio.create_task(companion.image_captioner.retry_loop()),
                 asyncio.create_task(nightly_learning_loop(repo, companion.inference, clock))]
        if settings.channel_token:
            tasks.append(asyncio.create_task(channels.initiative_loop()))
        if official.enabled:
            tasks += [asyncio.create_task(official.run(channels)), asyncio.create_task(official.watch_desktop(channels))]
        if secondary_official.enabled:
            tasks.append(asyncio.create_task(secondary_official.run(channels)))
        yield
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await channels.close()
        await official.close()
        await secondary_official.close()
        await companion.close()
        from .call_log import close
        close(repo.log_dir)

    app = FastAPI(title="Phoeyain v2", version="0.2.0", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(settings.allowed_hosts))
    app.state.repo, app.state.settings = repo, settings
    app.state.companion, app.state.channels = companion, channels

    @app.middleware("http")
    async def boundary(request: Request, call_next):
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            if not same_origin(request.headers.get("origin"), request.url) or request.headers.get("sec-fetch-site") == "cross-site":
                return JSONResponse({"detail": "拒绝跨站请求"}, 403)
            if request.headers.get("x-phoeyain-client") != "web" or not request.headers.get("content-type", "").startswith("application/json"):
                return JSONResponse({"detail": "写入请求须为受保护的 JSON 请求"}, 403)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; connect-src 'self' blob:; media-src 'self' blob:; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        response.headers["Cache-Control"] = "no-store"
        # Only the read-only model canvas can be embedded by this same origin.
        if request.url.path == "/static/avatar-compare-frame.html":
            response.headers["Content-Security-Policy"] = response.headers["Content-Security-Policy"].replace("frame-ancestors 'none'", "frame-ancestors 'self'")
        return response

    @app.exception_handler(ConflictError)
    async def conflict(request, exc):
        return JSONResponse({"detail": str(exc)}, 409)

    @app.exception_handler(SecurityError)
    async def security(request, exc):
        return JSONResponse({"detail": str(exc)}, 403)

    @app.exception_handler(ValueError)
    async def invalid(request, exc):
        return JSONResponse({"detail": str(exc)}, 400)

    @app.exception_handler(KeyError)
    async def missing(request, exc):
        return JSONResponse({"detail": "条目不存在"}, 404)

    @app.exception_handler(sqlite3.IntegrityError)
    async def integrity(request, exc):
        return JSONResponse({"detail": "关联条目不存在或账号绑定冲突"}, 409)

    @app.exception_handler(BackendUnavailable)
    async def unavailable(request, exc):
        return JSONResponse({"detail": str(exc)}, 503)

    def session_hash(token: str) -> str:
        return hmac.digest((settings.admin_token or "").encode(), token.encode(), "sha256").hex()

    def principal(cookie: str | None) -> Principal:
        user_id = repo.web_session_user(session_hash(cookie), datetime.now(timezone.utc).isoformat()) if cookie else None
        if user_id is None:
            raise HTTPException(401, "请先登录管理台")
        actor = repo.user(user_id)
        if actor['role'] not in {'owner','admin'}:
            raise HTTPException(403, "此身份没有管理权限")
        return Principal(actor["id"], actor["role"])

    def admin(request: Request) -> Principal:
        return principal(request.cookies.get("phoeyain_session"))

    @app.get("/")
    def index():
        return FileResponse(ROOT / "app/static/index.html")

    @app.get("/health")
    def health():
        return {"ok": True, "version": "0.2.0"}

    @app.get("/api/auth")
    def auth_status(request: Request):
        try:
            actor = admin(request)
            return {"authenticated": True, "actor": repo.user(actor.user_id)}
        except HTTPException:
            return {"authenticated": False, "token_required": bool(settings.admin_token) or not local_client(request.client.host if request.client else "")}

    @app.post("/api/login")
    def login(body: Login, request: Request):
        host = request.client.host if request.client else ""
        attempts = [t for t in login_attempts.get(host, []) if time.monotonic() - t < 60]
        if len(attempts) >= 10:
            raise HTTPException(429, "尝试过于频繁，请稍后重试")
        attempts.append(time.monotonic())
        login_attempts[host] = attempts
        if settings.admin_token:
            if not equal_token(body.token, settings.admin_token):
                raise HTTPException(401, "管理令牌无效")
        elif not local_client(host):
            raise HTTPException(403, "远程管理必须配置 PHOEYAIN_ADMIN_TOKEN")
        user = repo.user(repo.get_setting("owner_id"))
        if user['role'] != 'owner':
            raise HTTPException(403, "管理者身份配置无效")
        token = secrets.token_urlsafe(40)
        now = datetime.now(timezone.utc)
        repo.save_web_session(session_hash(token), user["id"], (now + WEB_SESSION_LIFETIME).isoformat(), now.isoformat())
        response = JSONResponse({"authenticated": True, "actor": user})
        response.set_cookie("phoeyain_session", token, max_age=int(WEB_SESSION_LIFETIME.total_seconds()),
                            httponly=True, samesite="strict", secure=request.url.scheme == "https")
        return response

    api = APIRouter(prefix="/api", dependencies=[Depends(admin)])

    @api.post("/logout")
    def logout(request: Request):
        repo.revoke_web_session(session_hash(request.cookies["phoeyain_session"]))
        response = JSONResponse({"ok": True})
        response.delete_cookie("phoeyain_session")
        return response

    @api.get("/status")
    def status(request: Request):
        model_error = ""
        try:
            backends = settings.backends(route="reply")
        except ValueError as exc:
            backends = []
            model_error = str(exc)
        models = [{"model": backend["model"], "configured": all(backend.values())} for backend in backends]
        primary = next((model["model"] for model in models if model["configured"]), "")
        now = clock()
        next_run = now.replace(hour=settings.rebuild_hour, minute=0, second=0, microsecond=0)
        if next_run <= now:
            next_run += timedelta(days=1)
        return {"version": "0.2.0", "actor": repo.user(admin(request).user_id),
                "self_id":repo.get_setting('bot_id',''),
                "unified_person_profiles":bool(repo.get_setting('unified_person_profiles',False)),
                "model": primary, "model_configured": bool(primary), "models": models, "model_config_error": model_error,
                "recent_models": dict(getattr(companion.inference, 'recent_models', {})),
                "channels": channels.status(), "qqofficial": official.status(), "short_memory_hours": settings.short_hours,
                "next_rebuild": next_run.isoformat(), "timezone": settings.timezone,
                "v1_imported_at": repo.get_setting("v1_imported_at"), "rebuilds": repo.rebuild_status(), "index_health": repo.index_health(now)}

    @api.get("/state")
    def state():
        return repo.get_state(clock())

    @api.get("/qqofficial/status")
    def official_status(recipient: Literal['owner', 'secondary'] = 'owner'):
        return official_bots[recipient].status()

    @api.post("/qqofficial/bind")
    def official_bind(request: Request, recipient: Literal['owner', 'secondary'] = 'owner'):
        if repo.user(admin(request).user_id)["role"] != "owner":
            raise HTTPException(403, "只有 owner 可绑定备用通知")
        try:
            return official_bots[recipient].create_binding()
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    @api.post("/qqofficial/test")
    async def official_test(request: Request):
        if repo.user(admin(request).user_id)["role"] != "owner":
            raise HTTPException(403, "只有 owner 可发送备用通知")
        try:
            return await official.notify("Phoeyain 服务端备用通知测试。", kind="test")
        except Exception:
            raise HTTPException(503, "发送失败，请检查备用通知状态") from None

    @api.post("/interactions")
    async def interact(body: Interaction):
        result = repo.apply_interaction(body.action, clock())
        await broadcast({"type": "pet.state", "state": result})
        return result

    @api.post("/chat")
    async def chat(body: Chat, request: Request):
        actor = repo.user(admin(request).user_id)
        result = await companion.chat(actor, "web:private:" + actor["id"], "private", body.text)
        if result["decision"] == "reply":
            result["state"] = repo.record_chat_sent(clock())
        return result

    @app.get("/voice")
    def voice_client(request: Request):
        admin(request)
        return FileResponse(ROOT / "app/static/voice.html")

    @api.get("/voice/test")
    def voice_test(request: Request):
        actor = admin(request)
        return {
            "channel": repo.conversation_channel(VOICE_TEST_CHANNEL),
            "history": repo.history(voice_test_session(actor.user_id), clock(), 30),
        }

    async def submit_voice(actor_id, text):
        actor = repo.user(actor_id)
        if actor["role"] not in {"owner", "admin"}:
            raise HTTPException(403, "此身份没有管理权限")
        result = await companion.chat(
            actor, voice_test_session(actor_id), "private", text,
            trigger={"kind": "realtime_voice"},
        )
        if result["decision"] == "reply":
            result["state"] = repo.record_chat_sent(clock())
        return result

    @api.post("/voice/test")
    async def voice_chat(body: Chat, request: Request):
        return await submit_voice(admin(request).user_id, body.text)

    voice_models = None
    voice_model_lock = asyncio.Lock()
    voice_calls = set()

    @app.websocket("/voice/audio")
    async def voice_audio(socket: WebSocket):
        from .voice_models import SpeechModels
        from .voice_session import VoiceCall
        nonlocal voice_models

        def authorize():
            return principal(socket.cookies.get("phoeyain_session"))

        try:
            actor = authorize()
            if not same_origin(socket.headers.get("origin"), socket.url):
                raise HTTPException(403)
        except (HTTPException, KeyError):
            await socket.close(code=1008)
            return
        if actor.user_id in voice_calls or len(voice_calls) >= 2:
            await socket.close(code=1013)
            return
        voice_calls.add(actor.user_id)
        try:
            await socket.accept()
            try:
                async with voice_model_lock:
                    if voice_models is None:
                        voice_models = await asyncio.to_thread(SpeechModels, settings.data_dir / "voice-models")
            except (ImportError, OSError, RuntimeError, ValueError) as exc:
                logging.getLogger(__name__).warning("Voice models unavailable: %s", type(exc).__name__)
                await socket.send_json({"type": "error", "message": "服务器语音模型不可用"})
                await socket.close(code=1011)
                return
            await VoiceCall(
                socket, voice_models, repo, actor.user_id, authorize,
                lambda text: submit_voice(actor.user_id, text),
                is_awake=lambda: not repo.is_sleeping(clock()),
            ).run()
        except WebSocketDisconnect:
            pass
        finally:
            voice_calls.discard(actor.user_id)

    @api.get("/chat/history")
    def history(request: Request):
        return repo.history("web:private:" + admin(request).user_id, clock(), 100)

    @api.get("/conversations")
    def conversations():
        return {"items": repo.context_sessions(clock())}

    def member_snapshot(channel, snapshots):
        if channel['id'] in (OWNER_PRIVATE_SESSION, SECONDARY_PRIVATE_SESSION):
            bot = official_bots[channel['id'].rsplit(':', 1)[-1]]
            if bot.person_id:
                person = repo.user(bot.person_id)
                return {'count': 1, 'items': [{'person_id': person['id'], 'name': next(iter(person['names']), None), 'external_id': None}]}
        return snapshots.get(channel['id'], {'count': 0, 'items': []})

    @api.get('/conversation-channels')
    def conversation_channels():
        from .qq_groups import PERMISSION_GROUPS
        counts = repo.group_initiative_counts(clock())
        channels = repo.conversation_channels()
        snapshots = repo.channel_member_lists()
        return {'items': [{**channel, 'initiative_used': counts.get(channel['id'],0),
                           'members': member_snapshot(channel, snapshots)} for channel in channels],
                'permission_groups':PERMISSION_GROUPS,'initiative_default':DEFAULT_GROUP_INITIATIVE_LIMIT}

    @api.post('/conversation-channels/sync')
    async def sync_conversation_channels():
        return await channels.sync_channel_entities()

    @api.get('/conversation-channels/{channel_id}/members')
    def conversation_channel_members(channel_id: str):
        channel = repo.conversation_channel(channel_id)
        if not channel:
            raise HTTPException(404, '频道不存在')
        return member_snapshot(channel, repo.channel_member_lists(channel['id']))

    @api.patch('/conversation-channels/{channel_id:path}')
    def edit_conversation_channel(channel_id: str, body: QQGroup):
        if body.version is None:raise ValueError('编辑频道必须携带版本，请刷新')
        return repo.save_conversation_channel(channel_id,body.name,body.permission_group,clock(),body.version,
                                              overview=body.overview,initiative_limit=body.initiative_limit,speaker_info_mode=body.speaker_info_mode)

    @api.get('/qq-groups')
    def qq_groups():
        from .qq_groups import PERMISSION_GROUPS
        counts = repo.group_initiative_counts(clock())
        return {'items':[{**group, 'initiative_used':counts.get(group['id'],0)} for group in repo.qq_groups()],
                'permission_groups':PERMISSION_GROUPS, 'initiative_default':DEFAULT_GROUP_INITIATIVE_LIMIT}

    @api.post('/qq-groups')
    def add_qq_group(body: QQGroupCreate):
        if body.version is not None:raise ValueError('新增QQ群不能指定版本')
        return repo.save_qq_group(body.id,body.name,body.permission_group,clock(),overview=body.overview,
                                  initiative_limit=body.initiative_limit,speaker_info_mode=body.speaker_info_mode)

    @api.post('/qq-groups/sync')
    async def sync_qq_groups():
        return await channels.sync_qq_groups()

    @api.patch('/qq-groups/{group_id}')
    def edit_qq_group(group_id: str,body: QQGroup):
        if body.version is None:raise ValueError('编辑QQ群必须携带版本，请刷新')
        return repo.save_qq_group(group_id,body.name,body.permission_group,clock(),body.version,overview=body.overview,
                                  initiative_limit=body.initiative_limit,speaker_info_mode=body.speaker_info_mode)

    @api.get("/conversations/context")
    def conversation_context(session_id: str = Query(min_length=1, max_length=200)):
        now = clock()
        if (not session_id.startswith(("onebot:group:", "wechat:group:"))
                and repo.conversation_channel(session_id) is None
                and not repo.has_context_records(session_id, now)):
            raise HTTPException(400, "请选择有效频道")
        users = repo.users()
        context = repo.prompt_context(session_id, now)
        summary = context["summary"]
        for item in context['summaries']:item['content']=scrub_prompt_text(item['content'][:4000],users)
        if summary:summary['content']=scrub_prompt_text(summary['content'][:4000],users)
        history = context["history"]
        qq_people = qq_people_by_account(users)
        images = repo.images_for_history(session_id, [row["id"] for row in history], now)
        for row in history:
            content = photo_message_text(row["content"], images.get(row["id"], ()))
            row["content"] = scrub_prompt_text(content[:4000], users)
            if row.get('quoted_message', {}).get('verified'):
                row['quoted_message']['content'] = scrub_prompt_text(row['quoted_message']['content'], users)
            if row.get('forwarded_messages'):
                row['forwarded_messages'] = forwarded_for_display(row['forwarded_messages'], qq_people,
                                                                  lambda value: scrub_prompt_text(value, users))
            if row["id"] in images:
                row["images"] = images[row["id"]]
        return context

    @api.get('/conversations/summaries/{mid}/originals')
    def summary_originals(mid:str,limit:int=Query(default=1000,ge=1,le=1000),offset:int=Query(default=0,ge=0)):
        result=repo.summary_originals(mid,limit,offset)
        users=repo.users()
        qq_people=qq_people_by_account(users)
        for row in result['items']:
            row['content']=scrub_prompt_text(row['content'],users)
            if row.get('forwarded_messages'):
                row['forwarded_messages']=forwarded_for_display(row['forwarded_messages'],qq_people,
                                                                 lambda value: scrub_prompt_text(value,users))
        return result

    @api.get('/today-notebook')
    def today_notebook():
        return repo.today_notebook(clock())

    @api.get("/diaries")
    def diaries(limit: int = Query(default=20, ge=1, le=100), offset: int = Query(default=0, ge=0)):
        return repo.diaries(limit, offset)

    @api.get("/memory-images")
    def memory_images(source: Literal["all", "picture", "chat", "diary", "sticker"] = "all",
                      limit: int = Query(default=24, ge=1, le=60), offset: int = Query(default=0, ge=0)):
        return repo.memory_images(clock(), source, limit, offset)

    @api.get("/memory-images/{digest}")
    def memory_image(digest: str):
        image = repo.read_image(digest)
        if image is None:
            raise HTTPException(404, "图片不存在")
        return Response(content=image.content, media_type=image.mime, headers={"Cache-Control": "private, no-store"})

    @api.patch("/memory-images/{digest}")
    def edit_image_metadata(digest: str, body: ImageMetadata):
        description = body.description.strip() if body.description is not None else None
        result = repo.update_image_metadata(digest, clock(), description=description, reaction=body.reaction, kind=body.kind)
        if result is None:
            raise HTTPException(404, "图片不存在")
        return result

    @api.get("/diaries/{day}/image")
    def diary_image(day: str):
        image = repo.diary_image(day)
        if image is None:
            raise HTTPException(404, "这篇日记没有配图")
        return Response(content=image.content, media_type=image.mime, headers={"Cache-Control": "private, no-store"})

    @api.get("/emotion-memories")
    def emotion_memories(target: str = Query(default='', max_length=200),
                         emotion: Literal['', 'happy', 'unhappy'] = '',
                         limit: int = Query(default=50, ge=1, le=100),
                         offset: int = Query(default=0, ge=0)):
        return repo.emotion_memories(target_id=None if target == 'self' else target,
            target_filter=bool(target), emotion=emotion, limit=limit, offset=offset)

    @api.get("/expressions")
    def expressions(enabled: bool | None = None, limit: int = Query(default=25, ge=1, le=100),
                    offset: int = Query(default=0, ge=0)):
        return list_expressions(repo, enabled=enabled, limit=limit, offset=offset)

    @api.get("/expressions/situations")
    def grouped_expressions(enabled: bool | None = None, limit: int = Query(default=10, ge=1, le=20),
                            offset: int = Query(default=0, ge=0)):
        return expression_situations(repo, enabled=enabled, limit=limit, offset=offset)

    @api.patch("/expressions/{item_id}")
    def update_expression(item_id: str, body: ExpressionUpdate | ExpressionMove):
        if isinstance(body, ExpressionMove):
            return move_expression(repo, item_id, body.situation)
        set_expression_enabled(repo, item_id, body.enabled)
        return {"id": item_id, "enabled": body.enabled}

    @api.delete("/expressions/{item_id}")
    def remove_expression(item_id: str):
        delete_expression(repo, item_id)
        return {"id": item_id, "deleted": True}

    @api.get("/behavior")
    def behavior(limit: int = Query(default=100, ge=1, le=100), before: int = Query(default=0, ge=0)):
        return repo.behavior_log(limit, before)

    @api.get("/behavior/{run_id}/log")
    def behavior_run_log(run_id: str):
        record = repo.behavior_run(run_id)
        return JSONResponse(record, headers={"Cache-Control":"no-store",
            "Content-Disposition":f'attachment; filename="phoeyain-behavior-{record["id"]}.json"'})

    @api.get("/memories")
    def memories(q: str = Query(default="", max_length=500), kind: str = "", status: str = "", subject_id: str = "",
                 limit: int = Query(default=50, ge=1, le=100), offset: int = Query(default=0, ge=0), include_deleted: bool = False,
                 collection: Literal["", "long", "short"] = "", category: str = Query(default="", max_length=60),
                 lifecycle: Literal["all", "active", "expired", "deleted"] = "all", session_id: str = Query(default="", max_length=200),
                 date_from: str = Query(default='',max_length=7), date_to: str = Query(default='',max_length=7)):
        result=repo.list_memories(clock(), q, kind, status, subject_id, limit, offset, include_deleted,
                                  collection, category, lifecycle, session_id,date_from,date_to)
        result['items']=[repo.public_memory(m) for m in result['items']]
        return result

    @api.get("/memories/summary")
    def memory_summary():
        return repo.memory_overview(clock())

    @api.post("/memories")
    def create_memory(body: EventCreate | KnowledgeCreate | MemoryCreate):
        if isinstance(body,KnowledgeCreate):
            value=body.model_dump();value['content']=value.pop('details')
            return repo.save_memory(value,clock())
        if isinstance(body,EventCreate):
            if is_relationship_statement(body.content):
                raise ValueError('这是静态关系描述，请保存到关系表，不应作为事件')
            return repo.public_memory(repo.save_event({**body.model_dump(),'_canonicalize_people':True},clock()))
        if body.kind=='long' and body.category=='event':
            raise ValueError('事件 subject_id 必须是非空人物 ID 列表')
        if body.kind == "long" and body.category in {"person", "creature", "relationship"}:
            raise ValueError("人物、宠物和社交关系请在人物与关系中维护")
        return repo.save_memory(body.model_dump(), clock())

    @api.get("/memories/{mid}")
    def get_memory(mid: str):
        return repo.public_memory(repo.memory(mid))

    @api.patch("/memories/{mid}")
    def update_memory(mid: str, body: EventEdit | KnowledgeEdit | MemoryEdit):
        if isinstance(body,KnowledgeEdit):
            if repo.memory(mid)['category']!='knowledge':raise ValueError('词条编辑不能更改其他类型记忆')
            value=body.model_dump();value['content']=value.pop('details');version=value.pop('version')
            return repo.save_memory({**value,'id':mid},clock(),expected_version=version)
        if isinstance(body,EventEdit):
            if is_relationship_statement(body.content):
                raise ValueError('这是静态关系描述，请保存到关系表，不应作为事件')
            return repo.public_memory(repo.save_event({**body.model_dump(exclude={'etag'}),'id':mid,'_canonicalize_people':True},clock(),body.etag))
        value = body.model_dump()
        current = repo.memory(mid)
        if current['category']=='event' or (body.kind=='long' and body.category=='event'):
            raise ValueError('事件须使用非空 subject_id 列表和 etag 校验标记')
        if current["in_profile"] and (body.kind != "long" or body.subject_id != current["subject_id"]):
            raise ValueError("人物资料必须保留所属人物与长期属性")
        if current["in_profile"] and body.category not in ({"relationship"} if current["category"]=="relationship" else {"person","creature"}):
            raise ValueError("人物资料不能混入事件或知识分类")
        if not current["in_profile"] and body.kind == "long" and body.category in {"person", "creature", "relationship"}:
            raise ValueError("人物、宠物和社交关系请在人物与关系中维护")
        version = value.pop("version")
        return repo.save_memory({**value, "id": mid}, clock(), expected_version=version)

    @api.delete("/memories/{mid}")
    def delete_memory(mid: str, version: int | None = Query(default=None,ge=1), etag: str | None = Query(default=None,min_length=64,max_length=64)):
        current=repo.memory(mid)
        if current['category']=='event' and current['kind']=='long':
            if etag is None:
                raise ValueError('删除事件须携带 etag 校验标记')
            repo.delete_event(mid,clock(),etag)
            return {'ok':True}
        if version is None:
            raise ValueError('删除记忆须携带版本号')
        repo.delete_memory(mid, version, clock())
        return {"ok": True, "recoverable": "内容保留在修订记录与备份中，不再参与检索"}

    @api.get("/memories/{mid}/revisions")
    def revisions(mid: str):
        return repo.revisions(mid)

    @api.post("/maintenance/rebuild")
    async def rebuild():
        return await asyncio.to_thread(repo.rebuild, clock(), "manual")

    @api.post("/migration/v1")
    async def migrate():
        if not settings.v1_path:
            raise HTTPException(400, "未配置迁移源目录")
        source = Path(settings.v1_path)
        result = await asyncio.to_thread(import_v1, repo, source, clock())
        repo.revoke_all_web_sessions()
        return result

    @api.get("/people")
    def people():
        return repo.users(include_updated_at=True)

    def person_fields(body):
        if body.groups is None and body.role in {'owner','admin','bot'}:
            raise ValueError('管理权限请通过管理员组设置')
        excluded = {'etag', 'role'}
        if 'affinity' not in body.model_fields_set:
            excluded.add('affinity')
        return body.model_dump(exclude=excluded, exclude_none=True)

    @api.post("/people")
    def add_person(body: Person):
        if body.etag is not None:
            raise ValueError("新增人物不能指定校验标记")
        return repo.save_user(person_fields(body), clock())

    @api.post("/people/{uid}/records")
    def add_person_record(uid: str, body: MemoryCreate):
        if repo.get_setting('unified_person_profiles',False):
            raise ValueError('人物资料已统一到简介，请直接编辑人物简介')
        repo.user(uid)
        if body.kind != "long" or body.subject_id not in {None, uid} or body.category not in {"person", "creature"}:
            raise ValueError("人物资料须属于当前人物，事件与知识请保存到长期记忆")
        return repo.save_memory({**body.model_dump(), "subject_id":uid, "in_profile":True}, clock())

    @api.get("/people/{uid}/events")
    def person_events(uid: str, limit: int = Query(default=5,ge=1,le=100), offset: int = Query(default=0,ge=0)):
        repo.user(uid)
        result=repo.list_memories(clock(),collection="long",category="event",subject_id=uid,limit=limit,offset=offset)
        result['items']=[repo.public_memory(m) for m in result['items']]
        return result

    @api.patch("/people/{uid:path}")
    def update_person(uid: str, body: Person):
        if body.etag is None:
            raise ValueError("更新人物必须携带校验标记，请刷新页面")
        return repo.save_user({**person_fields(body), "id": uid}, clock(), expected_etag=body.etag)

    @api.get("/relationships")
    def relationships():
        return repo.relationships()

    @api.post("/relationships")
    def add_relationship(body: Relationship):
        return repo.save_relationship(body.model_dump(exclude={"version"},exclude_none=True), clock())

    @api.patch("/relationships/{rid}")
    def edit_relationship(rid: str, body: Relationship):
        return repo.save_relationship({**body.model_dump(exclude={"version"},exclude_none=True), "id": rid}, clock(), body.version)

    @api.delete("/relationships/{rid}")
    def delete_relationship(rid: str, version: int = Query(ge=1)):
        repo.delete_relationship(rid, version, clock())
        return {"ok": True}

    def self_events(limit=10,offset=0):
        uid=repo.get_setting('bot_id','')
        if not uid:return {'items':[],'total':0,'offset':offset}
        condition='EXISTS (SELECT 1 FROM event_people p WHERE p.memory_id=e.id AND p.person_id=?) OR instr(e.content,?)>0'
        with repo._connect() as db:
            total=db.execute('SELECT count(*) FROM event_records e WHERE '+condition,(uid,token_for(uid))).fetchone()[0]
            ids=[r[0] for r in db.execute('SELECT e.id FROM event_records e WHERE '+condition+' ORDER BY e.occurred_at DESC,e.id DESC LIMIT ? OFFSET ?',
                (uid,token_for(uid),limit,offset))]
        return {'items':[repo.public_memory(repo.memory(mid)) for mid in ids],'total':total,'offset':offset}

    @api.get('/self')
    def self_profile():
        from .prompts import RULES, fixed_chat_prompt
        from .prompt_preview import prompt_previews, prompt_sections
        from .prompt_settings import prompt_snapshot
        uid=repo.get_setting('bot_id','')
        users = repo.users()
        person=next((p for p in users if p['id']==uid),None)
        now = clock()
        state = repo.get_state(now)
        profile = persona_profile(repo, users)
        redact = repo.qq_group_redactor()
        actor = {'role': 'admin', 'groups': ['管理员组']}
        self_emotions = repo.prompt_emotions(None, 5, actor, 'web', 'private', now,
            lambda text: scrub_prompt_text(text, users, redact_groups=redact))
        legacy_channel = None if profile['structured'] else scrub_prompt_text(
            repo.get_setting('prompt.channel', ''), users, redact_groups=redact)
        prompts = prompt_snapshot(repo)
        fixed = fixed_chat_prompt(profile, state, users, redact, prompts)
        return {'id':'self','person_id':uid,'person':person,
            **profile, 'system_rules':RULES.read(prompts), **profile_tool_docs(prompts),
            **fixed,
            'prompt_sections': prompt_sections(prompts),
            'prompt_previews': prompt_previews(fixed['fixed_prompt'], legacy_channel, prompts),
            'recent_models': dict(getattr(companion.inference, 'recent_models', {})),
            'mood':persona_mood(state, self_emotions, prompts),
            'events_count':self_events(0)['total']}

    @api.get('/self/events')
    def self_event_list(limit:int=Query(default=10,ge=1,le=100),offset:int=Query(default=0,ge=0)):
        return self_events(limit,offset)

    @api.get("/profile")
    def profile():
        from .prompts import RULES
        return {**persona_profile(repo),'system_rules':RULES.read(repo),**profile_tool_docs(repo),"legacy_extraction_prompt": repo.get_setting("legacy_extraction_prompt", "")}

    @api.put('/prompts/{key}')
    def update_prompt(key: str, body: PromptEdit):
        from .prompt_preview import editable_prompt
        prompt = editable_prompt(key)
        if prompt is None:
            raise HTTPException(404, '找不到该提示词')
        return prompt.save(repo, body.text, body.etag, clock())

    @api.put("/profile")
    def update_profile(body: Profile):
        if body.rules is not None:return save_rules(repo,body.rules,clock(),body.rules_etag)
        if repo.get_setting('composed_persona',False):raise ValueError('人格已由人物资料与规则拼接，请分别编辑本体资料和行为规则')
        repo.set_setting("prompt.persona", body.persona)
        repo.event("profile.updated", {}, clock())
        return {"ok": True}

    @api.get("/avatar")
    def avatar_status():
        return avatar.status()

    @api.get("/avatar/artworks/{pose}")
    def avatar_artwork(pose: Literal["front", "relaxed"]):
        return FileResponse(ARTWORKS / f"{pose}.png", media_type="image/png")

    @api.get("/avatar/runtime/core.js")
    def avatar_core():
        try:
            return FileResponse(avatar.core(), media_type="application/javascript")
        except ValueError:
            raise HTTPException(404, "尚未安装已授权的 Cubism Core；请参阅形象接入说明") from None

    @api.get("/avatar/comparisons/{variant}")
    def avatar_comparison(variant: Literal["v12", "autorig"]):
        from .avatar import model_files
        try:
            return {"entry": "model.model3.json", "files": model_files(avatar.comparison_root(variant))}
        except ValueError:
            raise HTTPException(404, "对照模型不可用") from None

    @api.get("/avatar/comparisons/{variant}/{name:path}")
    def avatar_comparison_file(variant: Literal["v12", "autorig"], name: str):
        try:
            path = avatar.comparison_asset(variant, name)
        except ValueError:
            raise HTTPException(404, "对照模型资源不可用") from None
        return FileResponse(path, media_type="application/json" if path.suffix == ".json" else "application/octet-stream")

    @api.get("/avatar/model/{name:path}")
    def avatar_model(name: str):
        try:
            path = avatar.model_asset(name)
        except ValueError:
            raise HTTPException(404, "模型或资源不可用") from None
        return FileResponse(path, media_type="application/json" if path.suffix == ".json" else "application/octet-stream")

    app.include_router(api)

    @app.get("/pet/state", dependencies=[Depends(admin)])
    def legacy_state():
        return state()

    @app.post("/pet/interact", dependencies=[Depends(admin)])
    async def legacy_interact(body: Interaction):
        return await interact(body)

    @app.post("/tick", dependencies=[Depends(admin)])
    async def legacy_tick():
        value = state()
        await broadcast({"type": "pet.state", "state": value})
        return value

    @app.websocket("/pet/ws")
    async def pet_socket(socket: WebSocket):
        try:
            principal(socket.cookies.get("phoeyain_session"))
            if not same_origin(socket.headers.get("origin"), socket.url):
                raise HTTPException(403)
        except (HTTPException, KeyError):
            await socket.close(code=1008)
            return
        await socket.accept()
        sockets.add(socket)
        try:
            await socket.send_json({"type": "pet.state", "state": state()})
            while True:
                await socket.receive_text()
                principal(socket.cookies.get("phoeyain_session"))
        except (WebSocketDisconnect, HTTPException):
            pass
        finally:
            sockets.discard(socket)

    @app.websocket("/channels/desktop")
    async def desktop_gateway(socket: WebSocket):
        from .desktop_session import connect_desktop
        await connect_desktop(channels,socket)

    @app.websocket("/channels/onebot")
    async def onebot(socket: WebSocket):
        await channels.connect(socket, "onebot")

    @app.websocket("/channels/wechat")
    async def wechat(socket: WebSocket):
        await channels.connect(socket, "wechat")

    app.mount("/static", StaticFiles(directory=ROOT / "app/static"), name="static")
    return app
