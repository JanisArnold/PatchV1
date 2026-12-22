"""Speech synthesis behind one interface: `tts.rate` and
`await tts.synthesize(text)` returning mono s16le PCM at that rate.

In-process, because it is the most latency-sensitive step of the turn and a
separate service would add a protocol and a network hop. Config string
"<engine>:<voice>":

    piper:en_US-lessac-medium     22.05 kHz; V0's voice

Kokoro is added here if the Phase 1 benchmark says the N100 can afford it.
"""
from __future__ import annotations

import asyncio
from pathlib import Path


class TTS:
    rate: int

    async def synthesize(self, text: str) -> bytes:
        raise NotImplementedError


class PiperTTS(TTS):
    def __init__(self, voice: str, cache_dir: Path):
        from piper import PiperVoice
        from piper.download_voices import download_voice
        d = cache_dir / "piper"
        d.mkdir(parents=True, exist_ok=True)
        if not (d / f"{voice}.onnx").exists():
            download_voice(voice, d)
        self.voice = PiperVoice.load(d / f"{voice}.onnx")
        self.rate = self.voice.config.sample_rate

    def _run(self, text: str) -> bytes:
        return b"".join(c.audio_int16_bytes for c in self.voice.synthesize(text))

    async def synthesize(self, text: str) -> bytes:
        return await asyncio.to_thread(self._run, text)


def make_tts(spec: str, cache_dir: Path) -> TTS:
    engine, _, voice = spec.partition(":")
    if engine == "piper":
        return PiperTTS(voice or "en_US-lessac-medium", cache_dir)
    raise ValueError(f"unknown TTS engine {engine!r} in PATCH_TTS={spec!r}")
