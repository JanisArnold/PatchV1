"""Timers, reminders and alarms.

`handle` looks at every utterance before the language model does. If it is
about a timer or reminder, it does the work and returns what PATCH says; the
model is not asked. That makes it instant, and it cannot promise a reminder
that was never set.

`run` speaks them when they are due. If nobody reacts, it says them again
twice, a minute apart. Without a connected client they wait.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime
from typing import Awaitable, Callable

from core import when
from core.memory.store import Reminder, Store

log = logging.getLogger("patch.reminders")

MAX_SPOKEN = 3
REPEAT_S = 60
# Due but PATCH was busy or nobody was connected.
RETRY_S = 2
LATE_S = 600

# Only commands count, so "my flatmate set a timer and forgot it" does not.
# This is everything that may stand in front of one.
_LEAD = (r"(?:(?:hey|hi|ok|okay|so|and|also|please|patch|can|could|would|will|"
         r"you|i|i'd|like|need|want|to|now|then|just|let's|maybe|actually|yes|"
         r"yeah|oh)\b[\s,.!]*)*")
_THING = r"(timers?|reminders?|alarms?)"
_CANCEL = re.compile(rf"^{_LEAD}(?:cancel|delete|remove|clear|stop|forget|"
                     rf"turn off|kill)\b.*\b{_THING}\b", re.I)
_TIMER = re.compile(
    rf"^{_LEAD}(?:(?:set|start|make|give me|put|add|create)\b.*\btimer\b|"
    rf"(?:a |an )?{when.DURATION} timer\b|(?:a )?timer (?:for|of)\b)", re.I)
_ALARM = re.compile(rf"^{_LEAD}(?:wake me(?: up)?|(?:set|make|put)\b.*\balarm)\b",
                    re.I)
# All the ways to ask for one that would otherwise reach the language model,
# which then happily promises to remember.
_REMIND = re.compile(
    r"\b(?:remind me\b(?!\s+(?:what|who|where|when|how|why|which|of what)\b)|"
    r"(?:nudge|ping) me\b|give me a (?:nudge|reminder|shout)\b|"
    r"(?:don't|do not) let me forget\b|"
    r"(?:make sure|see to it)(?: that)? i (?:don't|do not|won't) forget\b|"
    r"(?:don't|do not) forget to remind me\b)", re.I)
_VAGUE = re.compile(
    r"\b(?:please|at some point|some ?time|later(?: on)?|soon|for|at|on)$", re.I)
_SET_REMINDER = re.compile(
    rf"^{_LEAD}(?:set|make|add|create)(?: me)? (?:a |another )?reminder\b", re.I)
_LIST = re.compile(
    rf"\b(?:what|which|any|list|show|tell me|do i have|have i|how long|"
    rf"how much|when)\b.*\b(?:my|the|any|have|are|is|timers?|reminders?)\b.*?"
    rf"\b{_THING}\b|\b(?:what|which|any|list)\s+{_THING}\b", re.I)
_LEFT = re.compile(r"^how (?:long|much time)\b.*\b(?:left|remaining|to go)\b", re.I)

_YOURS = {"my": "your", "i": "you", "me": "you", "mine": "yours", "am": "are",
          "myself": "yourself", "i'm": "you're", "i've": "you've",
          "i'll": "you'll"}


def _yours(text: str) -> str:
    """Said by the user, "call my mum"; said by PATCH, "call your mum"."""
    return re.sub(r"[A-Za-z']+", lambda m: _YOURS.get(m[0].lower(), m[0]), text)


class Reminders:
    def __init__(self, store: Store):
        self.store = store
        self._changed = asyncio.Event()
        self._asked: tuple[str, str, datetime] | None = None
        self._again: dict[int, float] = {}  # when to repeat one

    # --- understanding ----------------------------------------------------

    def handle(self, text: str, now: datetime | None = None) -> str | None:
        now = now or datetime.now()
        text = " ".join(text.replace("’", "'").split()).rstrip(" .!?")
        asked, self._asked = self._asked, None
        if asked and (now - asked[2]).total_seconds() < 120 \
                and len(text.split()) <= 8:
            kind, label, _ = asked
            if re.match(r"(?:never ?mind|forget it|no\b|cancel)", text, re.I):
                return "Okay, no reminder then."
            reply = self._create(kind, label, text, now, bare=True)
            if reply:
                return reply
        if m := _CANCEL.search(text):
            return self._cancel(text, m[1], now)
        if _TIMER.search(text):
            m = re.search(r"\bfor (?:the |my )([\w' ]+?)(?= for | in |$)", text)
            label = m[1] if m and not when.seconds(m[1]) else ""
            return self._create("timer", label, text, now) \
                or self._ask("timer", label, now, "For how long?")
        if _ALARM.search(text):
            return self._create("alarm", "", text, now) \
                or self._ask("alarm", "", now, "What time?")
        for m in (_REMIND.search(text), _SET_REMINDER.search(text)):
            if not m:
                continue
            # "In ten minutes, remind me": a time may come first, a story not.
            before = when.find(text[:m.start()], now)[1].strip(" ,")
            if before and not re.fullmatch(_LEAD, before + " ", re.I):
                continue
            label = when.find(text[m.end():], now)[1].strip(" ,.")
            while (shorter := _VAGUE.sub("", label).strip(" ,.")) != label:
                label = shorter
            label = re.sub(r"^please\s+", "", label, flags=re.I)
            if label and not re.match(r"(?:to|about|that|of)\b", label, re.I):
                label = "about " + label
            return self._create("reminder", label, text, now) or self._ask(
                "reminder", label, now, "Sure. When should I remind you?")
        if _LIST.search(text) or (_LEFT.search(text) and self.store.reminders()):
            return self._list(now)
        return None

    def _ask(self, kind: str, label: str, now: datetime, question: str) -> str:
        self._asked = (kind, label, now)
        return question

    def _create(self, kind: str, label: str, text: str, now: datetime,
                bare: bool = False) -> str | None:
        if kind == "timer":
            secs = when.seconds(text)
            if not secs:
                return None
            self._add(kind, label, now.timestamp() + secs, secs)
            what = f" for the {label}" if label else ""
            return f"Okay, {when.say_duration(secs)}{what}, starting now."
        due, _ = when.find(text, now, morning=kind == "alarm")
        if due is None and bare:
            # The answer to "when?" may be just "five" or "ten minutes".
            for prefix in ("in ", "at "):
                due = due or when.find(prefix + text, now,
                                       morning=kind == "alarm")[0]
        if due is None:
            return None
        self._add(kind, label, due.timestamp())
        at = when.say_time(due, now)
        if kind == "alarm":
            return f"Okay, I'll wake you {at}." if due.hour < 12 \
                else f"Okay, your alarm is set {at.replace('at ', 'for ', 1)}."
        return f"Okay, I'll remind you {at}" + (
            f" {_yours(label)}." if label else ".")

    def _add(self, kind, label, due_at, length=0) -> None:
        self.store.add_reminder(kind, label, due_at, length)
        self._changed.set()

    def _describe(self, r: Reminder, now: datetime) -> str:
        due = datetime.fromtimestamp(r.due_at)
        if r.kind == "timer":
            what = f"the {r.text} timer" if r.text else "a timer"
            return (f"{what} with "
                    f"{when.say_duration(r.due_at - now.timestamp())} left")
        if r.kind == "alarm":
            return f"an alarm {when.say_time(due, now)}"
        return f"a reminder {when.say_time(due, now)}" + (
            f" {_yours(r.text)}" if r.text else "")

    def _list(self, now: datetime) -> str:
        items = [self._describe(r, now) for r in self.store.reminders()]
        if not items:
            return "Nothing is set right now."
        more = f", and {len(items) - 4} more" if len(items) > 4 else ""
        return f"You have {'; '.join(items[:4])}{more}."

    def _cancel(self, text: str, thing: str, now: datetime) -> str:
        kind = thing.lower().rstrip("s")
        found = [r for r in self.store.reminders() if r.kind == kind]
        if not found:
            return f"There is no {kind} set."
        if re.search(r"\b(all|every|both)\b", text, re.I) or (
                thing.lower().endswith("s") and len(found) > 1):
            for r in found:
                self.cancel(r.id)
            return f"Okay, all {kind}s are gone."
        words = set(re.findall(r"\w{3,}", text.lower())) - {"the", "cancel", kind}
        # Which one was meant: by its words, else the one set last.
        r = max(found, key=lambda r: (
            len(words & set(re.findall(r"\w{3,}", r.text.lower()))), r.id))
        description = self._describe(r, now)
        self.cancel(r.id)
        return f"Okay, I cancelled {description}."

    def cancel(self, reminder_id: int) -> None:
        self.store.finish_reminder(reminder_id)
        self._changed.set()

    # --- speaking up ------------------------------------------------------

    def acknowledge(self) -> None:
        """The user said something, so they are there and have heard it."""
        for r in self.store.reminders():
            if r.spoken:
                self.store.finish_reminder(r.id)
        self._again.clear()

    @staticmethod
    def announcement(r: Reminder, now: datetime) -> str:
        due = datetime.fromtimestamp(r.due_at)
        late = now.timestamp() - r.due_at > LATE_S
        if r.kind == "timer":
            text = (f"The {r.text} timer is done." if r.text
                    else f"Your {when.say_duration(r.length)} are up.")
        elif r.kind == "alarm":
            text = (f"It's {when.say_clock(now)}. "
                    + ("Time to get up." if now.hour < 12 else "This is your alarm."))
        elif r.text:
            text = f"Hey, you wanted me to remind you {_yours(r.text)}."
        else:
            text = "Hey, this is your reminder."
        if late:
            text = f"Sorry, this is late. It was due {when.say_time(due, now)}. " \
                if due.date() == now.date() else \
                f"Sorry, this is late. It was due on {due:%A} at {when.say_clock(due)}. "
            text += Reminders.announcement(
                Reminder(r.id, r.kind, r.text, now.timestamp(), r.length,
                         r.spoken), now)
        return text

    async def run(self, ready: Callable[[], bool],
                  speak: Callable[[str], Awaitable[None]]) -> None:
        while True:
            self._changed.clear()
            now = time.time()
            waiting = [(self._again.get(r.id, r.due_at), r)
                       for r in self.store.reminders()]
            at, r = min(waiting, key=lambda x: x[0], default=(now + 3600, None))
            if r is None or at > now:
                # Capped, so that a clock change cannot make it oversleep.
                await self._sleep(min(at - now, 30))
                continue
            if not ready():
                await self._sleep(RETRY_S)
                continue
            # Counted before it is spoken: pressing the button in the middle
            # of it counts as having heard it.
            self.store.reminder_spoken(r.id)
            self._again[r.id] = now + REPEAT_S
            if r.spoken + 1 >= MAX_SPOKEN:
                self.store.finish_reminder(r.id)
            text = self.announcement(r, datetime.now())
            log.info("reminder %d (time %d)", r.id, r.spoken + 1)
            try:
                await speak(text)
            except Exception as e:
                log.warning("could not speak a reminder: %s", e)

    async def _sleep(self, seconds: float) -> None:
        try:
            await asyncio.wait_for(self._changed.wait(), max(0.01, seconds))
        except asyncio.TimeoutError:
            pass
