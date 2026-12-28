"""Turns old exchanges into a summary and facts, with one model call.

This runs in idle time on its own slot, so its cost (up to a minute on the
N100) is never on a user's turn. Everything here assumes a 2B model wrote the
answer: the format is line-based and forgiving, and anything malformed is
skipped rather than stored.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from core.memory.store import Exchange, Fact

SYSTEM = "You maintain the long-term memory of PATCH, a voice companion."

INSTRUCTIONS = """\
Update the memory. Answer with lines in exactly these forms and nothing else:

SUMMARY: <the updated summary: two to four short sentences on what was talked about, merging the old summary with the new conversation>
FACT: <subject> | <what> | <value>

Rules:
- A FACT is something lasting that the user stated about themselves or their life: names, family, pets, home, job, preferences, plans. Use "user" as the subject for the user.
- Work out who "his", "her" and "their" refer to. If the user says "my brother Tom" and then "his cat Minou", the cat is Tom's.
- If a known fact changed, write it again with the same subject and the same <what>, and the new value.
- Do not repeat known facts that did not change.
- Never list small talk, questions, moods, or anything PATCH said.
- If there is nothing new, write only the SUMMARY line.

Examples of facts:
FACT: user | brother | Tom
FACT: Tom | works as | carpenter
FACT: Tom | cat | Minou"""

# The model sometimes files the conversation itself as a fact.
_NOT_A_FACT = re.compile(r"\b(ask|asked|asks|mood|feeling|feels|question)\b")

MAX_SUMMARY_CHARS = 700
MAX_FIELD_CHARS = 80
MAX_FACTS_PER_RUN = 10


@dataclass
class Distilled:
    summary: str = ""
    facts: list[tuple[str, str, str]] = field(default_factory=list)


def build_messages(exchanges: list[Exchange], summary: str,
                   facts: list[Fact]) -> list[dict]:
    parts = [f"Old summary: {summary or '(none)'}"]
    if facts:
        parts.append("Known facts:\n" + "\n".join(
            f"{f.subject} | {f.predicate} | {f.value}" for f in facts))
    parts.append("New conversation:\n" + "\n".join(
        f"User: {e.user_text}\nPATCH: {e.reply}" for e in exchanges))
    parts.append(INSTRUCTIONS)
    return [{"role": "system", "content": SYSTEM},
            {"role": "user", "content": "\n\n".join(parts)}]


def parse(text: str) -> Distilled:
    out = Distilled()
    for line in text.splitlines():
        line = line.strip().lstrip("-*• ").replace("**", "")
        tag, _, rest = line.partition(":")
        tag, rest = tag.strip().upper(), rest.strip()
        if tag == "SUMMARY" and rest and not out.summary:
            out.summary = _clip(rest, MAX_SUMMARY_CHARS)
        elif tag == "FACT" and len(out.facts) < MAX_FACTS_PER_RUN:
            fields = [_clean(p) for p in rest.split("|")]
            if len(fields) == 3 and all(
                    0 < len(f) <= MAX_FIELD_CHARS for f in fields):
                subject, what, value = fields
                if subject.lower() in ("user", "the user", "i", "me"):
                    subject = "user"
                if not _NOT_A_FACT.search(what.lower()):
                    out.facts.append((subject, what.lower(), value))
    return out


def _clean(s: str) -> str:
    return " ".join(s.replace("_", " ").split()).strip(" .<>\"")


def _clip(s: str, limit: int) -> str:
    """Cut at a sentence end if there is one, else at a word."""
    if len(s) <= limit:
        return s
    s = s[:limit]
    end = s.rfind(". ")
    return s[:end + 1] if end > limit // 2 else s[:s.rfind(" ")]
