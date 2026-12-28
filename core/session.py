"""One connected client and its state machine.

    idle -> listening -> thinking -> speaking -> idle
    thinking -> idle, when the transcript is empty
    any -> error (llama or STT failed); the next utterance_start leaves it

Only one turn runs at a time. A new utterance_start or a cancel aborts the
running turn first: that is barge-in.
"""
from __future__ import annotations

import asyncio
import json
import logging

import numpy as np
from aiohttp import web

from core import power
from core.background import Background
from core.handsfree import JUST_LISTEN, NEVER_MIND, HandsFree
from core.listen import Listener
from core.prompt import Conversation
from core.protocol import (ERROR, IDLE, LISTENING, OPEN_MIC,
                           SERVER_TURNS, SPEAKING, THINKING, msg, pack_audio, unpack_audio)
from core.turn import FRAME_SAMPLES, Services, run_turn

log = logging.getLogger("patch.session")

# The loudspeaker finishes a little later than the arithmetic says.
ECHO_S = 0.5


class Session:
    def __init__(self, ws: web.WebSocketResponse, conv: Conversation,
                 svc: Services, background: Background,
                 caps: dict | None = None):
        self.ws, self.conv, self.svc = ws, conv, svc
        self.background = background
        self.caps = caps or {}
        self._power: str | None = None
        self.state = None
        self.listening: int | None = None   # turn id being recorded
        self.ear: Listener | None = None    # what is being recorded
        self.task: asyncio.Task | None = None
        self.task_turn: int | None = None
        self._send_lock = asyncio.Lock()
        self._announcements = 0
        self._audible_until = 0.0
        self._spoke = False
        self.mic: HandsFree | None = None   # for a client with an open one
        self._shown: set[asyncio.Task] = set()

    async def send(self, data: str | bytes) -> None:
        if self.ws.closed:
            return
        async with self._send_lock:
            if isinstance(data, bytes):
                now = asyncio.get_running_loop().time()
                self._audible_until = max(self._audible_until, now) \
                    + len(data) / 2 / self.svc.tts.rate
                self._spoke = True
                await self.ws.send_bytes(data)
            else:
                await self.ws.send_str(data)

    async def set_state(self, state: str, **extra) -> None:
        self.state = state
        await self.send(msg("state", v=state, **extra))

    # --- incoming ---------------------------------------------------------

    async def on_text(self, raw: str) -> None:
        try:
            m = json.loads(raw)
            t, turn = m.get("t"), m.get("turn")
        except (ValueError, AttributeError):
            log.warning("bad message: %.100s", raw)
            return
        if t == "utterance_start":
            await self._user_starts()
            self._stop_listening()
            self.listening = turn
            self.ear = Listener(self.svc.stt, self.read_ahead)
            await self.set_state(LISTENING)
        elif t == "utterance_end":
            if turn != self.listening:
                return
            ear, self.listening, self.ear = self.ear, None, None
            self._start(turn, ear)
        elif t == "text" and str(m.get("text", "")).strip():
            await self._user_starts()
            self._stop_listening()
            self._start(turn, str(m["text"]).strip()[:2000])
        elif t == "cancel":
            if turn == self.listening:
                self._stop_listening()
                await self.set_state(IDLE)
                self.background.idle()
            elif turn == self.task_turn:
                await self.abort()
                await self.set_state(IDLE)
        elif t == "mic":
            wanted = bool(m.get("open")) and self.svc.make_vad
            self.mic = HandsFree(self, self.svc.stt, self.svc.make_vad()) \
                if wanted else None
        elif t in ("memory", "remember", "forget"):
            await self._memory(t, m)
        else:
            log.debug("ignored message type %r", t)

    def on_audio(self, frame: bytes) -> None:
        try:
            turn, pcm = unpack_audio(frame)
        except ValueError:
            return
        if turn == OPEN_MIC and self.mic:
            self.mic.feed(pcm)
        elif self.ear and turn == self.listening:
            self.ear.feed(pcm)

    def _stop_listening(self) -> None:
        if self.ear:
            self.ear.cancel()
        self.listening, self.ear = None, None

    async def read_ahead(self, text: str) -> None:
        """Let the model read what was said so far, so that after a long
        utterance only its end is new."""
        self.conv.make_room(text)
        try:
            async with self.svc.slot:
                await self.svc.llama.warm(await self.svc.llama.render_partial(
                    self.conv.messages(text)))
        except Exception as e:  # only a head start; the turn will notice
            log.warning("reading ahead failed: %s", e)

    async def read_whole(self, text: str) -> None:
        """The same for a message that is probably complete."""
        if (not text.strip() or JUST_LISTEN.match(text)
                or NEVER_MIND.match(text) or power.wanted(text)):
            return
        ear = self.mic.ear if self.mic else None
        sent = self.conv.preview(text, bool(ear and ear.pieces))
        try:
            async with self.svc.slot:
                await self.svc.llama.warm(await self.svc.llama.render(
                    self.conv.messages(sent)))
        except Exception as e:
            log.warning("reading ahead failed: %s", e)

    # --- turns ------------------------------------------------------------

    def _skill(self, text: str) -> str | None:
        if wish := power.wanted(text):
            if not self.caps.get("power"):
                return power.CANNOT
            self._power = wish
            return power.ANSWERS[wish]
        return self.svc.skill(text) if self.svc.skill else None

    @property
    def busy(self) -> bool:
        """Someone is talking, or can still be heard: audio is sent faster
        than it plays."""
        return (self.listening is not None
                or (self.mic is not None and self.mic.engaged)
                or (self.task is not None and not self.task.done())
                or asyncio.get_running_loop().time() < self._audible_until)

    # --- the open microphone (core/handsfree.py) --------------------------

    def deaf(self) -> bool:
        """The microphone would hear a button press or PATCH itself."""
        return (self.listening is not None
                or (self.task is not None and not self.task.done())
                or asyncio.get_running_loop().time()
                < self._audible_until + ECHO_S)

    def has_spoken(self) -> bool:
        """Since the last time this was asked."""
        spoke, self._spoke = self._spoke, False
        return spoke

    def show_listening(self, yes: bool) -> None:
        if yes and self.mic.engaged:
            self.background.busy()
            if self.svc.on_user:
                self.svc.on_user()
        if (self.state == LISTENING) != yes:
            task = asyncio.create_task(
                self.set_state(LISTENING if yes else IDLE))
            self._shown.add(task)
            task.add_done_callback(self._shown.discard)

    def heard(self, ear: Listener, dictated: bool) -> None:
        self._announcements += 1
        turn = SERVER_TURNS + self._announcements
        self.task_turn = turn
        self.task = asyncio.create_task(self._answer(turn, ear, dictated))

    async def _answer(self, turn: int, ear: Listener, dictated: bool) -> None:
        try:
            await self.set_state(THINKING)
            text = await ear.finish()
        except asyncio.CancelledError:
            ear.cancel()
            raise
        except Exception as e:
            log.exception("recognition failed")
            await self.set_state(ERROR, msg=f"{type(e).__name__}: {e}"[:200])
            self.background.idle()
            return
        listen = None if dictated else JUST_LISTEN.match(text)
        if listen:
            self.mic.dictate(text[listen.end():])
            await self.set_state(LISTENING)
        elif not text.strip() or (not dictated and NEVER_MIND.match(text)):
            await self.set_state(IDLE)
            self.background.idle()
        else:
            await self.send(msg("announce", turn=turn, by="voice"))
            await self._turn(turn, ear)

    async def _user_starts(self) -> None:
        if self.mic:
            self.mic.wait()
        await self.abort()
        self.background.busy()
        if self.svc.on_user:
            self.svc.on_user()

    async def announce(self, text: str) -> None:
        """Say something unasked. Behaves like a turn: talking over it, or
        `cancel`, stops it."""
        self._announcements += 1
        turn = SERVER_TURNS + self._announcements
        self.task_turn = turn
        self.task = asyncio.create_task(self._announce(turn, text))
        await asyncio.wait({self.task})

    async def _announce(self, turn: int, text: str) -> None:
        tts = self.svc.tts
        pcm = chime(tts.rate) + await tts.synthesize(text)
        await self.send(msg("announce", turn=turn))
        await self.send(msg("speech_start", turn=turn, rate=tts.rate))
        await self.set_state(SPEAKING)
        await self.send(msg("say", turn=turn, text=text))
        step = FRAME_SAMPLES * 2
        for i in range(0, len(pcm), step):
            await self.send(pack_audio(turn, pcm[i:i + step]))
        await self.send(msg("speech_end", turn=turn))
        await self.set_state(IDLE)

    async def abort(self) -> None:
        self._audible_until = 0.0
        task, self.task, self.task_turn = self.task, None, None
        if task and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    def _start(self, turn: int, said: Listener | str) -> None:
        self.task_turn = turn
        self.task = asyncio.create_task(self._turn(turn, said))

    async def _turn(self, turn: int, said: Listener | str) -> None:
        self._power = None
        try:
            rec = await run_turn(turn, said, self.conv, self.svc, self.send,
                                 self.set_state, skill=self._skill)
            if self._power:     # spoken to the end, not interrupted
                await self.send(msg("power", v=self._power))
            await self.send(msg(
                "metrics", turn=turn, outcome=rec.outcome,
                pause_ms=rec.pause_ms, stt_ms=rec.stt_ms,
                first_audio_ms=rec.first_audio_ms, total_ms=rec.total_ms,
                prompt_n=rec.prompt_n, cache_n=rec.cache_n,
                tok_per_s=rec.tok_per_s))
            await self.set_state(IDLE)
        except asyncio.CancelledError:
            if not isinstance(said, str):
                said.cancel()
            raise
        except Exception as e:
            log.exception("turn %d failed", turn)
            await self.set_state(ERROR, msg=f"{type(e).__name__}: {e}"[:200])
        finally:
            # On barge-in the new utterance marks it busy again right after.
            self.background.idle()

    # --- looking into and editing memory ----------------------------------

    async def _memory(self, t: str, m: dict) -> None:
        store = self.conv.store
        changed = False
        if t == "remember" and str(m.get("text", "")).strip():
            store.pin_fact("user", "note", " ".join(str(m["text"]).split())[:200])
            changed = True
        elif t == "forget" and isinstance(m.get("id"), int):
            changed = store.delete_fact(m.get("id"))
        if changed:
            self.conv.refresh_system()
            if self.svc.on_prefix_change:
                self.svc.on_prefix_change()
        await self.send(msg(
            "memory", summary=store.summary(),
            facts=[{"id": f.id, "text": f.line(), "pinned": f.pinned}
                   for f in store.facts()],
            history=len(self.conv.history), tokens=self.conv.tokens(),
            last_notes=self.conv.last_notes, background=self.background.status,
            warming=self.svc.warming))


def chime(rate: int) -> bytes:
    """Two soft notes, so that a voice out of nowhere does not startle."""
    notes = []
    for hertz in (659.3, 880.0):
        t = np.arange(int(rate * 0.28)) / rate
        notes.append(np.sin(2 * np.pi * hertz * t) * np.exp(-t * 11)
                     * np.minimum(1, t / 0.005))
    quiet = np.zeros(int(rate * 0.15))
    return (np.concatenate([*notes, quiet]) * 7000).astype("<i2").tobytes()
