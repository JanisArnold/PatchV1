"""The conversation and its prompt, ordered by volatility.

    system: persona            never changes
    [core facts, summary]      Phase 3; change only at compaction
    history                    append-only
    new user message           always new, always paid for

llama-server reuses the longest common prefix with what slot 0 already
holds, so everything above the new message must stay byte-identical from one
turn to the next. Two rules follow: history is only ever appended to, and when
it has to shrink, it shrinks in one large step (compaction), never one turn at
a time. See docs/architecture.md#designing-for-the-prompt-cache.
"""
from __future__ import annotations

from dataclasses import dataclass, field

# Rough English average for Gemma's tokenizer. Only used to decide when to
# compact, so it does not need to be exact.
CHARS_PER_TOKEN = 4


def estimate_tokens(text: str) -> int:
    return len(text) // CHARS_PER_TOKEN + 1


@dataclass
class Conversation:
    persona: str
    budget: int = 1500
    history: list[dict] = field(default_factory=list)

    def system(self) -> str:
        # Phase 3 appends core facts and the running summary here.
        return self.persona

    def messages(self, user_text: str | None = None) -> list[dict]:
        out = [{"role": "system", "content": self.system()}, *self.history]
        if user_text is not None:
            out.append({"role": "user", "content": user_text})
        return out

    def tokens(self) -> int:
        return sum(estimate_tokens(m["content"]) + 4 for m in self.messages())

    def commit(self, user_text: str, reply: str) -> bool:
        """Append a finished turn. Returns True if it triggered compaction,
        which changes the prefix, so the caller should re-warm the cache."""
        self.history.append({"role": "user", "content": user_text})
        # An empty reply (cancelled before the first token) still records the
        # user's turn; templates need strict user/assistant alternation.
        self.history.append({"role": "assistant", "content": reply or "..."})
        if self.tokens() <= self.budget:
            return False
        self.compact()
        return True

    def compact(self) -> None:
        # Drop the older half of the turns in one step. Phase 3 summarises
        # them into the system block instead of discarding them.
        pairs = len(self.history) // 2
        keep = pairs - pairs // 2
        self.history = self.history[-2 * keep:] if keep else []
