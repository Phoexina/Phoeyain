"""Recognize a WeChat voice note using the server's local speech model."""
import asyncio
import logging

from app.media.voice_models import RATE, chinese_recognizer
from messaging.protocol import decode_voice_audio

LOG = logging.getLogger(__name__)
TRANSCRIBED = '[语音转写] '


class WeChatVoiceTranscriber:
    def __init__(self, root):
        self.root = root
        self.recognizer = None
        self.worker = None

    def transcribe(self, encoded):
        import numpy as np
        import pysilk

        pcm = pysilk.decode(decode_voice_audio(encoded), sample_rate=RATE)
        if not pcm or len(pcm) % 2 or len(pcm) > 65 * RATE * 2:
            raise ValueError('Invalid WeChat voice duration')
        if self.recognizer is None:
            self.recognizer = chinese_recognizer(self.root)
        recognizer = self.recognizer
        stream = recognizer.create_stream()
        samples = np.frombuffer(pcm, dtype='<i2').astype('float32') / 32768.0
        for offset in range(0, len(samples), RATE):
            stream.accept_waveform(RATE, samples[offset:offset + RATE])
            while recognizer.is_ready(stream):
                recognizer.decode_stream(stream)
        stream.accept_waveform(RATE, np.zeros(RATE // 2, dtype='float32'))
        stream.input_finished()
        while recognizer.is_ready(stream):
            recognizer.decode_stream(stream)
        return ' '.join(recognizer.get_result(stream).split())[:1800]

    async def recognize(self, encoded):
        try:
            async with asyncio.timeout(12):
                # A timed-out worker keeps its slot until native decoding returns.
                while self.worker is not None and not self.worker.done():
                    await asyncio.wait({self.worker})
                self.worker = asyncio.create_task(asyncio.to_thread(self.transcribe, encoded))
                self.worker.add_done_callback(self.report_error)
                text = await asyncio.shield(self.worker)
        except TimeoutError:
            return '[语音：转写超时]'
        except (ImportError, ValueError, OSError, RuntimeError):
            return '[语音：转写失败]'
        return TRANSCRIBED + text if text else '[语音：未识别出内容]'

    @staticmethod
    def report_error(task):
        if not task.cancelled() and (error := task.exception()) is not None:
            LOG.warning('WeChat voice recognition failed: %s', type(error).__name__)
