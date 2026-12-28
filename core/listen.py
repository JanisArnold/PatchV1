"""Understands someone while they are still talking.

Recognition of five minutes of speech in one go would take the NAS half a
minute, after the person has finished. So a long utterance is cut at pauses
into pieces of 12 to 25 seconds, and each is transcribed as soon as it is
complete. At the end only the last piece is left to do.
"""
from __future__ import annotations

import asyncio
import time
from typing import Awaitable, Callable

import numpy as np

from core.protocol import CAPTURE_RATE
from core.services.stt import STT

# Beyond this the text no longer fits into the model's context.
MAX_S = 600
PIECE_MIN_S, PIECE_MAX_S = 12, 25
PAUSE_S = 0.5
FRAME = CAPTURE_RATE // 50  # 20 ms


class Listener:
    def __init__(self, stt: STT,
                 on_piece: Callable[[str], Awaitable[None]] | None = None):
        """`on_piece` gets everything understood so far after each piece."""
        self.stt, self.on_piece = stt, on_piece
        self.samples = 0            # heard in total
        self.pieces: list[str] = []
        # Take away what is not part of the message, such as PATCH's name.
        self.strip_start: Callable[[str], str] = str
        self.strip_end: Callable[[str], str] = str
        self.ended: float | None = None     # when the talking was over
        self._result: str | None = None
        self.pause_ms = 0           # silence that was waited for before that
        # Hands-free: the rest, transcribed during the pause that may turn out
        # to be the end.
        self._guess: asyncio.Task[str] | None = None
        self._guessing: set[asyncio.Task] = set()
        self._cuts = 0
        self._rest = bytearray()    # not yet cut into a piece
        self._checked = 0
        self._queue: asyncio.Queue[bytes | None] = asyncio.Queue()
        self._worker: asyncio.Task | None = None

    @property
    def text(self) -> str:
        return self.strip_start(" ".join(p for p in self.pieces if p))

    def feed(self, pcm: bytes) -> None:
        if self.samples >= MAX_S * CAPTURE_RATE:
            return
        self.samples += len(pcm) // 2
        self._rest += pcm
        have = len(self._rest) // 2
        if self._guess:
            return      # everything since then is silence
        if have < PIECE_MIN_S * CAPTURE_RATE or \
                have - self._checked < CAPTURE_RATE // 10:
            return
        self._checked = have
        cut = self._cut()
        if cut:
            self._queue.put_nowait(bytes(self._rest[:cut * 2]))
            del self._rest[:cut * 2]
            self._checked = 0
            self._cuts += 1
            if self._worker is None:
                self._worker = asyncio.create_task(self._work())

    def _cut(self) -> int:
        """Where to cut, in samples from the start; 0 for not yet."""
        audio = np.frombuffer(bytes(self._rest), np.int16).astype(np.float32)
        n = len(audio) // FRAME
        loud = np.sqrt((audio[:n * FRAME].reshape(n, FRAME) ** 2).mean(axis=1))
        pause = int(PAUSE_S * 50)
        if loud[-pause:].max() < 0.2 * np.percentile(loud, 90) + 1:
            return (n - pause // 2) * FRAME
        if n < PIECE_MAX_S * 50:
            return 0
        # No pause for breath: take the quietest moment of the last seconds.
        tail = np.convolve(loud[-250:], np.ones(8) / 8, "valid")
        return (n - 250 + int(tail.argmin()) + 4) * FRAME

    def guess(self, known: str | None = None,
              on_guess: Callable[[str], Awaitable[None]] | None = None) -> None:
        """The speaker has paused: suppose that was all. `known` is the
        transcript, if there is one already. `on_guess` gets the whole text."""
        if self._guess or len(self._rest) // 2 >= PIECE_MIN_S * CAPTURE_RATE:
            return      # a long rest is about to be cut and transcribed anyway
        self._guess = asyncio.create_task(
            self._understand(bytes(self._rest), known, on_guess))
        self._guessing.add(self._guess)
        self._guess.add_done_callback(self._guessing.discard)

    def wrong_guess(self) -> None:
        """They went on talking."""
        self._guess = None

    async def _understand(self, pcm, known, on_guess) -> str:
        me = asyncio.current_task()
        text = await self.stt.transcribe(pcm) if known is None else known
        if on_guess and self._guess is me and len(self.pieces) >= self._cuts:
            whole = " ".join(p for p in (*self.pieces, text) if p)
            task = asyncio.create_task(on_guess(self.strip_start(whole)))
            self._guessing.add(task)
            task.add_done_callback(self._guessing.discard)
        return text

    async def _work(self) -> None:
        while (piece := await self._queue.get()) is not None:
            self.pieces.append(await self.stt.transcribe(piece))
            if self.on_piece and self._queue.empty():
                await self.on_piece(self.text)

    async def finish(self) -> str:
        """The whole text, once the last piece is understood. Asking again
        returns the same."""
        if self._result is not None:
            return self._result
        self.ended = time.perf_counter()
        rest, self._rest = bytes(self._rest), bytearray()
        if self._worker:
            self._queue.put_nowait(None)
            await self._worker
        self.pieces.append(await (self._guess or self.stt.transcribe(rest)))
        self._result = self.strip_end(self.text)
        return self._result

    def cancel(self) -> None:
        for task in tuple(self._guessing):
            task.cancel()
        if self._worker:
            self._worker.cancel()
