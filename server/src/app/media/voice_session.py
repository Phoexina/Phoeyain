"""An authenticated, full-duplex PCM call that submits finalized text to a channel."""

import asyncio
import json
import logging
import re
from contextlib import suppress

from fastapi import HTTPException, WebSocketDisconnect

from app.llm.inference import BackendUnavailable
from app.core.security import SecurityError
from app.media.voice_models import ENROLL_SAMPLES, FRAME_SAMPLES, LISTENING, RATE

log = logging.getLogger(__name__)
CHUNK_SAMPLES = 1024
VOICE_LABEL = re.compile(r"[\w· -]{1,24}")
SPEECH_SENTENCE = re.compile(r"[^。！？!?；;\n]+[。！？!?；;]?")
MAX_PROFILES = 8


class VoiceCall:
    def __init__(self, socket, models, repo, actor_id, authorize, submit, *, is_awake):
        self.socket = socket
        self.models = models
        self.repo = repo
        self.profile_key = f"voice.profiles.campplus.{actor_id}"
        self.authorize = authorize
        self.submit = submit
        self.is_awake = is_awake
        self.input = models.input()
        self.send_lock = asyncio.Lock()
        self.turns = asyncio.Queue(maxsize=4)
        self.turn = 0
        self.playback = None
        self.speaking = False
        self.ack_started = None
        self.enrollment = None
        self.enrollment_audio = []

    async def event(self, event_type, **fields):
        async with self.send_lock:
            await self.socket.send_json({"type": event_type, **fields})

    async def invalidate(self):
        self.turn += 1
        if self.playback:
            self.playback.cancel()
        await self.event("playback.stop", turn=self.turn)

    async def playback_frame(self, turn, frame):
        async with self.send_lock:
            if turn != self.turn:
                return False
            await self.socket.send_bytes(frame)
            return True

    async def play(self, turn, text, kind):
        if turn != self.turn or self.speaking:
            return
        sentences = [piece.strip() for match in SPEECH_SENTENCE.finditer(text[:4000])
                     for piece in (match.group(),) if piece.strip()]
        started = False
        loop = asyncio.get_running_loop()
        playback_end = loop.time()
        for sentence in sentences:
            for offset in range(0, len(sentence), 100):
                part = sentence[offset:offset + 100]
                audio = (self.models.listening_audio if part == LISTENING else
                         await asyncio.to_thread(self.models.synthesize, part))
                if turn != self.turn or self.speaking:
                    return
                if not audio:
                    continue
                if not started:
                    if kind == "acknowledgement":
                        self.ack_started = turn
                    await self.event("playback.start", turn=turn, kind=kind)
                    started = True
                for index in range(0, len(audio), CHUNK_SAMPLES * 2):
                    frame = audio[index:index + CHUNK_SAMPLES * 2]
                    # Limit queued audio to about 125 ms on the client.
                    now = loop.time()
                    await asyncio.sleep(max(0, playback_end - now - 0.125))
                    if not await self.playback_frame(turn, frame):
                        return
                    playback_end = max(playback_end, now) + len(frame) / (2 * RATE)
        if started:
            await asyncio.sleep(max(0, playback_end - loop.time()))
            if turn == self.turn:
                await self.event("playback.end", turn=turn, kind=kind)

    async def acknowledge(self, turn):
        await asyncio.sleep(0.25)
        if self.is_awake():
            await self.play(turn, LISTENING, "acknowledgement")

    async def process_turns(self):
        while True:
            turn, text, ack = await self.turns.get()
            try:
                self.authorize()
                result = await self.submit(text)
                if turn != self.turn or self.speaking:
                    continue
                if not ack.done() and (self.ack_started != turn or not result.get("reply")):
                    ack.cancel()
                    with suppress(asyncio.CancelledError):
                        await ack
                    if self.ack_started == turn:
                        await self.event("playback.stop", turn=turn)
                else:
                    # Finish any acknowledgement already in flight before playing the reply.
                    await asyncio.gather(ack, return_exceptions=True)
                if result.get("reply") and turn == self.turn and not self.speaking:
                    self.playback = asyncio.create_task(self.play(turn, result["reply"], "reply"))
                    outcomes = await asyncio.gather(self.playback, return_exceptions=True)
                    if isinstance(outcomes[0], Exception):
                        raise outcomes[0]
                if turn == self.turn:
                    await self.event("turn.complete", turn=turn, decision=result["decision"])
            except (BackendUnavailable, SecurityError, HTTPException, ValueError):
                if turn == self.turn:
                    await self.event("turn.error", turn=turn, message="频道暂时无法回复")
            except Exception:
                log.exception("Voice response delivery failed")
                if turn == self.turn:
                    await self.event("turn.error", turn=turn, message="语音回复处理失败")
            finally:
                if not ack.done():
                    ack.cancel()
                await asyncio.gather(ack, return_exceptions=True)
                self.turns.task_done()

    async def enrollment_segment(self, audio):
        if audio is not None and len(audio):
            self.enrollment_audio.append(audio)
        samples = sum(map(len, self.enrollment_audio))
        if samples < ENROLL_SAMPLES:
            await self.event("enrollment.progress", seconds=round(samples / RATE, 1))
            return
        speech = self.models.np.concatenate(self.enrollment_audio)[:ENROLL_SAMPLES * 2]
        vector = await asyncio.to_thread(self.models.embedding, speech)
        name = self.enrollment
        self.enrollment = None
        self.enrollment_audio.clear()
        if vector is None:
            await self.event("enrollment.error", message="声纹提取失败，请重新录制")
            return
        profiles = self.repo.get_setting(self.profile_key, {})
        profiles[name] = vector
        self.repo.set_setting(self.profile_key, profiles)
        await self.event("enrollment.saved", label=name, labels=sorted(profiles))

    async def handle_audio(self, frame):
        if len(frame) != FRAME_SAMPLES * 2:
            raise ValueError("每个音频帧必须是 512 个 PCM16 采样")
        started, final = await asyncio.to_thread(self.input.feed, frame)
        if started:
            self.speaking = True
            await self.invalidate()
            await self.event("speech.start", turn=self.turn)
        if final is None:
            return
        self.speaking = False
        text, audio = final
        if self.enrollment:
            await self.enrollment_segment(audio)
        elif text:
            profiles = self.repo.get_setting(self.profile_key, {})
            speaker = (await asyncio.to_thread(self.models.identify, audio, profiles)
                       if audio is not None else None)
            await self.event("speech.final", turn=self.turn, text=text, speaker=speaker)
            try:
                if self.turns.full():
                    raise asyncio.QueueFull
                ack = asyncio.create_task(self.acknowledge(self.turn))
                self.playback = ack
                self.turns.put_nowait((self.turn, text, ack))
            except asyncio.QueueFull:
                await self.event("turn.error", turn=self.turn, message="频道繁忙，这句话未提交")

    async def control(self, message):
        if len(message) > 1024:
            raise ValueError("语音控制消息过大")
        data = json.loads(message)
        if not isinstance(data, dict):
            raise ValueError("语音控制消息无效")
        self.authorize()
        action = data.get("type")
        profiles = self.repo.get_setting(self.profile_key, {})
        if action in {"enrollment.begin", "enrollment.delete"}:
            label = data.get("label")
            if not isinstance(label, str) or not VOICE_LABEL.fullmatch(label.strip()):
                raise ValueError("声纹名称须为 1 至 24 个普通字符")
            label = label.strip()
            if action == "enrollment.delete":
                profiles.pop(label, None)
                self.repo.set_setting(self.profile_key, profiles)
                await self.event("enrollment.labels", labels=sorted(profiles))
            else:
                if self.speaking or (label not in profiles and len(profiles) >= MAX_PROFILES):
                    await self.event("enrollment.error", message="请在安静时录制，最多登记八个声纹")
                    return
                await self.invalidate()
                self.enrollment = label
                self.enrollment_audio.clear()
                await self.event("enrollment.started", label=label)
        elif action == "enrollment.cancel":
            self.enrollment = None
            self.enrollment_audio.clear()
            await self.event("enrollment.labels", labels=sorted(profiles))
        else:
            raise ValueError("不支持的语音控制消息")

    async def run(self):
        await self.event("ready", sample_rate=RATE, frame_samples=FRAME_SAMPLES,
                         labels=sorted(self.repo.get_setting(self.profile_key, {})))
        worker = asyncio.create_task(self.process_turns())
        try:
            loop = asyncio.get_running_loop()
            deadline = loop.time() + 15
            while True:
                packet = await asyncio.wait_for(self.socket.receive(), timeout=30)
                if packet["type"] == "websocket.disconnect":
                    return
                if loop.time() >= deadline:
                    self.authorize()
                    deadline = loop.time() + 15
                if packet.get("bytes") is not None:
                    await self.handle_audio(packet["bytes"])
                elif packet.get("text") is not None:
                    await self.control(packet["text"])
        except (HTTPException, ValueError, TimeoutError):
            with suppress(RuntimeError, WebSocketDisconnect):
                await self.socket.close(code=1008)
        except WebSocketDisconnect:
            pass
        finally:
            worker.cancel()
            if self.playback:
                self.playback.cancel()
            await asyncio.gather(worker, *([self.playback] if self.playback else []), return_exceptions=True)
