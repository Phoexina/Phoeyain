from app.storage.repository import person_ref
import json
from app.channels.service import Channels
from app.bot.companion import Companion
from app.core.config import Settings

GROUP = "onebot:group:567890123"


def event(**extra):
    return {"post_type":"message", "self_id":"456789012", "user_id":"123456789", "message_type":"group",
            "group_id":"567890123", "message_id":77,"sender":{"user_id":"123456789", "role":"owner"},
            "message":[{"type":"text","data":{"text":"今天一起喝牛奶"}}], **extra}


def setup(repo, now, fake):
    repo.set_setting("bot_id", "qq:456789012")
    # The configured bot ID must refer to an actual person for outgoing history attribution.
    repo.save_user({"id":"qq:456789012","names":["Phoeyain"],"role":"bot"}, now)
    repo.set_setting("group_wait", 0)
    return Channels(repo, Companion(repo, fake, lambda:now), Settings(data_dir=repo.path.parent), lambda:now)


def record(repo, now, text='我长期从事天文研究。', session='onebot:group:1'):
    return repo.save_memory({'kind': 'short', 'category': 'conversation', 'content': text,
        'subject_id': 'stranger', 'message_role': 'user', 'session_id': session,
        'visibility': 'session', 'source': 'conversation'}, now)


def message(repo, now, i, role="user", session=GROUP):
    return repo.save_memory({"kind": "short", "category": "conversation", "content": f"第{i}条群聊内容",
        "subject_id": "stranger" if role == "user" else "bird", "session_id": session,
        "message_role": role, "visibility": "session", "source": "conversation"}, now)


def tool(name, args, call_id="decision"):
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


def response(mid, text='路过者长期从事天文研究。'):
    return {'tool_calls': [{'function': {'name': 'remember', 'arguments': json.dumps({'entries': [
        {'content': text, 'category': 'person', 'person': person_ref('stranger'), 'evidence_ids': [mid]}]})}}]}
