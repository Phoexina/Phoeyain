"""Validate output formatting and detect replies repeated across batches."""
import re
from datetime import datetime, timedelta

from app.prompts.tool_docs import REPLY_LINE_LIMIT


def normalize_reply_newlines(text):
    # Treat serialized line breaks as formatting and preserve literal examples and Windows paths.
    tokens = r'```[\s\S]*?```|`[^`\r\n]*`|(?:[A-Za-z]:\\|\\\\)[^\s`]+|(?<!\\)\\(?:r\\)?n'
    return re.sub(tokens, lambda match: '\n' if match[0] in (r'\n', r'\r\n') else match[0], text).strip()


def validated_reply(text):
    text = normalize_reply_newlines(text)
    if not text:
        raise ValueError('回复正文不能为空')
    if sum(1 for line in text.splitlines() if line.strip()) > REPLY_LINE_LIMIT:
        raise ValueError(f'日常回复只发 1～2 条，最多 {REPLY_LINE_LIMIT} 个非空行，请精简后重试')
    return text


def repeats_reply_to_earlier_batch(history, new_message_ids, content, now):
    new_times = [datetime.fromisoformat(row['created_at']) for row in history if row['id'] in new_message_ids]
    if not new_times:
        return False
    parts = [line.strip() for line in content.splitlines() if line.strip()]
    previous = []
    reply_end = None
    for row in reversed(history):
        if row['source'] == 'conversation_silent':
            continue
        if row['message_role'] != 'assistant':
            break
        sent_at = datetime.fromisoformat(row['created_at'])
        if reply_end is None:
            reply_end = sent_at
        previous.extend(line.strip() for line in reversed(row['content'].splitlines()) if line.strip())
        if len(previous) >= len(parts):
            return (max(new_times) <= reply_end and now - sent_at <= timedelta(minutes=5)
                    and parts == previous[::-1])
    return False
