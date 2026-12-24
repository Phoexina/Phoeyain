import asyncio
import json

import httpx
import pytest

from app.core.config import Settings
from app.llm.inference import BackendUnavailable, Inference, LUNA, MINI, luna_input


def configured(tmp_path, queues, names=("first", "second", "writer", "camera")):
    entries = "".join(
        f'\n[[models]]\nmodel="{name}"\nbase_url="https://example.invalid/v1"\napi_key="test"\n'
        for name in names
    )
    (tmp_path / "models.toml").write_text(queues + entries, encoding="utf8")
    instance = Inference(Settings(data_dir=tmp_path))
    instance.log = lambda *_: None
    return instance


QUEUES = """
flash_models = ["first", "second"]
reply_models = ["writer"]
image_models = ["camera"]
"""


@pytest.mark.parametrize("purpose,expected", [
    *[(p, ["first", "second"]) for p in ("choose_channel", "reply_plan", "reply_update",
       "expression_select", "expression_learning", "recall_output_check", "chat_context")],
    *[(p, ["writer"]) for p in ("reply_text", "chat_reply", "chat", "daily_memory")],
    *[(p, ["camera"]) for p in ("image_caption", "image_view")],
])
def test_fallback_stays_in_queue(tmp_path, purpose, expected):
    instance = configured(tmp_path, QUEUES)
    assert instance.supports_reply_planning() and instance.supports_image_recognition()
    attempts = []

    async def fail(client, backend, messages, tools, task):
        attempts.append(backend["model"])
        raise BackendUnavailable("simulated")

    instance._complete = fail
    with pytest.raises(BackendUnavailable):
        asyncio.run(instance.complete([], purpose=purpose))
    assert attempts == expected
    assert instance.supports_image_recognition() == ("camera" not in expected)


def test_default_flash_preserves_planning_order(tmp_path):
    names = ("deepseek-flash", "glm-5.3-flash", "MiniMax-M3.1-Flash", MINI, LUNA)
    instance = configured(tmp_path, "", names)
    assert [b["model"] for b in instance.settings.backends(route="flash")] == list(reversed(names))


def test_explicit_queue_does_not_add_luna_or_enable_empty_vision(tmp_path):
    instance = configured(tmp_path, f'flash_models=["{MINI}"]\nimage_models=[]', (MINI,))
    path = tmp_path / "models.toml"
    path.write_text(path.read_text().replace("example.invalid", "api.openai.com"))
    assert [b["model"] for b in instance.settings.backends(route="flash")] == [MINI]
    assert not instance.supports_image_recognition()


@pytest.mark.parametrize("purpose,content", [
    ("expression_select", '{"selected_ids":[1]}'),
    ("expression_learning", '{"expressions":[]}'),
    ("recall_output_check", '{"approved":true}'),
    ("reply_update", '{"action":"silent"}'),
])
def test_luna_text_tasks(tmp_path, purpose, content):
    instance = configured(tmp_path, "", (LUNA,))
    def send(request):
        body = json.loads(request.content)
        assert request.url.path == "/v1/responses"
        assert "tools" not in body and "tool_choice" not in body
        return httpx.Response(200, json={"status":"completed", "output":[
            {"type":"message", "content":[{"type":"output_text","text":content}]}]})

    async def execute():
        async with httpx.AsyncClient(transport=httpx.MockTransport(send)) as client:
            return await instance._complete(client, instance.settings.backends(route="flash")[0],
                [{"role":"user","content":"test"}], None, purpose)
    assert asyncio.run(execute())["content"] == content
    assert instance.recent_models == {"planner": LUNA}


def test_responses_preserves_images_and_tool_history():
    items = luna_input([
        {"role":"user","content":[{"type":"image_url","image_url":{"url":"image"}}]},
        {"role":"assistant","tool_calls":[{"id":"a","function":{"name":"recall","arguments":"{}"}}]},
        {"role":"tool","tool_call_id":"a","content":"result"},
    ])
    assert items[0]["content"][0]["type"] == "input_image"
    assert items[1]["call_id"] == items[2]["call_id"] == "a"
    assert items[2]["output"] == "result"
