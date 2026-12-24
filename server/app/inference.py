from __future__ import annotations

import asyncio
import base64
import json
import time
import uuid
from contextvars import ContextVar
from datetime import datetime
from zoneinfo import ZoneInfo
from urllib.parse import urlsplit

import httpx

from .behavior import current_run
from .call_log import write
from .config import Settings
from .qq_images import DownloadedImage, image_mime
from .prompt_settings import Prompt, prompt_snapshot
from .tool_docs import model_tools


IMAGE_MODELS = {"MiniMax-M3.1-Flash", "MiniMax-M3"}
IMAGE_RETRY_DELAY = 60
FLASH_MODELS = ("MiniMax-M3.1-Flash", "glm-5.3-flash", "deepseek-flash")
LUNA = "gpt-6-luna"
MINI = "gpt-5.4-mini"
PLANNING_AND_CHECK_MODELS = (LUNA, MINI, *FLASH_MODELS)
GLM_MODEL = "glm-5.3"
PLANNING_AND_CHECK_TASKS = {"reply_plan", "choose_channel", "reply_update"}
FLASH_TASKS = PLANNING_AND_CHECK_TASKS | {"chat_context", "expression_select", "expression_learning", "recall_output_check"}
VISION_TASKS = {"image_caption", "image_view"}
REPLY_TASKS = {"chat_reply", "reply_text"}
MODEL_CONTEXT_TASKS = PLANNING_AND_CHECK_TASKS | REPLY_TASKS | VISION_TASKS
FLASH_TIMEOUTS = {"reply_plan": 14, "choose_channel": 14, "expression_select": 8, "recall_output_check": 14,
                  "reply_update": 5}


class BackendUnavailable(RuntimeError):
    pass


def backend_identity(backend):
    return backend["base_url"].rstrip("/"), backend["model"]


def luna_plan(data, tools):
    call, = [item for item in data["output"] if item["type"] == "function_call"]
    if call["name"] not in {t["function"]["name"] for t in tools}:
        raise ValueError("Luna 规划工具无效")
    if not isinstance(json.loads(call["arguments"]), dict):
        raise ValueError("Luna 规划参数无效")
    return {"role": "assistant", "content": None, "tool_calls": [{
        "id": call["call_id"], "type": "function",
        "function": {"name": call["name"], "arguments": call["arguments"]},
    }]}


def luna_result(data, tools, purpose):
    if data["status"] != "completed":
        raise ValueError("Luna 规划与检查未完成")
    if purpose == "reply_update":
        text, = [part["text"] for item in data["output"] if item["type"] == "message"
                 for part in item["content"] if part["type"] == "output_text"]
        if json.loads(text) not in ({"action": "keep"}, {"action": "silent"}):
            raise ValueError("发送前检查结果无效")
        message = {"role": "assistant", "content": text}
    else:
        message = luna_plan(data, tools)
    usage = data.get("usage") or {}
    return {"choices": [{"message": message, "finish_reason": "tool_calls" if tools else "stop"}],
            "usage": {"prompt_tokens": usage.get("input_tokens"), "completion_tokens": usage.get("output_tokens"),
                      "completion_tokens_details": usage.get("output_tokens_details") or {}}}


def has_image(content):
    return isinstance(content, list) and any(isinstance(part, dict) and part.get("type") == "image_url" for part in content)


MODEL_CONTEXT_PROMPT = Prompt('model_context',
    "本次请求的模型：{model}\n这是处理本次请求的模型，只代表当前步骤。别人问你这条回复用的是什么模型时，以正文请求里的模型名为准。", template=True)
VISION_CONTEXT_PROMPT = Prompt('vision_context',
    "最近一次成功调用的识图模型：{vision_model}。它可能来自其他轮次。问到识图模型时可以按这个口径回答。", template=True)


def model_context_prompt(model, vision_model=None, repo=None):
    text = '\n\n' + MODEL_CONTEXT_PROMPT.render(repo, model=json.dumps(model, ensure_ascii=False))
    if vision_model:
        text += '\n' + VISION_CONTEXT_PROMPT.render(repo, vision_model=json.dumps(vision_model, ensure_ascii=False))
    return text


def model_stage(purpose, tools=None):
    if purpose in VISION_TASKS:
        return "vision"
    if purpose in PLANNING_AND_CHECK_TASKS or (purpose in REPLY_TASKS and
            any(t["function"]["name"] == "choose_channel" for t in tools or ())):
        return "planner"
    if purpose in REPLY_TASKS:
        return "reply"
    return None


class Inference:
    def __init__(self, settings: Settings, *, recent_models=None, record_model=None, repo=None):
        self.settings = settings
        self.repo = repo
        self._selected = ContextVar("selected_inference_backend", default=None)
        self._image_retry_after = {}
        self.recent_models = dict(recent_models or {})
        self._record_model = record_model

    def log(self, event, data):
        write(self.settings.data_dir / "Log", event, data, datetime.now(ZoneInfo(self.settings.timezone)))

    def _diary_image_backend(self):
        try:
            for backend in self.settings.backends():
                url = urlsplit(backend["base_url"])
                if (backend["api_key"] and url.scheme == "https" and
                    url.hostname in {"api.minimax.cn", "api.minimaxi.com", "api.minimax.io"}):
                    return f"https://{url.hostname}/v1/image_generation", backend["api_key"]
        except ValueError:
            pass
        return None

    def supports_diary_illustration(self):
        return self._diary_image_backend() is not None

    async def draw_diary_illustration(self, prompt):
        backend = self._diary_image_backend()
        if backend is None:
            return None
        url, key = backend
        async with httpx.AsyncClient(timeout=httpx.Timeout(90, connect=10), trust_env=False) as client:
            try:
                response = await client.post(url, headers={"Authorization": f"Bearer {key}"},
                    json={"model": "image-01", "prompt": prompt, "aspect_ratio": "4:3",
                          "n": 1, "response_format": "base64"})
                response.raise_for_status()
                result = response.json()
                status = result["base_resp"]["status_code"]
                if status != 0:
                    self.log("diary.image_failed", {"model": "image-01", "provider_status": status})
                    return None
                encoded = result["data"]["image_base64"][0]
                if len(encoded) > 16_000_000:
                    raise ValueError("Oversized image")
                raw = base64.b64decode(encoded, validate=True)
                mime = image_mime(raw)
                if mime in {"image/jpeg", "image/png", "image/webp"}:
                    return DownloadedImage(mime, raw)
                raise ValueError("Unsupported image format")
            except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
                self.log("diary.image_failed", {"model": "image-01", "error_type": type(exc).__name__})
                return None

    def supports_reply_planning(self) -> bool:
        try:
            return any(b["model"] in PLANNING_AND_CHECK_MODELS and all(b.values()) for b in self.settings.backends())
        except ValueError:
            return False

    def _image_ready(self, backend):
        return (backend["model"] in IMAGE_MODELS
                and time.monotonic() >= self._image_retry_after.get(backend_identity(backend), 0))

    def supports_image_recognition(self) -> bool:
        try:
            return any(all(backend.values()) and self._image_ready(backend)
                       for backend in self.settings.backends("chat", images=True))
        except ValueError:
            return False

    async def complete(self, messages: list[dict], tools: list[dict] | None = None, purpose: str = "chat") -> dict:
        vision = purpose in VISION_TASKS
        try:
            backend_purpose = "chat" if purpose in FLASH_TASKS | VISION_TASKS | REPLY_TASKS | {"daily_memory"} else purpose
            route = "reply" if purpose in REPLY_TASKS else None
            backends = [backend for backend in self.settings.backends(backend_purpose, images=vision, route=route) if all(backend.values())]
        except ValueError as exc:
            raise BackendUnavailable(str(exc)) from None
        if vision:
            backends = [backend for backend in backends if self._image_ready(backend)]
        elif purpose in FLASH_TASKS:
            if purpose in PLANNING_AND_CHECK_TASKS:
                order = PLANNING_AND_CHECK_MODELS
                # Reuse the official OpenAI account without duplicating its key on disk.
                if not any(b["model"] == LUNA for b in backends):
                    backends += [dict(b, model=LUNA) for b in backends
                                 if backend_identity(b) == ("https://api.openai.com/v1", MINI)]
            else:
                order = FLASH_MODELS
            backends = [backend for model in order for backend in backends if backend["model"] == model]
        else:
            backends = [backend for backend in backends if backend["model"] not in (LUNA, MINI)]
        if not backends:
            raise BackendUnavailable("尚未配置可用模型，请检查 data/models.toml 和对应的密钥环境变量。")

        run_id = current_run.get() if purpose not in FLASH_TASKS | VISION_TASKS else ""
        selected = self._selected.get()
        new_plan = purpose == "reply_text" and messages and messages[-1]["role"] != "tool"
        if run_id and selected and selected[0] == run_id and not new_plan:
            backends.sort(key=lambda backend: backend_identity(backend) != selected[1])

        request_timeout = 600 if purpose == "daily_memory" else 90
        timeout = httpx.Timeout(request_timeout, connect=10)
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            for index, backend in enumerate(backends):
                offered_tools = tools
                if tools and any(tool['function']['name'] == 'view_image' for tool in tools) and not self.supports_image_recognition():
                    offered_tools = [tool for tool in tools if tool['function']['name'] != 'view_image']
                try:
                    async with asyncio.timeout(FLASH_TIMEOUTS.get(purpose, request_timeout)):
                        result = await self._complete(client, backend, messages, offered_tools, purpose)
                except (BackendUnavailable, TimeoutError) as exc:
                    if isinstance(exc, TimeoutError):
                        self.log("model.timeout", {"model": backend["model"], "purpose": purpose})
                    if vision:
                        self._image_retry_after[backend_identity(backend)] = time.monotonic() + IMAGE_RETRY_DELAY
                    if index + 1 < len(backends):
                        self.log("model.fallback", {"model": backend["model"], "next_model": backends[index + 1]["model"]})
                    continue
                if vision:
                    self._image_retry_after.pop(backend_identity(backend), None)
                if run_id:
                    self._selected.set((run_id, backend_identity(backend)))
                return result
        raise BackendUnavailable("配置的模型均请求失败，请检查模型配置或详细调用日志。")

    async def _complete(self, client, backend, messages, tools, purpose):
        prompts = prompt_snapshot(self.repo)
        origin = backend_identity(backend)
        input_messages = []
        for message in messages:
            current = {key: value for key, value in message.items() if key != "_backend"}
            if message.get("_backend") != origin:
                current.pop("reasoning_content", None)
                current.pop("reasoning_details", None)
            if purpose not in VISION_TASKS and has_image(current.get("content")):
                current["content"] = "\n".join(part["text"] for part in current["content"]
                    if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str))
            input_messages.append(current)

        if purpose in MODEL_CONTEXT_TASKS:
            vision_model = self.recent_models.get("vision") if purpose in REPLY_TASKS else None
            context = model_context_prompt(backend["model"], vision_model, prompts)
            if input_messages and input_messages[0]["role"] == "system":
                input_messages[0]["content"] += context
            else:
                input_messages.insert(0, {"role": "system", "content": context.lstrip()})

        payload = {"model": backend["model"], "messages": input_messages, "temperature": 0.65}
        if backend["model"] in IMAGE_MODELS:
            payload.pop("temperature")
            payload["reasoning_split"] = True
            if backend["model"] == "MiniMax-M3.1-Flash":
                payload["reasoning_effort"] = "low"
        elif backend["model"] == GLM_MODEL:
            payload["reasoning_effort"] = "max"
        elif backend["model"] == "glm-5.3-flash":
            payload["reasoning_effort"] = "low"
        elif backend["model"] == MINI:
            payload.pop("temperature")
        elif backend["model"] == "deepseek-flash" and purpose in FLASH_TASKS:
            payload["thinking"] = {"type": "disabled"}
        if tools:
            payload.update(tools=model_tools(tools, prompts), tool_choice="auto")

        luna = backend["model"] == LUNA
        if luna:
            functions = payload.get("tools", [])
            payload = {"model": LUNA, "input": input_messages, "store": False,
                       "reasoning": {"effort": "medium"}}
            if purpose == "reply_update":
                payload["text"] = {"format": {
                    "type": "json_schema", "name": "reply_check", "strict": True,
                    "schema": {"type": "object", "additionalProperties": False, "required": ["action"],
                               "properties": {"action": {"type": "string", "enum": ["keep", "silent"]}}},
                }}
            else:
                payload.update(tool_choice="auto", tools=[
                    {"type": "function", **tool["function"], "strict": False} for tool in functions])

        call_id = uuid.uuid4().hex
        started = time.monotonic()
        self.log("model.request", {"call_id": call_id, "model": backend["model"], "purpose": purpose, "request": payload})
        provider_status = None
        try:
            endpoint = "/responses" if luna else "/chat/completions"
            response = await client.post(backend["base_url"].rstrip("/") + endpoint,
                headers={"Authorization": "Bearer " + backend["api_key"]}, json=payload)
            response.raise_for_status()
            data = response.json()
            if not isinstance(data, dict) or data.get("error"):
                raise ValueError("invalid completion response")
            base_response = data.get("base_resp") or {}
            if isinstance(base_response, dict):
                code = base_response.get("status_code")
                if code not in (None, 0, "0"):
                    provider_status = int(code) if str(code).isdigit() else None
                    raise ValueError("provider request failed")
            if luna:
                data = luna_result(data, tools or [], purpose)
            choice = data["choices"][0]
            message = choice["message"]
            if not isinstance(message, dict) or not {"content", "tool_calls"} & message.keys():
                raise ValueError("invalid completion message")
            stage = model_stage(purpose, tools)
            if stage and self.recent_models.get(stage) != backend["model"]:
                self.recent_models[stage] = backend["model"]
                if self._record_model:
                    self._record_model(stage, backend["model"])
            usage = data.get("usage") or {}
            if not isinstance(usage, dict):
                usage = {}
            details = usage.get("completion_tokens_details") or {}
            if not isinstance(details, dict):
                details = {}
            self.log("model.response", {"call_id": call_id, "model": backend["model"], "purpose": purpose, "response": message,
                "usage": usage, "finish_reason": choice.get("finish_reason"), "elapsed_seconds": round(time.monotonic() - started, 3)})
            return {**message, "_backend": origin, "_meta": {"finish_reason": choice.get("finish_reason"),
                "prompt_tokens": usage.get("prompt_tokens"), "completion_tokens": usage.get("completion_tokens"),
                "reasoning_tokens": details.get("reasoning_tokens")}}
        except (httpx.HTTPError, httpx.InvalidURL, KeyError, ValueError, IndexError, TypeError) as exc:
            failed_response = getattr(exc, "response", None)
            self.log("model.error", {"call_id": call_id, "model": backend["model"], "error_type": type(exc).__name__,
                "http_status": failed_response.status_code if failed_response is not None else None,
                "provider_status": provider_status, "elapsed_seconds": round(time.monotonic() - started, 3)})
            raise BackendUnavailable("模型请求失败") from None
