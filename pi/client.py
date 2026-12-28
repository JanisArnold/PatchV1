"""The connection to patch-core and the push-to-talk logic.

It holds no data and makes no decisions about the conversation. If the NAS is
gone, that is a state it shows, not an error it reports.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Callable

import aiohttp

from core.protocol import (CAPTURE_RATE, IDLE, LISTENING, OPEN_MIC, SPEAKING,
                           THINKING, msg, pack_audio, unpack_audio)

log = logging.getLogger("patch.client")

DISCONNECTED = "disconnected"

HEARTBEAT_S = 5
RETRY_FIRST_S, RETRY_MAX_S = 0.5, 10
# A shorter press is a slip of the finger.
MIN_PRESS_S = 0.3
# The server stops listening after ten minutes.
MAX_PRESS_S = 590


class Client:
    def __init__(self, url: str, token: str, mic, speaker,
                 hands_free: bool = False,
                 power: Callable[[str], None] | None = None):
        """`power` switches the device "off" or lets it "restart"."""
        self.power = power
        self._power_job: asyncio.Task | None = None
        self.going_down = False
        self.hands_free = hands_free
        self.url, self.token = url, token
        self.mic, self.speaker = mic, speaker
        self.connected = False
        self.server_state = IDLE
        # Counts on across reconnects, so late audio can never match.
        self.turn = 0
        # The turn whose audio may play: the last one the user started, or
        # something PATCH said on its own, such as a reminder.
        self.hearing = 0
        self.pressed_at: float | None = None
        self._out: asyncio.Queue[str | bytes] = asyncio.Queue()
        self._limit: asyncio.TimerHandle | None = None

    # --- what the face shows ----------------------------------------------

    @property
    def state(self) -> str:
        if not self.connected or self.going_down:
            return DISCONNECTED     # the eye is shut
        if self.pressed_at is not None:
            return LISTENING
        if self.speaker.playing:
            return SPEAKING
        # The server is done speaking long before the speaker is, and says
        # so; what counts here is what can be heard.
        return IDLE if self.server_state == SPEAKING else self.server_state

    @property
    def level(self) -> float:
        if self.state == LISTENING:
            return self.mic.level
        return self.speaker.level

    # --- the button --------------------------------------------------------

    def press(self) -> None:
        if not self.connected or self.pressed_at is not None:
            return
        if self.server_state in (THINKING, SPEAKING):
            self._out.put_nowait(msg("cancel", turn=self.hearing))
        self.speaker.stop()
        self.turn += 1
        turn = self.hearing = self.turn
        self.pressed_at = time.monotonic()
        self._out.put_nowait(msg("utterance_start", turn=turn))
        for frame in self.mic.preroll:
            self._out.put_nowait(pack_audio(turn, frame))
        self.mic.preroll.clear()
        self.mic.on_frame = lambda frame: self._out.put_nowait(
            pack_audio(turn, frame))
        self._limit = asyncio.get_running_loop().call_later(
            MAX_PRESS_S, self.release)

    def release(self) -> None:
        if self.pressed_at is None:
            return
        held = time.monotonic() - self.pressed_at
        self._stop_listening()
        self._out.put_nowait(msg(
            "utterance_end" if held >= MIN_PRESS_S else "cancel",
            turn=self.turn))
        # Do not flash "idle" until the server's own "thinking" arrives.
        self.server_state = THINKING if held >= MIN_PRESS_S else IDLE

    def _stop_listening(self) -> None:
        self.pressed_at = None
        self.mic.on_frame = None
        if self.hands_free and self.connected:
            self.mic.on_frame = lambda frame: self._out.put_nowait(
                pack_audio(OPEN_MIC, frame))
        if self._limit:
            self._limit.cancel()

    # --- the connection ----------------------------------------------------

    async def run(self) -> None:
        delay = RETRY_FIRST_S
        async with aiohttp.ClientSession() as http:
            while True:
                try:
                    async with http.ws_connect(
                            self.url, heartbeat=HEARTBEAT_S) as ws:
                        if await self._hello(ws):
                            delay = RETRY_FIRST_S
                            await self._session(ws)
                except (aiohttp.ClientError, asyncio.TimeoutError,
                        OSError) as e:
                    log.debug("connection failed: %r", e)
                if self.connected:
                    log.info("connection lost")
                self._disconnected()
                await asyncio.sleep(delay)
                delay = min(delay * 2, RETRY_MAX_S)

    async def _hello(self, ws) -> bool:
        await ws.send_str(msg("hello", token=self.token, caps={
            "capture_rate": CAPTURE_RATE, "client": "pi",
            "power": self.power is not None}))
        m = await ws.receive(timeout=5)
        if m.type != aiohttp.WSMsgType.TEXT:
            log.warning("patch-core refused the connection; is PATCH_TOKEN "
                        "the same on both sides?")
            return False
        self._out = asyncio.Queue()  # nothing from before the outage
        self.server_state = IDLE
        self.connected = True
        if self.hands_free:
            self._out.put_nowait(msg("mic", open=True))
            self._stop_listening()  # opens it
        log.info("connected to %s", self.url)
        return True

    async def _session(self, ws) -> None:
        sender = asyncio.create_task(self._send(ws, self._out))
        try:
            async for m in ws:
                if m.type == aiohttp.WSMsgType.BINARY:
                    turn, pcm = unpack_audio(m.data)
                    if turn == self.hearing and self.pressed_at is None:
                        self.speaker.feed(pcm)
                elif m.type == aiohttp.WSMsgType.TEXT:
                    self._on_message(json.loads(m.data))
        finally:
            sender.cancel()

    async def _send(self, ws, out: asyncio.Queue) -> None:
        # The only sender, so audio and control messages keep their order.
        while True:
            item = await out.get()
            if isinstance(item, bytes):
                await ws.send_bytes(item)
            else:
                await ws.send_str(item)

    def _on_message(self, d: dict) -> None:
        t = d.get("t")
        if t == "state":
            self.server_state = d["v"]
            if d.get("msg"):
                log.warning("patch-core: %s", d["msg"])
        elif t == "power" and self.power and d.get("v") in ("off", "restart"):
            self._power_job = asyncio.create_task(self._go_down(d["v"], self.turn))
        elif t == "announce" and self.pressed_at is None:
            self.hearing = d["turn"]
        elif d.get("turn") != self.hearing or self.pressed_at is not None:
            return  # left over from a turn that was interrupted
        elif t == "speech_start":
            self.speaker.start(d["rate"])
        elif t == "speech_end":
            self.speaker.finish()

    async def _go_down(self, how: str, turn: int) -> None:
        """Finish speaking first. Pressing the button meanwhile stops it."""
        deadline = time.monotonic() + 15
        while self.speaker.playing and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        if self.turn != turn:
            return
        self.going_down = True
        await asyncio.sleep(0.5)    # let the eye close
        log.info("power: %s", how)
        try:
            await asyncio.to_thread(self.power, how)
        except Exception as e:
            log.warning("could not switch the device: %s", e)
            self.going_down = False

    def _disconnected(self) -> None:
        self.connected = False
        self._stop_listening()
        # What already arrived may be played to its end.
        self.speaker.finish()
