"""Switching the device off or on again by voice.

Only the client can do that, so this just recognises the wish; core/session.py
passes it on once the answer has been spoken. The whole utterance has to be the
command: "I should shut down my laptop" must not switch PATCH off.
"""
from __future__ import annotations

import re

_LEAD = (r"\W*(?:(?:hey|ok|okay|so|and|please|patch|can|could|would|will|you|"
         r"now|then|just|yes)\b\W*)*")
_SELF = r"(?: (?:yourself|patch|the (?:pi|raspberry(?: pi)?|device)))?"
_TAIL = r"(?:\W+(?:now|please|patch|completely|for (?:now|today|tonight)))*\W*"
_OFF = re.compile(
    rf"{_LEAD}(?:shut{_SELF} ?down{_SELF}|(?:power|turn|switch){_SELF} off{_SELF}"
    rf"|power down){_TAIL}", re.I)
_RESTART = re.compile(rf"{_LEAD}(?:restart|reboot){_SELF}{_TAIL}", re.I)

ANSWERS = {"off": "Okay, shutting down. Bye for now.",
           "restart": "Okay, restarting. Back in a minute."}
CANNOT = "I can't switch this device off from here."


def wanted(text: str) -> str | None:
    """"off", "restart", or None."""
    if _OFF.fullmatch(text):
        return "off"
    return "restart" if _RESTART.fullmatch(text) else None
