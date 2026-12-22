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

from aiohttp import web

from core.prompt import Conversation
from core.protocol import (CAPTURE_RATE, ERROR, IDLE, LISTENING, msg,
                           unpack_audio)
from core.turn import Services, run_turn

log = logging.getLogger("patch.session")

# Push-to-talk caps an utterance well before this; it guards memory.
MAX_UTTERANCE_S = 60


class Session:
    def __init__(self, ws: web.WebSocketResponse, conv: Conversation,
                 svc: Services):
        self.ws, self.conv, self.svc = ws, conv, svc
        self.state = None
        self.listening: int | None = None   # turn id being recorded
        self.audio = bytearray()
        self.task: asyncio.Task | None = None
        self.task_turn: int | None = None
        self._send_lock = asyncio.Lock()

    async def send(self, data: str | bytes) -> None:
        if self.ws.closed:
            return
        async with self._send_lock:
            if isinstance(data, bytes):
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
            await self.abort()
            self.listening, self.audio = turn, bytearray()
            await self.set_state(LISTENING)
        elif t == "utterance_end":
            if turn != self.listening:
                return
            pcm, self.listening, self.audio = bytes(self.audio), None, bytearray()
            self.task_turn = turn
            self.task = asyncio.create_task(self._turn(turn, pcm))
        elif t == "cancel":
            if turn == self.listening:
                self.listening, self.audio = None, bytearray()
                await self.set_state(IDLE)
            elif turn == self.task_turn:
                await self.abort()
                await self.set_state(IDLE)
        elif t == "ping":
            await self.send(msg("pong"))
        else:
            log.debug("ignored message type %r", t)

    def on_audio(self, frame: bytes) -> None:
        try:
            turn, pcm = unpack_audio(frame)
        except ValueError:
            return
        if turn == self.listening and \
                len(self.audio) < MAX_UTTERANCE_S * CAPTURE_RATE * 2:
            self.audio += pcm

    # --- turns ------------------------------------------------------------

    async def abort(self) -> None:
        task, self.task, self.task_turn = self.task, None, None
        if task and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    async def _turn(self, turn: int, pcm: bytes) -> None:
        try:
            await run_turn(turn, pcm, self.conv, self.svc, self.send,
                           self.set_state)
            await self.set_state(IDLE)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.exception("turn %d failed", turn)
            await self.set_state(ERROR, msg=f"{type(e).__name__}: {e}"[:200])
