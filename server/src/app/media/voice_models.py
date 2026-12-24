"""CPU speech models and per-call recognition streams for the voice channel."""

from collections import deque
from pathlib import Path
import threading

RATE = 16000
FRAME_SAMPLES = 512
MAX_UTTERANCE_SAMPLES = RATE * 20
ENROLL_SAMPLES = RATE * 4
CHINESE_ASR = "sherpa-onnx-streaming-zipformer-zh-14M-2023-02-23"
CHINESE_TTS = "sherpa-onnx-vits-zh-ll"
LISTENING = "嗯，我在。"


def chinese_recognizer(root):
    import sherpa_onnx as sherpa

    asr = root / CHINESE_ASR
    files = {}
    for part in ("encoder", "decoder", "joiner"):
        candidates = sorted(asr.glob(part + "-*.int8.onnx")) or sorted(asr.glob(part + "-*.onnx"))
        files[part] = candidates[0] if candidates else None
    tokens = asr / "tokens.txt"
    if not tokens.is_file() or any(file is None for file in files.values()):
        raise FileNotFoundError("语音识别模型目录不完整")
    return sherpa.OnlineRecognizer.from_transducer(
        tokens=str(tokens), sample_rate=RATE, num_threads=1,
        enable_endpoint_detection=False, **{part: str(path) for part, path in files.items()},
    )


class SpeechModels:
    def __init__(self, root: Path):
        import numpy as np
        import sherpa_onnx as sherpa

        self.np, self.sherpa = np, sherpa
        tts = root / CHINESE_TTS
        required = [tts / "model.onnx",
                    tts / "tokens.txt", tts / "lexicon.txt", root / "silero_vad.onnx", root / "speaker.onnx"]
        if any(file is None or not file.is_file() for file in required):
            raise FileNotFoundError("语音模型目录不完整")

        self.recognizer = chinese_recognizer(root)
        self.vad_config = sherpa.VadModelConfig()
        self.vad_config.sample_rate = RATE
        self.vad_config.num_threads = 1
        silero = self.vad_config.silero_vad
        silero.model = str(root / "silero_vad.onnx")
        silero.min_speech_duration = 0.128
        silero.min_silence_duration = 0.40
        silero.max_speech_duration = 20.0
        self.speaker = sherpa.SpeakerEmbeddingExtractor(sherpa.SpeakerEmbeddingExtractorConfig(
            model=str(root / "speaker.onnx"), num_threads=1,
        ))
        self.tts = sherpa.OfflineTts(sherpa.OfflineTtsConfig(
            model=sherpa.OfflineTtsModelConfig(
                vits=sherpa.OfflineTtsVitsModelConfig(
                    model=str(tts / "model.onnx"), tokens=str(tts / "tokens.txt"),
                    lexicon=str(tts / "lexicon.txt"),
                ),
                num_threads=1,
            ),
            rule_fsts=",".join(str(p) for p in sorted(tts.glob("*.fst"))),
            max_num_sentences=1,
        ))
        self.tts_lock = threading.Lock()
        self.speaker_lock = threading.Lock()
        self.listening_audio = self.synthesize(LISTENING)

    def input(self):
        return SpeechInput(self)

    def synthesize(self, text):
        with self.tts_lock:
            audio = self.tts.generate(text, sid=1)
        samples = self.np.asarray(audio.samples, dtype="float32")
        if samples.size and audio.sample_rate != RATE:
            offsets = self.np.arange(round(samples.size * RATE / audio.sample_rate)) * audio.sample_rate / RATE
            samples = self.np.interp(offsets, self.np.arange(samples.size), samples)
        return (self.np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes()

    def embedding(self, audio):
        with self.speaker_lock:
            stream = self.speaker.create_stream()
            stream.accept_waveform(RATE, audio)
            stream.input_finished()
            if not self.speaker.is_ready(stream):
                return None
            vector = self.np.asarray(self.speaker.compute(stream), dtype="float32")
        norm = self.np.linalg.norm(vector)
        return (vector / norm).tolist() if norm > 0 and self.np.isfinite(norm) else None

    def identify(self, audio, profiles):
        if len(audio) < RATE * 1.2 or not profiles:
            return None
        vector = self.embedding(audio)
        if vector is None:
            return None
        scores = sorted(
            ((float(self.np.dot(vector, profile)), name) for name, profile in profiles.items()
             if len(vector) == len(profile)),
            reverse=True,
        )
        if not scores or scores[0][0] < 0.60:
            return None
        if len(scores) > 1 and scores[0][0] - scores[1][0] < 0.08:
            return None
        return scores[0][1]


class SpeechInput:
    def __init__(self, models):
        self.models = models
        self.vad = models.sherpa.VoiceActivityDetector(models.vad_config, buffer_size_in_seconds=25)
        self.pre_roll = deque(maxlen=12)
        self.stream = None
        self.samples = 0

    def _decode(self, waveform):
        self.stream.accept_waveform(RATE, waveform)
        while self.models.recognizer.is_ready(self.stream):
            self.models.recognizer.decode_stream(self.stream)
        self.samples += len(waveform)

    def feed(self, pcm):
        """Return a speech-start edge and, when available, a finalized utterance."""
        np = self.models.np
        waveform = np.frombuffer(pcm, dtype="<i2").astype("float32") / 32768
        self.vad.accept_waveform(waveform)
        started = self.stream is None and self.vad.is_speech_detected()
        if started:
            self.stream = self.models.recognizer.create_stream()
            if self.pre_roll:
                self._decode(np.concatenate(self.pre_roll))
            self.pre_roll.clear()
        if self.stream is None:
            if not self.vad.empty():
                self.vad.pop()
            self.pre_roll.append(waveform)
            return False, None

        self._decode(waveform)
        if self.vad.empty() and self.samples < MAX_UTTERANCE_SAMPLES:
            return started, None
        audio = None
        if not self.vad.empty():
            audio = np.asarray(self.vad.front.samples, dtype="float32")
            self.vad.pop()
        self._decode(np.zeros(FRAME_SAMPLES * 10, dtype="float32"))
        self.stream.input_finished()
        while self.models.recognizer.is_ready(self.stream):
            self.models.recognizer.decode_stream(self.stream)
        text = self.models.recognizer.get_result(self.stream).strip()
        self.stream = None
        self.samples = 0
        return started, (text, audio)
