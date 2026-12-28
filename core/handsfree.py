"""Talking to PATCH without a button.

The microphone is always open, and this decides what is meant for PATCH:

    waiting     Speech starts: is the first thing said its name? If not, the
                recording is thrown away.
    active      It was. Record until a pause, then answer.
    attending   PATCH has just spoken. For a few seconds an answer needs no
                name.
    dictating   After "just listen": pauses do not end it, "that's it" does.

While PATCH thinks or speaks, the microphone is ignored; it would hear itself.
Time is counted in audio frames, not by the clock. Nothing that was not meant
for PATCH is stored, logged, or shown to the language model.
"""
from __future__ import annotations

import asyncio
import logging
import re
from collections import deque
from typing import Callable

from core.listen import Listener
from core.services.vad import SAMPLES

log = logging.getLogger("patch.handsfree")

FRAME_BYTES = SAMPLES * 2


def frames(seconds: float) -> int:
    return round(seconds * 16000 / SAMPLES)


STARTS = frames(0.13)          # speech this long is not a click
PREROLL = frames(0.45)
SEGMENT_PAUSE = frames(0.4)
NAME_WITHIN = frames(1.8)      # the name has to come this early
PAUSE_SHORT = frames(1.0)      # ends a question
PAUSE_LONG = frames(1.6)       # ends a longer story, which has longer pauses
LONG_SPEECH = frames(6)
AFTER_NAME = frames(6)         # "Hey PATCH" ... "what's the time?"
FOLLOW_UP = frames(8)
DICTATION_PAUSE = frames(0.9)
DICTATION_END = frames(30)
TAIL = frames(3.5)

# How recognisers write the name. The unlikely spellings only count after a
# greeting, and the bare name only when it stands by itself.
NAME = re.compile(
    r"^\W*(?:(?:(?:hey|hay|hi|hello|ok|okay|yo)\b\W*)+"
    r"(?:patch(?:es|y)?|patsch|pach|petch|batch|bach|badge|pat|path|match)\b"
    r"|(?:he|i|eh|ay)\W+patch\b"
    r"|patch\b(?=\W*$|[,.!?]))[\s,.!?:;-]*", re.I)
JUST_LISTEN = re.compile(
    r"^\W*(?:(?:can|could|would) you |please |now )*(?:just listen|"
    r"listen to me for a (?:while|bit|moment)|let me (?:just )?talk)\b"
    r"(?: to me| for a (?:while|bit|moment)| now| please)*[\s,.!?:;-]*", re.I)
DONE = re.compile(
    r"[\s,.!?;-]*\b(?:(?:so|and|okay|ok|well)\b\W*)?"
    r"(?:(?:that's|thats|that is|that was) (?:it|all|everything)"
    r"|(?:i'm|i am) done|over to you)"
    r"(?: for (?:now|today))?(?:\W+patch)?\W*$", re.I)
NEVER_MIND = re.compile(
    r"^\W*(?:never ?mind|stop(?: it)?|cancel|be quiet|quiet|shut up|"
    r"forget it|(?:no,? )?(?:thanks|thank you),? that's (?:all|it)|"
    r"that's (?:all|it)|nothing)\W*$", re.I)


def after_name(text: str) -> str | None:
    """What follows PATCH's name; None if it was not addressed."""
    m = NAME.match(text)
    return text[m.end():] if m else None


def without_name(text: str) -> str:
    rest = after_name(text)
    return text if rest is None else rest[:1].upper() + rest[1:]


WAITING, CHECKING, SKIPPING, ATTENDING, ACTIVE, DICTATING, ANSWERING = (
    "waiting", "checking", "skipping", "attending", "active", "dictating",
    "answering")


class HandsFree:
    """`host` is the session: it says when to be deaf, shows that PATCH is
    listening, and gets the finished utterance."""

    def __init__(self, host, stt, vad: Callable[[bytes], float]):
        self.host, self.stt, self.vad = host, stt, vad
        self.mode = WAITING
        self.ear: Listener | None = None
        self._rest = bytearray()
        self._before: deque[bytes] = deque(maxlen=PREROLL)
        self._tail: deque[bytes] = deque(maxlen=TAIL)
        self._segment = bytearray()
        self._asked = 0             # bytes of the segment being checked
        self._deaf = False
        self._jobs: set[asyncio.Task] = set()
        self._quiet_again()

    @property
    def engaged(self) -> bool:
        return self.mode in (ACTIVE, DICTATING)

    # --- called by the session --------------------------------------------

    def wait(self) -> None:
        """Forget everything and wait for the name."""
        if self.ear and self.engaged:
            self.ear.cancel()
        self.mode, self.ear = WAITING, None
        self._segment.clear()
        self._before.clear()
        self._quiet_again()

    def attend(self) -> None:
        self.wait()
        self.mode, self._left = ATTENDING, FOLLOW_UP

    def dictate(self, already: str) -> None:
        self.wait()
        self.mode = DICTATING
        self.ear = Listener(self.stt, self.host.read_ahead)
        self.ear.strip_end = lambda text: DONE.sub("", text)
        if already:
            self.ear.pieces.append(already)

    def feed(self, pcm: bytes) -> None:
        self._rest += pcm
        while len(self._rest) >= FRAME_BYTES:
            frame = bytes(self._rest[:FRAME_BYTES])
            del self._rest[:FRAME_BYTES]
            self._frame(frame)

    # --- frame by frame ---------------------------------------------------

    def _quiet_again(self) -> None:
        self._quiet = self._run = self._spoken = 0
        self._speech = False

    def _frame(self, frame: bytes) -> None:
        if not self.engaged:
            if self.host.deaf():
                self._deaf = True
                return
            if self._deaf:
                self._deaf = False
                getattr(self.vad, "reset", lambda: None)()
                if self.host.has_spoken():
                    self.attend()
                    self.host.show_listening(True)
                else:
                    self.wait()
        # Easier to stay in speech than to get into it.
        self._speech = self.vad(frame) > (0.35 if self._speech else 0.5)
        self._quiet = 0 if self._speech else self._quiet + 1
        self._run = self._run + 1 if self._speech else 0
        self._spoken += self._speech
        getattr(self, "_" + self.mode)(frame)

    def _waiting(self, frame: bytes) -> None:
        self._before.append(frame)
        if self._run >= STARTS:
            self._segment = bytearray(b"".join(self._before))
            self._before.clear()
            self._asked, self.mode = 0, CHECKING

    def _checking(self, frame: bytes) -> None:
        self._segment += frame
        if not self._asked and (
                self._quiet >= SEGMENT_PAUSE
                or len(self._segment) >= NAME_WITHIN * FRAME_BYTES):
            self._asked = len(self._segment)
            self._job(self._check_name(self._segment, self._asked))

    async def _check_name(self, segment: bytearray, size: int) -> None:
        text = await self.stt.transcribe(bytes(segment[:size]))
        if self.mode != CHECKING or segment is not self._segment:
            return
        rest = after_name(text)
        if rest is not None:
            self._activate(bytes(segment), only_name=not rest.strip())
            return
        # Not for PATCH. What was said meanwhile may be, after a pause.
        later, paused = bytes(segment[size:]), self._quiet >= SEGMENT_PAUSE
        self.wait()
        if not paused:
            self.mode = SKIPPING
        for i in range(0, len(later), FRAME_BYTES):
            self._frame(later[i:i + FRAME_BYTES])

    def _skipping(self, _frame: bytes) -> None:
        if self._quiet >= SEGMENT_PAUSE:
            self.wait()

    def _attending(self, frame: bytes) -> None:
        self._before.append(frame)
        self._left -= 1
        if self._run >= STARTS:
            self._activate(b"".join(self._before))
        elif self._left <= 0 and not self._run:
            self.wait()
            self.host.show_listening(False)

    def _activate(self, heard: bytes, only_name: bool = False) -> None:
        self.mode, self._only_name = ACTIVE, only_name
        self.ear = Listener(self.stt, self.host.read_ahead)
        self.ear.strip_start = without_name
        self.ear.feed(heard)
        self.host.show_listening(True)

    def _active(self, frame: bytes) -> None:
        self.ear.feed(frame)
        if self._run >= STARTS:
            self._only_name = False
        pause = (AFTER_NAME if self._only_name
                 else PAUSE_LONG if self._spoken > LONG_SPEECH
                 else PAUSE_SHORT)
        if self._quiet >= pause:
            self._finish()

    def _dictating(self, frame: bytes) -> None:
        self.ear.feed(frame)
        self._tail.append(frame)
        if self._quiet == DICTATION_PAUSE and self._spoken:
            self._job(self._check_done(self.ear, b"".join(self._tail)))
        elif self._quiet >= DICTATION_END:
            self._finish()

    async def _check_done(self, ear: Listener, tail: bytes) -> None:
        text = await self.stt.transcribe(tail)
        if DONE.search(text) and ear is self.ear and self.mode == DICTATING:
            self._finish()

    def _finish(self) -> None:
        dictated, ear = self.mode == DICTATING, self.ear
        self.mode, self.ear = ANSWERING, None
        self._tail.clear()
        self.host.heard(ear, dictated)

    def _answering(self, _frame: bytes) -> None:
        """The session has let go without an answer."""
        self.wait()

    def _job(self, work) -> None:
        async def run():
            try:
                await work
            except Exception as e:
                log.warning("could not check what was said: %r", e)
                if self.mode == CHECKING:
                    self.wait()
        task = asyncio.create_task(run())
        self._jobs.add(task)
        task.add_done_callback(self._jobs.discard)
