"""Settings, read from environment variables.

Everything has a default that works for development on a PC against the
NAS's llama server, except PATCH_LLAMA_URL, which has to name the NAS.
In the container, compose.yml sets these.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent


@dataclass(frozen=True)
class Config:
    host: str = "0.0.0.0"
    port: int = 8765
    # Shared secret the client sends in "hello". Empty disables the check,
    # which is acceptable only on a trusted LAN during development.
    token: str = ""

    llama_url: str = "http://localhost:8080"
    # Foreground turns always use this slot, so background jobs (Phase 3,
    # slot 1) never evict the conversation from the KV cache.
    llama_slot: int = 0
    max_tokens: int = 200
    # Hard cap on one reply. When it is hit, what has been spoken so far stands.
    max_reply_s: float = 30.0
    temperature: float = 0.7

    # "<engine>:<model>". Engines: faster-whisper, http (an OpenAI-compatible
    # /v1/audio/transcriptions endpoint, such as the stt container).
    stt: str = "faster-whisper:base.en"
    stt_url: str = ""
    # "<engine>:<voice>". Engines: piper.
    tts: str = "piper:en_US-lessac-medium"

    persona_path: Path = HERE / "persona.md"
    data_dir: Path = Path("data")
    cache_dir: Path = Path("data/cache")

    # Working-prompt budget in tokens, estimated. Above it, the older half of
    # the history is dropped in one step (Phase 3 summarises it instead).
    history_budget: int = 1500

    @classmethod
    def from_env(cls) -> "Config":
        e = os.environ.get
        d = cls()
        return cls(
            host=e("PATCH_HOST", d.host),
            port=int(e("PATCH_PORT", d.port)),
            token=e("PATCH_TOKEN", d.token),
            llama_url=e("PATCH_LLAMA_URL", d.llama_url).rstrip("/"),
            llama_slot=int(e("PATCH_LLAMA_SLOT", d.llama_slot)),
            max_tokens=int(e("PATCH_MAX_TOKENS", d.max_tokens)),
            max_reply_s=float(e("PATCH_MAX_REPLY_S", d.max_reply_s)),
            temperature=float(e("PATCH_TEMPERATURE", d.temperature)),
            stt=e("PATCH_STT", d.stt),
            stt_url=e("PATCH_STT_URL", d.stt_url).rstrip("/"),
            tts=e("PATCH_TTS", d.tts),
            persona_path=Path(e("PATCH_PERSONA", d.persona_path)),
            data_dir=Path(e("PATCH_DATA", d.data_dir)),
            cache_dir=Path(e("PATCH_CACHE", d.cache_dir)),
            history_budget=int(e("PATCH_HISTORY_BUDGET", d.history_budget)),
        )
