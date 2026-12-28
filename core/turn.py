"""One turn: transcribe -> prompt -> stream tokens -> sentences -> speech.

A typed turn (from the dev client) enters at the second step.

Generation and speech overlap: a speaker task synthesises and sends each
sentence while the model is still generating the next one. All timings are
measured from utterance_end, the moment the user stops talking.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from contextlib import aclosing
from dataclasses import asdict, dataclass, field
from collections import deque
from pathlib import Path
from typing import Awaitable, Callable

from core.protocol import (CAPTURE_RATE, SPEAKING, THINKING, msg,
                           pack_audio)
from core.listen import Listener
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
    # ok, skill, empty, cancelled, timeout, truncated, error
    outcome: str = "ok"
    error: str = ""
    audio_ms: int = 0        # length of the user's utterance
    # Hands-free: the silence before that. first_audio_ms starts after it.
    pause_ms: int = 0
    stt_ms: int | None = None
    render_ms: int | None = None
    prompt_n: int | None = None
    cache_n: int | None = None
    prompt_eval_ms: int | None = None
    first_token_ms: int | None = None
    first_audio_ms: int | None = None
    total_ms: int | None = None
    predicted_n: int | None = None
    tok_per_s: float | None = None
    sentences: int = 0
    history_tokens: int = 0
    notes: int = 0           # memory notes added to this turn's prompt
    # Of the whole NAS; None elsewhere. Many page-ins mean it is short of
    # memory and reads the model back from disk.
    mem_free_mb: int | None = None
    page_ins: int | None = None
    user: str = ""
    reply: str = ""


@dataclass
class Services:
    llama: Llama
    stt: STT
    tts: TTS
    max_tokens: int = 200
    max_reply_s: float = 30.0        # from the first token
    max_first_token_s: float = 150.0  # a fully cold prompt takes ~a minute
    log_path: Path | None = None
    # Called when the next turn's prompt prefix is no longer what slot 0 holds.
    on_prefix_change: Callable[[], None] | None = None
    # Looks at every utterance first. If it returns a reply, that is spoken and
    # the language model is not asked.
    skill: Callable[[str], str | None] | None = None
    # Makes a speech detector for a client with an open microphone.
    make_vad: Callable[[], Callable[[bytes], float]] | None = None
    # Called whenever the user starts something, on any client.
    on_user: Callable[[], None] | None = None
    # The last turns, for the web page.
    recent: deque = field(default_factory=lambda: deque(maxlen=20))
    # True while a cache warm-up is running or due.
    warming: bool = False
    # Held while the conversation's slot is in use, and by a turn until it is
    # in the history. Otherwise a warm-up queued behind the turn would run
    # with the prompt from before it and roll the cache back. A turn that has to wait for a warm-up loses
    # nothing: those are tokens it needs evaluated anyway.
    slot: asyncio.Lock = field(default_factory=asyncio.Lock)


Send = Callable[[str | bytes], Awaitable[None]]


def _proc(path: str, key: str) -> int | None:
    """One number from a "key value" file in /proc."""
    try:
        for line in Path(path).read_text().splitlines():
            name, value = line.split()[:2]
            if name.rstrip(":") == key:
                return int(value)
    except (OSError, ValueError):
        pass
    return None


async def run_turn(turn: int, said: Listener | str, conv: Conversation, svc: Services,
                   send: Send, set_state: Callable[[str], Awaitable[None]],
                   silent: bool = False,
                   skill: Callable[[str], str | None] | None = None
                   ) -> TurnRecord:
    """`silent` sends the reply as text only. `skill` replaces the one in
    `svc`."""
    skill = skill or svc.skill
    tts = None if silent else svc.tts
    rec = TurnRecord(turn=turn, ts=time.strftime("%Y-%m-%dT%H:%M:%S"),
                     audio_ms=0 if isinstance(said, str)
                     else said.samples * 1000 // CAPTURE_RATE,
                     pause_ms=getattr(said, "pause_ms", 0))
    # Hands-free, recognition is done before the turn starts; it still counts.
    t0 = getattr(said, "ended", None) or time.perf_counter()
    faults = _proc("/proc/vmstat", "pgmajfault")

    def ms() -> int:
        return int((time.perf_counter() - t0) * 1000)

    reply_parts: list[str] = []
    spoken: list[str] = []
    committed = False
    holds_slot = False
    sent = None
    try:
        await set_state(THINKING)
        if isinstance(said, str):
            text = said
        else:
            text = await said.finish()
            rec.stt_ms = ms()
        rec.user = text
        await send(msg("transcript", turn=turn, text=text))
        if not text.strip():
            # Nothing heard: say nothing, invent nothing.
            rec.outcome = "empty"
            return rec

        # A command is short. In a long story, "remind me" is part of it.
        if skill and len(text) < 400 and (answer := skill(text)):
            rec.outcome = "skill"
            reply_parts.append(answer)
            queue = asyncio.Queue()
            queue.put_nowait(answer)
            queue.put_nowait(None)
            await _speak(turn, queue, tts, send, set_state, rec, ms, spoken)
            return rec

        sent = conv.prepare(text, notes_after=not isinstance(said, str)
                            and len(said.pieces) > 1)
        rec.notes = len(conv.last_notes)
        prompt = await svc.llama.render(conv.messages(sent))
        rec.render_ms = ms()

        queue: asyncio.Queue[str | None] = asyncio.Queue()
        speaker = asyncio.create_task(
            _speak(turn, queue, tts, send, set_state, rec, ms, spoken))
        timings = Timings()
        assembler = SentenceAssembler()
        try:
            async with asyncio.timeout(svc.max_first_token_s) as cap:
                await svc.slot.acquire()
                holds_slot = True  # until the commit below
                # aclosing: leaving the loop early must close the HTTP
                # stream right away, which is what stops llama generating.
                async with aclosing(svc.llama.stream(
                        prompt, svc.max_tokens, timings)) as pieces:
                    async for piece in pieces:
                        if rec.first_token_ms is None:
                            rec.first_token_ms = ms()
                            # Prompt evaluation does not count against the
                            # reply: on a cold cache it alone can take longer.
                            cap.reschedule(asyncio.get_running_loop().time()
                                           + svc.max_reply_s)
                        reply_parts.append(piece)
                        for s in assembler.feed(piece):
                            queue.put_nowait(s)
            if timings.truncated:
                rec.outcome = "truncated"  # the fragment is dropped here too
            else:
                for s in assembler.flush():
                    queue.put_nowait(s)
        except TimeoutError:
            if rec.first_token_ms is None:
                speaker.cancel()
                raise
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
        if faults is not None:
            rec.page_ins = (_proc("/proc/vmstat", "pgmajfault") or 0) - faults
            rec.mem_free_mb = (_proc("/proc/meminfo", "MemAvailable") or 0) // 1024
        try:
            if rec.outcome in ("timeout", "truncated") and spoken:
                reply = " ".join(spoken)
            else:
                reply = "".join(reply_parts).strip()
            rec.reply = reply
            if rec.user.strip() and rec.outcome != "error":
                # A cancelled turn keeps what was generated: those tokens are in
                # the KV cache, so recording them keeps the next prefix intact.
                conv.commit(rec.user, reply, sent)
                # Warm after every turn, not only when the prefix changed. The
                # reply's text does not always tokenise the way it was generated,
                # and then the next turn would pay for the whole reply again.
                # Now that is paid while the reply is still being listened to.
                if svc.on_prefix_change:
                    svc.on_prefix_change()
                committed = True
        finally:
            if holds_slot:
                svc.slot.release()
        rec.history_tokens = conv.tokens()
        svc.recent.append(rec)
        _write_log(svc.log_path, rec)
        log.info("turn %d %s: first_audio=%s ms prompt_n=%s total=%s ms%s",
                 turn, rec.outcome, rec.first_audio_ms, rec.prompt_n,
                 rec.total_ms, "" if committed else " (not committed)")


async def _speak(turn, queue, tts: TTS | None, send: Send, set_state, rec, ms,
                 spoken: list[str]) -> None:
    started = False
    step = FRAME_SAMPLES * 2
    try:
        while (sentence := await queue.get()) is not None:
            if tts is None:
                await send(msg("say", turn=turn, text=sentence))
                spoken.append(sentence)
                continue
            pcm = await tts.synthesize(speakable(sentence))
            if not pcm:
                continue
            if not started:
                await send(msg("speech_start", turn=turn, rate=tts.rate))
                rec.first_audio_ms = ms()
                # The face says "speaking" only once there is sound.
                await set_state(SPEAKING)
                started = True
            await send(msg("say", turn=turn, text=sentence))
            for i in range(0, len(pcm), step):
                await send(pack_audio(turn, pcm[i:i + step]))
            spoken.append(sentence)
            rec.sentences += 1
    finally:
        if started:
            await send(msg("speech_end", turn=turn))


_UNSPEAKABLE = re.compile(
    "[*_#`~]|[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200D]")


def speakable(text: str) -> str:
    """Drop markdown marks and emoji. The persona forbids them, but a small
    model slips, and a voice should not read out "asterisk"."""
    return " ".join(_UNSPEAKABLE.sub(" ", text).split())


def _fill_timings(rec: TurnRecord, t: Timings) -> None:
    rec.prompt_n = t.prompt_n
    rec.cache_n = t.cache_n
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
