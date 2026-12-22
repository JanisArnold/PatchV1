"""Run patch-core: `python -m core`. Settings come from PATCH_* environment
variables; see core/config.py."""
from __future__ import annotations

import logging
import time

from aiohttp import web

from core.config import Config
from core.prompt import Conversation
from core.server import Server
from core.services.llama import Llama
from core.services.stt import make_stt
from core.services.tts import make_tts
from core.turn import Services


def main() -> None:
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(name)s %(levelname)s %(message)s")
    # One line per audio clip and per HTTP request drowns the turn lines.
    logging.getLogger("faster_whisper").setLevel(logging.WARNING)
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)
    log = logging.getLogger("patch")
    cfg = Config.from_env()
    cfg.cache_dir.mkdir(parents=True, exist_ok=True)

    t = time.perf_counter()
    stt = make_stt(cfg.stt, cfg.stt_url, cfg.cache_dir)
    tts = make_tts(cfg.tts, cfg.cache_dir)
    log.info("loaded STT %s and TTS %s in %.1f s", cfg.stt, cfg.tts,
             time.perf_counter() - t)

    conv = Conversation(cfg.persona_path.read_text(encoding="utf-8").strip(),
                        budget=cfg.history_budget)
    svc = Services(llama=Llama(cfg.llama_url, cfg.llama_slot, cfg.temperature),
                   stt=stt, tts=tts, max_tokens=cfg.max_tokens,
                   max_reply_s=cfg.max_reply_s,
                   log_path=cfg.data_dir / "turns.jsonl")
    log.info("llama at %s, listening on ws://%s:%d/ws", cfg.llama_url,
             cfg.host, cfg.port)
    web.run_app(Server(cfg, conv, svc).app(), host=cfg.host, port=cfg.port,
                print=None)


if __name__ == "__main__":
    main()
