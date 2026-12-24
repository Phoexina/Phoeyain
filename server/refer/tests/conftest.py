from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app.storage.repository import Repository


@pytest.fixture
def now():
    return datetime(2026, 10, 20, 12, tzinfo=ZoneInfo("Asia/Shanghai"))


@pytest.fixture
def repo(tmp_path, now):
    value = Repository(tmp_path / "phoeyain.db")
    for uid, names, role, external in [
        ("mom", ["Owner", "示例甲"], "owner", "123456789"),
        ("dad", ["Secondary", "示例乙"], "admin", "234567890"),
        ("stranger", ["路过者"], "user", "345678901"),
        ("bird", ["Phoeyain", "小小啾"], "bot", "456789012"),
    ]:
        value.save_user({"id": uid, "names": names, "role": role, "identities": [
            {"platform": "qq", "external_id": external}, {"platform": "wechat", "external_id": "wxid_" + uid}]}, now)
    value.set_setting("owner_id", "mom")
    value.set_setting("bot_id", "bird")
    yield value
    from app.storage.call_log import close
    close(value.log_dir)


@pytest.fixture(autouse=True)
def no_background_daily_extraction(monkeypatch):
    # API tests exercise explicit calls. A real-date background catch-up must not
    # consume their mocked model responses or change their historical fixtures.
    import asyncio
    import app.web.api
    async def idle(*args, **kwargs):
        await asyncio.Event().wait()
    monkeypatch.setattr(app.web.api, 'daily_loop', idle)


class FakeInference:
    def __init__(self, responses=None):
        self.responses = list(responses or [{"content": None, "tool_calls": [{"id": "reply-1", "type": "function",
            "function": {"name": "reply_message", "arguments": '{"text":"妈妈，我在这里。"}'}}]}])
        self.requests = []

    async def complete(self, messages, tools=None, purpose="chat"):
        import copy
        self.requests.append(copy.deepcopy({"messages": messages, "tools": tools}))
        return self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]


@pytest.fixture
def fake():
    return FakeInference()
