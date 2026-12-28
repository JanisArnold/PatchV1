"""Speech recognition behind one interface: `await stt.transcribe(pcm)`.

The engine is a config string, "<engine>:<model>", so the Phase 1 decision
(and any later swap, once real clips show how each engine handles a real
voice) is one line:

    parakeet:nemo-parakeet-tdt-0.6b-v2   the default, fastest on the NAS
    faster-whisper:base.en               needs half the memory
    moonshine:SMALL_STREAMING            also MEDIUM_STREAMING
    none                                 typed input only, for testing
    http:<model>                         any OpenAI-compatible
                                         /v1/audio/transcriptions endpoint;
                                         needs PATCH_STT_URL

The local ones run in-process. Moonshine needs requirements-engines.txt. Input is always 16 kHz mono s16le, as the protocol
sends it.
"""
from __future__ import annotations

import asyncio
import io
import wave
from pathlib import Path

import aiohttp
import numpy as np

from core.protocol import CAPTURE_RATE
from core.services.onnx import session_options

MIN_BYTES = CAPTURE_RATE * 2 // 5  # under 0.2 s, nothing was said
# Below this peak (full scale is 1) there is no voice, only a quiet room.
# Recognisers invent words for silence: Moonshine hears "you" in it.
MIN_PEAK = 0.01


class STT:
    """Also the engine called "none": it never hears anything."""

    async def transcribe(self, pcm: bytes) -> str:
        return ""


class LocalSTT(STT):
    """An in-process engine: subclasses map float32 samples to text."""

    def run(self, audio: np.ndarray) -> str:
        raise NotImplementedError

    async def transcribe(self, pcm: bytes) -> str:
        if len(pcm) < MIN_BYTES:
            return ""
        audio = np.frombuffer(pcm, np.int16).astype(np.float32) / 32768
        if np.abs(audio).max() < MIN_PEAK:
            return ""
        return (await asyncio.to_thread(self.run, audio)).strip()


class FasterWhisperSTT(LocalSTT):
    def __init__(self, model: str, cache_dir: Path):
        from faster_whisper import WhisperModel
        self.model = WhisperModel(model, device="cpu", compute_type="int8",
                                  cpu_threads=4,
                                  download_root=str(cache_dir / "whisper"))

    def run(self, audio: np.ndarray) -> str:
        segments, _ = self.model.transcribe(
            audio, language="en", beam_size=1, without_timestamps=True,
            condition_on_previous_text=False)
        # Whisper invents words for silence ("Thank you."). It also says how
        # likely it is that nobody spoke, so believe that.
        return " ".join(s.text.strip() for s in segments
                        if s.no_speech_prob < 0.6)


class MoonshineSTT(LocalSTT):
    def __init__(self, arch: str, cache_dir: Path):
        from moonshine_voice import Transcriber, get_model_for_language
        from moonshine_voice.moonshine_api import ModelArch
        path, model_arch = get_model_for_language(
            "en", ModelArch[arch], cache_root=cache_dir / "moonshine")
        self.model = Transcriber(model_path=path, model_arch=model_arch)

    def run(self, audio: np.ndarray) -> str:
        result = self.model.transcribe_without_streaming(
            audio.tolist(), CAPTURE_RATE)
        return " ".join(line.text.strip() for line in result.lines)


class ParakeetSTT(LocalSTT):
    def __init__(self, model: str):
        import onnx_asr
        # All four cores: the model has nothing to do until this is done.
        options = session_options(4)
        if not _has_vnni():
            # Without VNNI, int8 products overflow and the model hears
            # nothing at all: every transcript is empty, with no error. This
            # is slower but correct. The N100 has VNNI; older PCs do not.
            options.add_session_config_entry("session.x64quantprecision", "1")
        self.model = onnx_asr.load_model(model, quantization="int8",
                                         sess_options=options)

    def run(self, audio: np.ndarray) -> str:
        return self.model.recognize(audio, sample_rate=CAPTURE_RATE)


def _has_vnni() -> bool:
    try:
        return "vnni" in Path("/proc/cpuinfo").read_text()
    except OSError:
        return False  # not Linux: take the safe path


class HttpSTT(STT):
    def __init__(self, model: str, url: str):
        if not url:
            raise ValueError("PATCH_STT=http:... needs PATCH_STT_URL")
        self.model, self.url = model, url

    async def transcribe(self, pcm: bytes) -> str:
        if len(pcm) < MIN_BYTES:
            return ""
        form = aiohttp.FormData()
        form.add_field("file", to_wav(pcm), filename="utterance.wav",
                       content_type="audio/wav")
        form.add_field("model", self.model)
        form.add_field("language", "en")
        timeout = aiohttp.ClientTimeout(total=30)
        async with aiohttp.ClientSession(timeout=timeout) as http:
            async with http.post(self.url + "/v1/audio/transcriptions",
                                 data=form) as r:
                r.raise_for_status()
                return (await r.json()).get("text", "").strip()


def to_wav(pcm: bytes, rate: int = CAPTURE_RATE) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


def make_stt(spec: str, url: str, cache_dir: Path) -> STT:
    engine, _, model = spec.partition(":")
    if engine == "faster-whisper":
        return FasterWhisperSTT(model or "base.en", cache_dir)
    if engine == "moonshine":
        return MoonshineSTT(model or "SMALL_STREAMING", cache_dir)
    if engine == "parakeet":
        return ParakeetSTT(model or "nemo-parakeet-tdt-0.6b-v2")
    if engine == "none":
        return STT()
    if engine == "http":
        return HttpSTT(model, url)
    raise ValueError(f"unknown STT engine {engine!r} in PATCH_STT={spec!r}")
