"""Editable prompt catalog and assembled request preview."""

from app.bot.chat_tools import (
    CHAT_RETRY_ACTIVE, CHAT_RETRY_PASSIVE, CHAT_RETRY_PREFIX, CHAT_RETRY_SUFFIX, CHAT_TRIGGER_PROMPTS,
    CHOOSE_CHANNEL_PROMPT, INITIATIVE_PROMPT, OFFICIAL_CHAT_PROMPT,
    OFFICIAL_DISCONNECTED_PROMPT, OFFICIAL_INITIATIVE_PROMPT, WAKE_REVIEW_PROMPT,
    chat_tools, initiative_channel_tool, trigger_prompt,
)
from app.memory.conversation_memory import DAILY_SUMMARY_PROMPT, DAILY_SUMMARY_TOOL, SUMMARY_TOOL, SUMMARY_PROMPT, SUMMARY_RETRY, summary_system_prompt
from app.memory.daily_memory import DAILY_RETRY, EVENT_CONFIRM_PROMPT, EVENT_CONFIRM_TOOL, TOOL as DAILY_TOOL
from app.prompts.daily_prompt import DAILY_MEMORY_PROMPT, daily_system_prompt
from app.memory.daily_diary import DIARY_PROMPT, DIARY_RETRY, DIARY_TOOL
from app.bot.expression_learning import LEARNER_PROMPT
from app.media.image_caption import (CAPTION_ATTACHMENT, CAPTION_PROMPT, CAPTION_TOOL, GAME_SCREENSHOT_GUIDANCE, NATIVE_STICKER_PROMPT,
                            NATIVE_STICKER_TOOL, VIDEO_FRAME_SUFFIX, VIEW_PROMPT, view_messages)
from app.llm.inference import MODEL_CONTEXT_PROMPT, VISION_CONTEXT_PROMPT, model_context_prompt
from app.memory.memory_recall_all import OUTPUT_CHECK_PROMPT, OUTPUT_REWRITE_PROMPT
from app.prompts.context import (
    CHAT_ROUND_TEMPLATE, DESKTOP_RECOVERY_PROMPT, NEW_CHANNEL_HISTORY_PROMPT, GROUP_SILENCE_PROMPT, RELATIONSHIP_PROMPT,
    RULES, SILENT_NOTICE, SLEEP_INTERRUPTION_PROMPT, SOURCE_NOTICE, FORWARDED_MESSAGES_NOTICE, chat_round_prompt,
)
from app.prompts.persona import MOOD_HISTORY_GUIDANCE
from app.bot.pet import AFFINITY_PROMPTS, AFFINITY_TIERS, MOOD_MISSES_ADMINS, MOOD_MISSES_GROUP, MOOD_PROMPTS, MOOD_TIERS
from app.bot.chat_context import CASE_NOTICE, CLASSIFIER_RULES
from app.memory.memory_interpretation import INTERPRETATION_RULES
from app.memory.memory_policy import CURATION_RULES
from app.prompts.tool_docs import MEMORY_CONTEXT_GUIDANCE, TOOL_GUIDES, documented_tools, map_tool_prompts, model_tools, tool_description
from app.bot.reply_planning import (
    ACTIVE_PLAN_SUFFIX, PASSIVE_PLAN_SUFFIX, PLAN_PROMPT, PLAN_TOOL, REJECT_PLAN_TOOL, SILENCE_PLAN_TOOL,
    REPLY_TRUNCATED_PROMPT, REPLY_UPDATE_EDITOR_PROMPT, REPLY_UPDATES_PROMPT, REVIEW_AND_REPLY_PROMPT, SELECT_PROMPT, SELECT_TEMPLATE, WRITE_TEMPLATE,
    planner_system_prompt, selector_input, writer_input,
)


def extra_tool_prompts():
    found = {}
    for tool in [*documented_tools(), PLAN_TOOL, SILENCE_PLAN_TOOL, REJECT_PLAN_TOOL, DAILY_SUMMARY_TOOL,
                 EVENT_CONFIRM_TOOL, CAPTION_TOOL, NATIVE_STICKER_TOOL]:
        name = tool['function']['name']

        def collect(prompt, path):
            if len(path) > 1:
                position = '.'.join(field for field in path[1:-1] if field not in {'properties', 'items'})
                found.setdefault(prompt.key, (f'{name} · {position}', prompt))
            elif name not in TOOL_GUIDES:
                label = 'describe_image · 原生表情包' if prompt.key == 'tool.describe_native_sticker' else name
                found.setdefault(prompt.key, (label, prompt))
            return str(prompt)

        map_tool_prompts(tool, collect)
    return list(found.values())


def prompt_catalog():
    def group(title, *blocks):
        return {"title": title, "blocks": [{"label": label, "prompt": prompt} for label, prompt in blocks]}

    def section(key, title, *blocks):
        return {"id": key, **group(title, *blocks)}

    return [
        {"id": "chat-context", "title": "对话上下文", "groups": [
            group("共用资料说明",
                ("System · 本轮资料", CHAT_ROUND_TEMPLATE),
                ("System · 当前模型", MODEL_CONTEXT_PROMPT), ("System · 识图模型", VISION_CONTEXT_PROMPT),
                ("User · 资料声明", SOURCE_NOTICE), ("User · 未发送记录", SILENT_NOTICE),
                ("System · QQ 合并转发", FORWARDED_MESSAGES_NOTICE)),
            group("场景补充",
                ("System · 发言占比偏高时", GROUP_SILENCE_PROMPT),
                ("System · 主动冒泡", INITIATIVE_PROMPT),
                ("System · 睡醒回看", WAKE_REVIEW_PROMPT),
                ("System · 被叫醒期间", SLEEP_INTERRUPTION_PROMPT),
                ("System · 断线重连", DESKTOP_RECOVERY_PROMPT),
                ("System · 新接入频道", NEW_CHANNEL_HISTORY_PROMPT),
                ("System · QQ 离线共用", OFFICIAL_CHAT_PROMPT),
                ("System · 掉线提醒补充", OFFICIAL_DISCONNECTED_PROMPT),
                ("System · 离线主动发言补充", OFFICIAL_INITIATIVE_PROMPT)),
            group("对话流程",
                ("接话规划 · System", PLAN_PROMPT),
                ("接话规划 · 被动对话补充", PASSIVE_PLAN_SUFFIX),
                ("接话规划 · 主动发言补充", ACTIVE_PLAN_SUFFIX),
                ("接话规划 · 正文输出截断", REPLY_TRUNCATED_PROMPT),
                ("表达筛选 · System", SELECT_PROMPT),
                ("表达筛选 · MaiBot 模板", SELECT_TEMPLATE),
                ("校验与正文 · System", REVIEW_AND_REPLY_PROMPT),
                ("校验与正文 · MaiBot 模板", WRITE_TEMPLATE),
                ("正文撰写 · 新消息补充", REPLY_UPDATES_PROMPT),
                ("Flash · 发送前检查", REPLY_UPDATE_EDITOR_PROMPT)),
        ]},
        section("persona-guidance", "人物与心情", ("权限边界", RULES), ("人物关系与称呼", RELATIONSHIP_PROMPT),
                ("当天自动心情变化", MOOD_HISTORY_GUIDANCE), ("想念群友", MOOD_MISSES_GROUP), ("想念管理员", MOOD_MISSES_ADMINS),
                *((label, MOOD_PROMPTS[minimum]) for minimum, label, _ in MOOD_TIERS),
                *((f'好感度 {minimum}–{AFFINITY_TIERS[index-1][0]-1 if index else 100}', AFFINITY_PROMPTS[minimum])
                  for index, (minimum, _) in enumerate(AFFINITY_TIERS))),
        section("chat-fallback", "对话重试",
                ("User · 重试开头", CHAT_RETRY_PREFIX),
                ("主动发言补充", CHAT_RETRY_ACTIVE),
                ("被动对话补充", CHAT_RETRY_PASSIVE),
                ("重试结尾", CHAT_RETRY_SUFFIX)),
        section("choose-channel", "主动选频道与规划", ("System", CHOOSE_CHANNEL_PROMPT)),
        section("recall-output-check", "跨组回忆输出检查",
                ("Flash · 输出检查", OUTPUT_CHECK_PROMPT), ("正文 · 驳回重写", OUTPUT_REWRITE_PROMPT)),
        section("memory-context", "记忆资料边界",
                ("工具结果 · 记忆资料边界", MEMORY_CONTEXT_GUIDANCE)),
        section("short-memory", "短期摘要", ("System", SUMMARY_PROMPT), ("User · 格式重试", SUMMARY_RETRY)),
        section("long-memory", "长期记忆整理", ("System", DAILY_MEMORY_PROMPT), ("User · 格式重试", DAILY_RETRY),
                ("System · 同日事件复核", EVENT_CONFIRM_PROMPT),
                ("System · 每日更新频道摘要", DAILY_SUMMARY_PROMPT), ("System · 日记", DIARY_PROMPT),
                ("User · 日记格式重试", DIARY_RETRY)),
        section("memory-guidance", "记忆整理共用规则", ("短期与长期 · 资料解释", INTERPRETATION_RULES),
                ("长期 · 内容与权限", CURATION_RULES)),
        section("expression-learning", "夜间表达学习", ("System", LEARNER_PROMPT)),
        section("chat-context-classifier", "语境判断", ("System", CLASSIFIER_RULES), ("语料案例说明", CASE_NOTICE)),
        section("image-caption", "图片、表情包与视频帧识别",
                ("System · 基础识别", CAPTION_PROMPT), ("System · 微信原生表情包", NATIVE_STICKER_PROMPT),
                ("视频帧补充", VIDEO_FRAME_SUFFIX), ("User · 附件编号", CAPTION_ATTACHMENT),
                ("System · 回看原图", VIEW_PROMPT), ("System · 游戏截图共用", GAME_SCREENSHOT_GUIDANCE)),
        section("tool-fields", "工具参数与独立工具", *extra_tool_prompts()),
    ]


def prompt_sections(repo=None):
    sections = prompt_catalog()
    for section in sections:
        for group in section.get('groups', [section]):
            group['blocks'] = [{'label': block['label'], **block['prompt'].editor(repo)} for block in group['blocks']]
    return sections


def editable_prompt(key):
    if key.startswith('tool.') and key[5:] in TOOL_GUIDES:
        return tool_description(key[5:])
    return next((block['prompt'] for section in prompt_catalog() for group in section.get('groups', [section])
                 for block in group['blocks'] if block['prompt'].key == key), None)


def prompt_previews(fixed_prompt, legacy_channel=None, repo=None):
    """Assemble initial requests with named placeholders for conversation data."""
    def request(key, title, system, inputs, tools=(), *, model_context=False, include_vision=False):
        if model_context:
            system += model_context_prompt("{current_model}", "{last_vision_model}" if include_vision else None, repo)
        return {"id": key, "title": title,
                "messages": [{"role": "system", "content": system}, *inputs], "tools": model_tools(tools, repo)}

    def message(content, role="user"):
        return {"role": role, "content": content}

    base = fixed_prompt + chat_round_prompt("{current_time}", "{verified_actor}", legacy_channel,
                                          weekday="{current_weekday}", repo=repo)
    stages = []
    for trigger, title in (
        ("message", "收到消息"), ("group_silence", "收到消息 · 发言占比偏高"),
        ("desktop_recovery", "断线重连"), ("initiative", "主动冒泡"), ("wake_review", "睡醒回看"),
        ("new_channel_history", "新接入频道"), ("sleep_interruption", "被叫醒期间"),
        ("qq_disconnected", "QQ 掉线提醒"), ("official_initiative", "QQ 离线时主动发言"),
    ):
        initiating = trigger in {"initiative", "qq_disconnected", "official_initiative"}
        system = base
        if trigger in CHAT_TRIGGER_PROMPTS:
            system += "\n" + trigger_prompt(trigger, repo)
        elif trigger == "desktop_recovery":
            system += "\n\n" + DESKTOP_RECOVERY_PROMPT.read(repo)
        elif trigger == "new_channel_history":
            system += "\n\n" + NEW_CHANNEL_HISTORY_PROMPT.read(repo)
        elif trigger == "sleep_interruption":
            system += "\n\n" + SLEEP_INTERRUPTION_PROMPT.read(repo)
        silence = "\n\n" + GROUP_SILENCE_PROMPT.read(repo) if trigger == "group_silence" else ""
        writer_tools = chat_tools(planning=False, initiating=initiating, has_images=False)
        inputs = [message("{source_data}"), message("{history_user_envelope}"),
                  message("{history_assistant_envelope}", "assistant"),
                  message("{incoming_server_envelope}" if trigger in {"message", "group_silence", "desktop_recovery", "new_channel_history", "sleep_interruption"} else "{trigger_server_envelope}")]
        stages.append({"id": trigger, "title": title, "requests": [
            request("planner", "接话规划", planner_system_prompt(system, not initiating, repo=repo) + silence, inputs,
                    chat_tools(planning=True, initiating=initiating, has_images=False), model_context=True),
            request("reply-writer", "校验与正文", system + "\n\n" + REVIEW_AND_REPLY_PROMPT.read(repo) + silence, [
                message("{source_data}"),
                message(writer_input("{dialogue}", "{reply_plan}", "{reference_expressions}", "{tool_results}", repo=repo)),
            ], [*writer_tools, REJECT_PLAN_TOOL],
                model_context=True, include_vision=True),
            request("chat-fallback", "直接回复", system + silence, inputs,
                    writer_tools,
                    model_context=True, include_vision=True),
        ]})
    return stages + [{"id": "standalone", "title": "独立任务", "requests": [
        request("expression-select", "表达筛选", SELECT_PROMPT.read(repo),
                [message(selector_input("{context}", "{candidates}", repo=repo))]),
        request("recall-output-check", "跨组回忆输出检查", OUTPUT_CHECK_PROMPT.read(repo),
                [message("{purpose_candidate_and_restricted_memories}")]),
        request("choose-channel", "主动选频道与规划", CHOOSE_CHANNEL_PROMPT.read(repo), [message("{candidate_channels_with_recent_messages_and_people}")], [
            initiative_channel_tool(["{channel_ref}"]),
        ], model_context=True),
        request("short-memory", "短期摘要", summary_system_prompt(False, repo), [message("{authors_and_conversation}")], [SUMMARY_TOOL]),
        request("long-memory", "长期记忆整理", daily_system_prompt(repo), [message("{period_and_records}")], [DAILY_TOOL]),
        request("same-day-event-confirmation", "同日事件复核", EVENT_CONFIRM_PROMPT.read(repo),
                [message("{same_day_events}")], [EVENT_CONFIRM_TOOL]),
        request("daily-summary", "每日更新频道摘要", summary_system_prompt(True, repo),
                [message("{previous_summaries_new_compactions_older_messages_and_recent_messages}")], [DAILY_SUMMARY_TOOL]),
        request("daily-diary", "写日记", DIARY_PROMPT.read(repo), [message("{period_records_and_mood}")], [DIARY_TOOL]),
        request("expression-learning", "夜间表达学习", LEARNER_PROMPT.read(repo), [message("{learning_materials}")]),
        request("image-caption", "基础识图", CAPTION_PROMPT.read(repo) + GAME_SCREENSHOT_GUIDANCE.read(repo),
                [message([{"type": "text", "text": CAPTION_ATTACHMENT.render(repo, image_id="{image_id}")}, "{image}"])], [CAPTION_TOOL], model_context=True),
        request("native-sticker-caption", "微信原生表情包识别", NATIVE_STICKER_PROMPT.read(repo),
                [message([{"type": "text", "text": CAPTION_ATTACHMENT.render(repo, image_id="{image_id}")}, "{image}"])], [NATIVE_STICKER_TOOL], model_context=True),
        request("video-caption", "视频帧识别", CAPTION_PROMPT.read(repo) + GAME_SCREENSHOT_GUIDANCE.read(repo) + VIDEO_FRAME_SUFFIX.render(repo, label="{video_label}"),
                [message([{"type": "text", "text": CAPTION_ATTACHMENT.render(repo, image_id="{image_id}")}, "{video_frame}"])], [CAPTION_TOOL], model_context=True),
        request("image-view", "回看原图", VIEW_PROMPT.read(repo) + GAME_SCREENSHOT_GUIDANCE.read(repo),
                view_messages(["{images}"], ["{recent_texts}"], repo)[1:], model_context=True),
    ]}]
