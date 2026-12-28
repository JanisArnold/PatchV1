"""Speech synthesis behind one interface: `tts.rate` and
`await tts.synthesize(text)` returning mono s16le PCM at that rate.

In-process, because it is the most latency-sensitive step of the turn and a
separate service would add a protocol and a network hop. Config string
"<engine>:<voice>":

    piper:en_GB-northern_english_male-medium   the default; very fast
    kokoro:af_heart               24 kHz; nicer, and maybe too slow for the
                                  N100. Needs requirements-engines.txt
"""
from __future__ import annotations

import asyncio
import urllib.request
from pathlib import Path

import numpy as np

from core.services.onnx import session_options

KOKORO_BASE = ("https://github.com/thewh1teagle/kokoro-onnx/releases/"
               "download/model-files-v1.0/")


class TTS:
    rate: int

    def run(self, text: str) -> bytes:
        raise NotImplementedError

    async def synthesize(self, text: str) -> bytes:
        if not any(c.isalnum() for c in text):
            return b""
        return await asyncio.to_thread(self.run, text)


class PiperTTS(TTS):
    def __init__(self, voice: str, cache_dir: Path):
        from onnxruntime import InferenceSession
        from piper import PiperVoice
        from piper.download_voices import download_voice
        d = cache_dir / "piper"
        d.mkdir(parents=True, exist_ok=True)
        if not (d / f"{voice}.onnx").exists():
            download_voice(voice, d)
        path = d / f"{voice}.onnx"
        self.voice = PiperVoice.load(path)
        # load() takes no options. One thread, because it speaks while the
        # model writes the next sentence on the other three.
        self.voice.session = InferenceSession(
            str(path), sess_options=session_options(1),
            providers=["CPUExecutionProvider"])
        self.rate = self.voice.config.sample_rate

    def run(self, text: str) -> bytes:
        return b"".join(c.audio_int16_bytes for c in self.voice.synthesize(text))


class KokoroTTS(TTS):
    rate = 24000

    def __init__(self, voice: str, cache_dir: Path):
        from kokoro_onnx import Kokoro
        d = cache_dir / "kokoro"
        self.voice = voice
        self.model = Kokoro(str(_fetch("kokoro-v1.0.int8.onnx", d)),
                            str(_fetch("voices-v1.0.bin", d)))

    def run(self, text: str) -> bytes:
        audio, _rate = self.model.create(text, voice=self.voice, lang="en-us")
        return (np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes()


def _fetch(name: str, folder: Path) -> Path:
    dest = folder / name
    if not dest.exists():
        folder.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(".part")
        urllib.request.urlretrieve(KOKORO_BASE + name, tmp)
        tmp.replace(dest)
    return dest


def make_tts(spec: str, cache_dir: Path) -> TTS:
    engine, _, voice = spec.partition(":")
    if engine == "piper":
        return PiperTTS(voice or "en_GB-northern_english_male-medium", cache_dir)
    if engine == "kokoro":
        return KokoroTTS(voice or "af_heart", cache_dir)
    raise ValueError(f"unknown TTS engine {engine!r} in PATCH_TTS={spec!r}")
