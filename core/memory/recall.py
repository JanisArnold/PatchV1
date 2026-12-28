"""Notes added to a single turn: old exchanges, and the date and time.

Both are volatile, so they ride with the user's message at the very end of
the prompt, and only on turns whose wording asks for them. Every note token
costs ~37 ms on the N100 before PATCH can start to answer.
"""
from __future__ import annotations

import re
from datetime import datetime

from core.memory.store import Store

# From V0's turn classifier: direct memory cues, plus references to the
# conversation itself.
MEMORY_CUE = re.compile(
    r"\b(remember|recall|remind me what|what do you know|did i (say|tell|ask|"
    r"mention)|have i (told|mentioned)|i told you|you (said|told me|mentioned)|"
    r"(we|i) (talked|spoke|were talking) about|did we (talk|discuss|say)|"
    r"last (time|week|month|year)|yesterday|earlier|previously|the other day|"
    r"what was (my|the|that|his|her)|what('s| is) my|what are my|who('s| is) my|"
    r"do you know my)\b", re.I)

TIME_CUE = re.compile(
    r"\b(what time|the time|what day|what date|the date|today|tonight|tomorrow|"
    r"yesterday|this (morning|afternoon|evening|week|weekend|month|year)|"
    r"what year|how late|how long until|days (until|till))\b", re.I)

# A question about the user themselves ("Which race do I want to run?"). The
# facts in the prompt usually answer it; one old exchange covers the rest.
PERSONAL_QUESTION = re.compile(
    r"\b(what|which|who|where|when|how|did|do|am|was|have)\b.*"
    r"\b(i|i'm|i've|my|me|mine)\b.*\?", re.I)

MAX_CHARS = 110


def notes_for(text: str, store: Store, now: datetime | None = None) -> list[str]:
    notes = []
    if TIME_CUE.search(text):
        now = now or datetime.now()
        notes.append(f"It is {now:%A}, {now.day} {now:%B %Y}, {now:%H:%M}.")
    limit = (2 if MEMORY_CUE.search(text)
             else 1 if PERSONAL_QUESTION.search(text) else 0)
    if limit:
        # Only the user's side. PATCH's replies are mostly reactions, and
        # leaving them out halves the cost.
        notes += [f'{e.created_at[:10]}, the user: "{_clip(e.user_text)}"'
                  for e in store.search(text, limit)]
    return notes


def with_notes(text: str, notes: list[str], after: bool = False) -> str:
    if not notes:
        return text
    if after:
        return text + "\n[Your notes:\n" + "\n".join(notes) + "]"
    return "[Your notes:\n" + "\n".join(notes) + "]\n" + text


def _clip(text: str) -> str:
    text = " ".join(text.split())
    if len(text) <= MAX_CHARS:
        return text
    return text[:MAX_CHARS].rsplit(" ", 1)[0] + "…"
