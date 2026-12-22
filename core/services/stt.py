"""Speech recognition behind one interface: `await stt.transcribe(pcm)`.

The engine is a config string, "<engine>:<model>", so the Phase 1 decision
(and any later swap, once real clips show how each engine handles a real
voice) is one line:

    faster-whisper:base.en    in-process, CPU int8
    http:<model>              OpenAI-compatible /v1/audio/transcriptions,
                              e.g. the stt container; needs PATCH_STT_URL

Input is always 16 kHz mono s16le, as the protocol sends it.
"""
from __future__ import annotations

import asyncio
import io
import wave
from pathlib import Path

import numpy as np

from core.protocol import CAPTURE_RATE


class STT:
    async def transcribe(self, pcm: bytes) -> str:
        raise NotImplementedError


class FasterWhisperSTT(STT):
    def __init__(self, model: str, cache_dir: Path):
        from faster_whisper import WhisperModel
        self.model = WhisperModel(model, device="cpu", compute_type="int8",
                                  download_root=str(cache_dir / "whisper"))

    def _run(self, pcm: bytes) -> str:
        audio = np.frombuffer(pcm, np.int16).astype(np.float32) / 32768
        segments, _ = self.model.transcribe(
            audio, language="en", beam_size=1, vad_filter=False,
            condition_on_previous_text=False)
        return " ".join(s.text.strip() for s in segments).strip()

    async def transcribe(self, pcm: bytes) -> str:
        if len(pcm) < CAPTURE_RATE // 5 * 2:  # under 0.2 s: nothing said
            return ""
        return await asyncio.to_thread(self._run, pcm)


class HttpSTT(STT):
    def __init__(self, model: str, url: str):
        if not url:
            raise ValueError("PATCH_STT=http:... needs PATCH_STT_URL")
        self.model, self.url = model, url

    async def transcribe(self, pcm: bytes) -> str:
        import aiohttp
        form = aiohttp.FormData()
        form.add_field("file", to_wav(pcm), filename="utterance.wav",
                       content_type="audio/wav")
        form.add_field("model", self.model)
        form.add_field("language", "en")
        async with aiohttp.ClientSession() as http:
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
    if engine == "http":
        return HttpSTT(model, url)
    raise ValueError(f"unknown STT engine {engine!r} in PATCH_STT={spec!r}")
