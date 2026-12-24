import asyncio
import json

import pytest
from websockets.asyncio.server import serve

from desktop_gateway.gateway import Link, decode, inbound, outbound, relay_once, validate_url, load_config


def link(channel="onebot"):
    return Link(channel, "ws://127.0.0.1:8710/channels/" + channel,
                "ws://127.0.0.1:3001", "server-secret", "local-secret", "123456780")


def test_transport_configuration_requires_tls_or_loopback_and_separate_tokens(tmp_path):
    assert validate_url("wss://companion.example")
    for url in ("ws://example.com", "ws://127.0.0.1/?token=secret", "ws://user:secret@localhost", "https://localhost"):
        with pytest.raises(ValueError):
            validate_url(url)
    with pytest.raises(ValueError):
        validate_url("wss://remote.example", local=True)
    with pytest.raises(ValueError):
        Link("onebot", "ws://localhost", "ws://localhost", "", "local", "123456780")
    assert "server-secret" not in repr(link())
    config = tmp_path / "desktop.toml"
    config.write_text('[server]\nurl="ws://localhost:18710"\ntoken="server"\n'
                      '[qq]\nenabled=true\nurl="ws://localhost:3001"\ntoken="local"\nbot_id="123456780"\n', encoding="utf-8")
    assert load_config(config)[0].channel == "onebot"


def test_events_and_commands_cannot_cross_transport_boundaries():
    qq = link()
    for action in ('get_status', 'get_login_info'):
        assert outbound(qq, {'action': action, 'params': {}, 'echo': 'qq-health:' + 'a' * 32})
        assert not outbound(qq, {'action': action, 'params': {'anything': 1}, 'echo': 'qq-health:' + 'a' * 32})
    assert not outbound(qq, {'action': 'get_status', 'params': {}, 'echo': 'untrusted'})
    assert not inbound(qq, {"post_type": "meta_event"})
    assert not inbound(qq, {"post_type": "message_sent", "self_id": 123456780})
    assert inbound(qq, {"post_type": "message", "self_id": 123456780, "message_type": "private"})
    with pytest.raises(ValueError):
        inbound(qq, {"post_type": "message", "self_id": 999999998})
    assert not outbound(qq, {"action": "delete_msg", "params": {"message_id": 1}})
    assert not outbound(qq, {"action": "send_private_msg", "params": {"user_id": 123456789, "message": "[CQ:image,file=x]"}})
    assert not outbound(qq, {"action": "send_private_msg", "params": {"user_id": 123456789, "message": [{"type": "image", "data": {"file": "x"}}]}})
    with pytest.raises(ValueError):
        decode('[]')
    assert outbound(link("wechat"), {"type": "send_text", "target_id": "wxid_test", "text": "hello", "seq": 1})
    assert not outbound(link("wechat"), {"type": "shell", "target_id": "wxid_test", "text": "hello"})


def test_real_websocket_relay_headers_identity_text_and_disconnect():
    async def run():
        delivered = asyncio.Event()
        event = {"post_type": "message", "self_id": 123456780, "user_id": 123456789,
                 "message_id": 10, "message_type": "group", "group_id": 567890123,
                 "message": [{"type": "reply", "data": {"id": "-123"}}, {"type": "text", "data": {"text": "hello"}}, {"type": "image", "data": {"file": "group-image.png"}}]}
        image_query = {"action": "get_image", "params": {"file": "group-image.png"}, "echo": "qq-image:" + "b" * 32}
        image_reply = {"status": "ok", "retcode": 0, "data": {"url": "https://gchat.qpic.cn/new-image"}, "echo": image_query["echo"]}
        quote_query = {"action": "get_msg", "params": {"message_id": -123}, "echo": "qq-quote:" + "c" * 32}
        quote_reply = {"status": "ok", "retcode": 0, "data": {"message_id": -123}, "echo": quote_query['echo']}
        command = {"action": "send_group_msg", "echo": "qq-send:" + "a" * 32, "params": {"group_id": 567890123,
                   "message": [{"type": "text", "data": {"text": "[CQ:at,qq=all] plain text"}}]}}
        receipt = {"status": "ok", "retcode": 0, "data": {"message_id": 1}, "echo": command["echo"]}

        async def local(ws):
            assert ws.request.headers["Authorization"] == "Bearer local-secret"
            await ws.send(json.dumps({"post_type": "message", "self_id": 999999998}))
            await ws.send(json.dumps(event))
            assert json.loads(await ws.recv()) == image_query
            await ws.send(json.dumps(image_reply))
            assert json.loads(await ws.recv()) == quote_query
            await ws.send(json.dumps(quote_reply))
            received = json.loads(await ws.recv())
            assert received == command  # The disallowed command must never reach SnowLuma.
            await ws.send(json.dumps(receipt))
            await ws.wait_closed()

        async def server(ws):
            assert ws.request.headers["Authorization"] == "Bearer server-secret"
            assert ws.request.path == "/channels/onebot"
            assert json.loads(await ws.recv()) == event
            await ws.send(json.dumps({**image_query, "params": {"file": "unobserved.png"}}))
            await ws.send(json.dumps(image_query))
            assert json.loads(await ws.recv()) == image_reply
            await ws.send(json.dumps({**quote_query, 'params': {'message_id': 987}}))
            await ws.send(json.dumps(quote_query))
            assert json.loads(await ws.recv()) == quote_reply
            await ws.send(json.dumps({"action": "delete_msg", "params": {"message_id": 10}}))
            await ws.send(json.dumps(command))
            assert json.loads(await ws.recv()) == receipt
            delivered.set()
            await ws.close()

        async with serve(local, "127.0.0.1", 0) as ls, serve(server, "127.0.0.1", 0) as rs:
            lp, rp = ls.sockets[0].getsockname()[1], rs.sockets[0].getsockname()[1]
            cfg = Link("onebot", f"ws://127.0.0.1:{rp}/channels/onebot", f"ws://127.0.0.1:{lp}",
                       "server-secret", "local-secret", "123456780")
            await asyncio.wait_for(relay_once(cfg), 5)
            assert delivered.is_set()

    asyncio.run(run())
