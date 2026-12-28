"""Microphone and speaker through ALSA's own command-line tools.

arecord and aplay are part of every Pi OS, need no compiled Python package,
and with a "plughw:" or "default" device they convert whatever sample rate the
USB hardware insists on.
"""
from __future__ import annotations

import asyncio
import logging
import math
import time
from array import array
from collections import deque
from typing import Callable

from core.protocol import CAPTURE_RATE, FRAME_MS

log = logging.getLogger("patch.audio")

FRAME_BYTES = CAPTURE_RATE * FRAME_MS // 1000 * 2
# People start to speak while they are still pressing the button.
PREROLL_FRAMES = 200 // FRAME_MS
OUTPUT_BUFFER_MS = 200


def loudness(pcm: bytes) -> float:
    """0 to 1, on a scale that looks right for a mouth. Every 8th sample is
    plenty for that."""
    samples = array("h", pcm[:len(pcm) // 2 * 2])[::8]
    if not samples:
        return 0.0
    rms = math.sqrt(sum(s * s for s in samples) / len(samples))
    return min(1.0, rms / 6000)


class Mic:
    """Always open, so the first word is not lost while a device starts. What
    it hears is thrown away after 200 ms unless `on_frame` is set."""

    def __init__(self, device: str):
        self.device = device
        self.on_frame: Callable[[bytes], None] | None = None
        self.preroll: deque[bytes] = deque(maxlen=PREROLL_FRAMES)
        self.level = 0.0

    async def run(self) -> None:
        while True:
            proc = None
            try:
                proc = await asyncio.create_subprocess_exec(
                    "arecord", "-q", "-D", self.device, "-t", "raw", "-f",
                    "S16_LE", "-c", "1", "-r", str(CAPTURE_RATE),
                    stdout=asyncio.subprocess.PIPE)
                while True:
                    frame = await proc.stdout.readexactly(FRAME_BYTES)
                    if self.on_frame:
                        self.level = loudness(frame)
                        self.on_frame(frame)
                    else:
                        self.preroll.append(frame)
            except (asyncio.IncompleteReadError, OSError) as e:
                log.warning("microphone %s stopped (%s); trying again",
                            self.device, type(e).__name__)
            finally:
                if proc and proc.returncode is None:
                    proc.kill()
            await asyncio.sleep(2)


class Speaker:
    """One aplay process per reply. Killing it is what makes an interruption
    immediate."""

    def __init__(self, device: str):
        self.device = device
        self._queue: asyncio.Queue[bytes | None] | None = None
        self._task: asyncio.Task | None = None
        self._levels: list[float] = []
        self._level_s = 1.0
        self._started = 0.0

    @property
    def playing(self) -> bool:
        """True until the last sample is out, which is well after the server
        has finished sending: it synthesises faster than real time."""
        return self._task is not None and not self._task.done()

    @property
    def level(self) -> float:
        """How loud the audio being heard right now is."""
        if not self.playing or not self._started:
            return 0.0
        i = int((time.monotonic() - self._started) / self._level_s)
        return self._levels[i] if 0 <= i < len(self._levels) else 0.0

    def start(self, rate: int) -> None:
        self.stop()
        self._queue = asyncio.Queue()
        self._levels, self._started = [], 0.0
        self._task = asyncio.create_task(self._play(self._queue, rate))

    def feed(self, pcm: bytes) -> None:
        if self._queue is not None:
            self._queue.put_nowait(pcm)

    def finish(self) -> None:
        """No more audio follows; play out what is there."""
        if self._queue is not None:
            self._queue.put_nowait(None)
            self._queue = None

    def stop(self) -> None:
        self._queue = None
        if self._task:
            self._task.cancel()
            self._task = None

    async def _play(self, queue: asyncio.Queue, rate: int) -> None:
        proc = None
        try:
            proc = await asyncio.create_subprocess_exec(
                "aplay", "-q", "-D", self.device, "-t", "raw", "-f", "S16_LE",
                "-c", "1", "-r", str(rate),
                f"--buffer-time={OUTPUT_BUFFER_MS * 1000}",
                stdin=asyncio.subprocess.PIPE)
            while (pcm := await queue.get()) is not None:
                if not self._started:
                    self._level_s = len(pcm) / 2 / rate
                    self._started = time.monotonic() + OUTPUT_BUFFER_MS / 1000
                self._levels.append(loudness(pcm))
                proc.stdin.write(pcm)
                await proc.stdin.drain()
            proc.stdin.close()
            await proc.wait()
        except OSError as e:
            log.warning("speaker %s failed: %s", self.device, e)
        finally:
            if proc and proc.returncode is None:
                proc.kill()
