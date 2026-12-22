"""One turn: transcribe -> prompt -> stream tokens -> sentences -> speech.

Generation and speech overlap: a speaker task synthesises and sends each
sentence while the model is still generating the next one. All timings are
measured from utterance_end, the moment the user stops talking.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from contextlib import aclosing
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Awaitable, Callable

from core.protocol import SPEAKING, THINKING, msg, pack_audio
from core.prompt import Conversation
from core.services.llama import Llama, Timings
from core.services.stt import STT
from core.services.tts import TTS
from core.streaming import SentenceAssembler

log = logging.getLogger("patch.turn")

# Audio goes down in frames of this many samples (~93 ms at 22.05 kHz), so
# the client can start playing before a long sentence has fully arrived.
FRAME_SAMPLES = 2048


@dataclass
class TurnRecord:
    """One JSONL line per turn. first_audio_ms is the headline number;
    prompt_n is the early warning that the cache prefix broke."""
    turn: int
    ts: str = ""
    outcome: str = "ok"      # ok, empty, cancelled, timeout, error
    error: str = ""
    audio_ms: int = 0        # length of the user's utterance
    stt_ms: int | None = None
    render_ms: int | None = None
    prompt_n: int | None = None
    prompt_eval_ms: int | None = None
    first_token_ms: int | None = None
    first_audio_ms: int | None = None
    total_ms: int | None = None
    predicted_n: int | None = None
    tok_per_s: float | None = None
    sentences: int = 0
    history_tokens: int = 0
    user: str = ""
    reply: str = ""


@dataclass
class Services:
    llama: Llama
    stt: STT
    tts: TTS
    max_tokens: int = 200
    max_reply_s: float = 30.0
    log_path: Path | None = None
    # Called after a compaction changed the prompt prefix.
    on_prefix_change: Callable[[], None] | None = None


Send = Callable[[str | bytes], Awaitable[None]]


async def run_turn(turn: int, pcm: bytes, conv: Conversation, svc: Services,
                   send: Send, set_state: Callable[[str], Awaitable[None]],
                   capture_rate: int = 16000) -> TurnRecord:
    rec = TurnRecord(turn=turn, ts=time.strftime("%Y-%m-%dT%H:%M:%S"),
                     audio_ms=len(pcm) * 1000 // (2 * capture_rate))
    t0 = time.perf_counter()

    def ms() -> int:
        return int((time.perf_counter() - t0) * 1000)

    reply_parts: list[str] = []
    spoken: list[str] = []
    committed = False
    try:
        await set_state(THINKING)
        text = await svc.stt.transcribe(pcm)
        rec.stt_ms, rec.user = ms(), text
        await send(msg("transcript", turn=turn, text=text))
        if not text.strip():
            # Nothing heard: say nothing, invent nothing.
            rec.outcome = "empty"
            return rec

        prompt = await svc.llama.render(conv.messages(text))
        rec.render_ms = ms()

        queue: asyncio.Queue[str | None] = asyncio.Queue()
        speaker = asyncio.create_task(
            _speak(turn, queue, svc.tts, send, set_state, rec, ms, spoken))
        timings = Timings()
        assembler = SentenceAssembler()
        try:
            async with asyncio.timeout(svc.max_reply_s):
                # aclosing: leaving the loop early must close the HTTP
                # stream right away, which is what stops llama generating.
                async with aclosing(svc.llama.stream(
                        prompt, svc.max_tokens, timings)) as pieces:
                    async for piece in pieces:
                        if rec.first_token_ms is None:
                            rec.first_token_ms = ms()
                        reply_parts.append(piece)
                        for s in assembler.feed(piece):
                            queue.put_nowait(s)
            for s in assembler.flush():
                queue.put_nowait(s)
        except TimeoutError:
            # Speak the complete sentences that exist; drop the fragment.
            rec.outcome = "timeout"
        except BaseException:
            # Cancelled or failed: stop speaking at once, drop the queue.
            speaker.cancel()
            raise
        finally:
            queue.put_nowait(None)
        await speaker
        _fill_timings(rec, timings)
        return rec

    except asyncio.CancelledError:
        rec.outcome = "cancelled"
        raise
    except Exception as e:
        rec.outcome, rec.error = "error", f"{type(e).__name__}: {e}"
        log.warning("turn %d: %s", turn, rec.error)
        raise
    finally:
        rec.total_ms = ms()
        if rec.outcome == "timeout":
            reply = " ".join(spoken)
        else:
            reply = "".join(reply_parts).strip()
        rec.reply = reply
        if rec.user.strip() and rec.outcome != "error":
            # A cancelled turn keeps what was generated: those tokens are in
            # the KV cache, so recording them keeps the next prefix intact.
            if conv.commit(rec.user, reply) and svc.on_prefix_change:
                svc.on_prefix_change()
            committed = True
        rec.history_tokens = conv.tokens()
        _write_log(svc.log_path, rec)
        log.info("turn %d %s: first_audio=%s ms prompt_n=%s total=%s ms%s",
                 turn, rec.outcome, rec.first_audio_ms, rec.prompt_n,
                 rec.total_ms, "" if committed else " (not committed)")


async def _speak(turn, queue, tts: TTS, send: Send, set_state, rec, ms,
                 spoken: list[str]) -> None:
    started = False
    step = FRAME_SAMPLES * 2
    try:
        while (sentence := await queue.get()) is not None:
            pcm = await tts.synthesize(sentence)
            if not pcm:
                continue
            if not started:
                await send(msg("speech_start", turn=turn, rate=tts.rate))
                rec.first_audio_ms = ms()
                # The face says "speaking" only once there is sound.
                await set_state(SPEAKING)
                started = True
            for i in range(0, len(pcm), step):
                await send(pack_audio(turn, pcm[i:i + step]))
            spoken.append(sentence)
            rec.sentences += 1
    finally:
        if started:
            await send(msg("speech_end", turn=turn))


def _fill_timings(rec: TurnRecord, t: Timings) -> None:
    rec.prompt_n = t.prompt_n
    rec.prompt_eval_ms = round(t.prompt_ms) if t.prompt_ms is not None else None
    rec.predicted_n = t.predicted_n
    if t.predicted_n and t.predicted_ms:
        rec.tok_per_s = round(t.predicted_n * 1000 / t.predicted_ms, 1)


def _write_log(path: Path | None, rec: TurnRecord) -> None:
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(asdict(rec), ensure_ascii=False) + "\n")
    except OSError as e:
        log.warning("could not write turn log: %s", e)
