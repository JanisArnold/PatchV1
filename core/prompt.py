"""The conversation and its prompt, ordered by volatility.

    system: persona            never changes
            facts, summary     change only at compaction
    history                    append-only
    new user message           always new, always paid for
      (+ notes, on turns that ask for them)

llama-server reuses the longest common prefix with what slot 0 already
holds, so everything above the new message must stay byte-identical from one
turn to the next. Three rules follow:

- History is only appended to. When it has to shrink, it shrinks in one
  large step (compaction), never one turn at a time.
- Facts learned from a conversation enter the system block only when that
  conversation leaves the prompt. Until then the model can read the original.
- A turn's notes stay in history with it. Taking them out again would
  change text the cache already holds.

See docs/architecture.md#designing-for-the-prompt-cache.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from core.memory.distill import Distilled
from core.memory.recall import notes_for, with_notes
from core.memory.store import Exchange, Store

# Rough English average for Gemma's tokenizer. Only used to decide when to
# compact, so it does not need to be exact.
CHARS_PER_TOKEN = 4
# The chat template's wrapping around each message.
TOKENS_PER_MESSAGE = 5

MAX_CORE_FACTS = 12
# Of the model's 4096, minus the reply and a margin for the rough estimate.
MAX_PROMPT = 3500


def estimate_tokens(text: str) -> int:
    return len(text) // CHARS_PER_TOKEN + 1


@dataclass(frozen=True)
class Turn:
    """An exchange as the model saw it: `sent` includes any notes."""
    id: int
    sent: str
    reply: str

    def messages(self) -> list[dict]:
        # Templates need strict user/assistant alternation, so a turn that
        # was cancelled before its first token still gets a reply.
        return [{"role": "user", "content": self.sent},
                {"role": "assistant", "content": self.reply or "..."}]

    def tokens(self) -> int:
        return sum(estimate_tokens(m["content"]) + TOKENS_PER_MESSAGE
                   for m in self.messages())


class Conversation:
    def __init__(self, persona: str, store: Store | None = None,
                 budget: int = 1500, hard_budget: int = 3000):
        self.persona = persona
        self.store = store or Store()
        # Above `budget`, compaction is due at the next idle moment. Above
        # `hard_budget`, history must leave now or the context overflows.
        self.budget, self.hard_budget = budget, hard_budget
        self.last_notes: list[str] = []
        # What PATCH said on its own, for "what was that?" right after.
        self._announced: tuple[datetime, str] | None = None
        # The conversation continues where it was before a restart.
        self.history = [Turn(e.id, e.user_text, e.reply)
                        for e in self.store.exchanges(self.store.prompt_from)]
        self.refresh_system()

    # --- building the prompt ----------------------------------------------

    def refresh_system(self) -> None:
        """Rebuild the stable block. This invalidates the whole prompt cache,
        so it happens only here and in compaction or on a user's edit."""
        parts = [self.persona]
        facts = self.store.facts(MAX_CORE_FACTS)
        if facts:
            parts.append("What you know about the person you are talking to:\n"
                         + "\n".join(f"- {f.line()}" for f in facts))
        summary = self.store.summary()
        if summary:
            parts.append("Your earlier conversations, in short:\n" + summary)
        self.system = "\n\n".join(parts)

    def make_room(self, text: str) -> None:
        """Drop old history if a very long message would not fit otherwise.
        It stays queued for the distiller."""
        need = estimate_tokens(text) + TOKENS_PER_MESSAGE
        while self.history and self.tokens() + need > MAX_PROMPT:
            if len(self.history) > 1:
                self._drop_through(self._halfway())
            else:
                last, self.history = self.history[0].id, []
                self.store.set_prompt_from(last + 1)

    def prepare(self, user_text: str, now: datetime | None = None,
                notes_after: bool = False) -> str:
        """The user's message as it will be sent, with notes if it needs any.
        `notes_after`: the model has already read the start of the message, so
        nothing may be put in front of it."""
        self.make_room(user_text)
        now = now or datetime.now()
        self.last_notes = notes_for(user_text, self.store, now)
        said, self._announced = self._announced, None
        if said and (now - said[0]).total_seconds() < 300:
            self.last_notes.insert(0, f'A moment ago you said: "{said[1]}"')
        return with_notes(user_text, self.last_notes, notes_after)

    def preview(self, user_text: str, notes_after: bool = False) -> str:
        """What `prepare` would return, without counting as the turn."""
        kept = self.last_notes, self._announced
        try:
            return self.prepare(user_text, notes_after=notes_after)
        finally:
            self.last_notes, self._announced = kept

    def announced(self, text: str) -> None:
        self._announced = datetime.now(), text

    def messages(self, sent: str | None = None) -> list[dict]:
        out = [{"role": "system", "content": self.system}]
        for t in self.history:
            out += t.messages()
        if sent is not None:
            out.append({"role": "user", "content": sent})
        return out

    def tokens(self) -> int:
        return (estimate_tokens(self.system) + TOKENS_PER_MESSAGE
                + sum(t.tokens() for t in self.history))

    # --- growing and shrinking --------------------------------------------

    def commit(self, user_text: str, reply: str,
               sent: str | None = None) -> bool:
        """Store a finished turn. Returns True if the prompt's prefix changed
        as a result, so the caller should re-warm the cache."""
        i = self.store.add_exchange(user_text, reply)
        self.history.append(Turn(i, sent or user_text, reply))
        if self.tokens() <= self.hard_budget:
            return False
        # No idle time came in a long while. Drop the older half from the
        # prompt unsummarised; it stays queued for the distiller.
        self._drop_through(self._halfway())
        return True

    def _halfway(self) -> int:
        """Id of the last exchange in the older half, by tokens."""
        half, total = sum(t.tokens() for t in self.history) / 2, 0
        # The newest turn always stays.
        for t in self.history[:-1]:
            total += t.tokens()
            if total >= half:
                return t.id
        return self.history[-2].id if len(self.history) > 1 else 0

    def _drop_through(self, last_id: int) -> None:
        self.history = [t for t in self.history if t.id > last_id]
        if self.history:
            self.store.set_prompt_from(self.history[0].id)

    def pending(self) -> list[Exchange]:
        """The exchanges the next distillation should cover; empty if none is
        due. Bounded, so one job always fits in the background slot."""
        first, last = self.store.distilled_through + 1, None
        if first < self.store.prompt_from:
            last = self.store.prompt_from - 1
        elif self.tokens() > self.budget and len(self.history) > 1:
            last = self._halfway()
        if last is None:
            return []
        batch, size = [], 0
        for e in self.store.exchanges(first, last):
            size += estimate_tokens(e.user_text) + estimate_tokens(e.reply)
            if batch and size > self.budget:
                break
            batch.append(e)
        return batch

    def apply(self, through: int, d: Distilled) -> None:
        """Swap the distilled exchanges for their summary and facts."""
        self.store.save_distillation(through, d.summary, d.facts)
        self.history = [t for t in self.history if t.id > through]
        self.refresh_system()
