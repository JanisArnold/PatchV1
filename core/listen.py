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
        if have < PIECE_MIN_S * CAPTURE_RATE or \
                have - self._checked < CAPTURE_RATE // 10:
            return
        self._checked = have
        cut = self._cut()
        if cut:
            self._queue.put_nowait(bytes(self._rest[:cut * 2]))
            del self._rest[:cut * 2]
            self._checked = 0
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
        self.pieces.append(await self.stt.transcribe(rest))
        self._result = self.strip_end(self.text)
        return self._result

    def cancel(self) -> None:
        if self._worker:
            self._worker.cancel()
