"""Verify the two independently distributed messaging packages interoperate."""
from pathlib import Path
import runpy

import pytest

from messaging import commands, protocol


CLI = Path(__file__).resolve().parents[3] / "cli/src/messaging"
pytestmark = pytest.mark.skipif(not CLI.parent.parent.exists(), reason="Server-only checkout")


@pytest.mark.parametrize("platform,channel", [("qq", "123456"), ("wechat", "123456@chatroom")])
def test_received_message_contract(platform, channel):
    client = runpy.run_path(str(CLI / "protocol.py"))
    assert client["PLATFORMS"] == protocol.PLATFORMS
    message = dict(schema=client["SCHEMA"], type="message", platform=platform, account_id="123456",
                   author_id="234567", channel_id=channel, channel_kind="group", message_id="example",
                   time="2026-01-01T12:00:00+08:00", content="hello")
    assert protocol.validate_message(client["validate_message"](message)) == message
    for validate in (client["validate_message"], protocol.validate_message):
        with pytest.raises(ValueError):
            validate({**message, "author_id": ""})


@pytest.mark.parametrize("action,key", [("send_group_msg", "group_id"), ("send_private_msg", "user_id")])
def test_qq_reply_roundtrip(action, key):
    client = runpy.run_path(str(CLI / "commands.py"))
    request = {"action": action, "echo": "test", "params": {
        key: 123456, "message": [{"type": "text", "data": {"text": "hello"}}]}}
    wire = commands.command_from_legacy("qq", request)
    assert client["qq_native_command"](wire) == request
