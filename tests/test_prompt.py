import unittest
from datetime import datetime

from core.memory.distill import Distilled
from core.prompt import Conversation
from core.protocol import pack_audio, unpack_audio


class ConversationTests(unittest.TestCase):
    def test_order_is_system_history_new_message(self):
        c = Conversation("persona")
        c.commit("hi", "hello")
        roles = [m["role"] for m in c.messages("next")]
        self.assertEqual(roles, ["system", "user", "assistant", "user"])

    def test_history_is_append_only_below_budget(self):
        c = Conversation("persona")
        sent = c.prepare("what time is it?")
        self.assertIn("It is", sent)
        self.assertFalse(c.commit("what time is it?", "Noon.", sent))
        before = c.messages()
        self.assertFalse(c.commit("two", "b"))
        # Byte for byte, notes included: that keeps the cached prefix valid.
        self.assertEqual(c.messages()[:len(before)], before)

    def test_cancelled_before_first_token_keeps_alternation(self):
        c = Conversation("p")
        c.commit("hi", "")
        self.assertEqual(c.messages()[-1],
                         {"role": "assistant", "content": "..."})

    def test_nothing_pending_below_budget(self):
        c = Conversation("p")
        c.commit("hi", "hello")
        self.assertEqual(c.pending(), [])

    def test_compaction_swaps_older_half_for_summary_and_facts(self):
        c = Conversation("p", budget=1)
        for i in range(8):
            c.commit(f"user {i}", f"reply {i}")
        c.budget = 60
        batch = c.pending()
        self.assertEqual(batch[0].user_text, "user 0")
        c.apply(batch[-1].id, Distilled("They counted.",
                                        [("user", "likes", "counting")]))
        self.assertEqual(c.history[0].id, batch[-1].id + 1)
        self.assertEqual(c.history[-1].sent, "user 7")
        self.assertIn("They counted.", c.system)
        self.assertIn("- likes: counting", c.system)

    def test_overflow_leaves_the_prompt_but_stays_queued(self):
        c = Conversation("p", budget=50, hard_budget=100)
        dropped = [c.commit(f"user {i}", "a reply") for i in range(12)]
        self.assertIn(True, dropped)
        self.assertLessEqual(c.tokens(), 100)
        # Unsummarised exchanges are distilled from the oldest on, none lost.
        self.assertEqual(c.pending()[0].user_text, "user 0")

    def test_restart_continues_the_conversation(self):
        a = Conversation("p", budget=1)
        for i in range(4):
            a.commit(f"user {i}", "ok")
        a.apply(2, Distilled("Two things."))
        b = Conversation("p", store=a.store)
        self.assertEqual(b.messages(), a.messages())

    def test_old_exchanges_are_recalled_only_on_cue(self):
        c = Conversation("p", budget=1)
        c.commit("My dog Rex ate a shoe", "Oh no, Rex!")
        c.commit("filler", "ok")
        self.assertNotIn("shoe", c.prepare("Do you remember my dog?"))
        c.apply(1, Distilled("Dog talk."))
        self.assertIn("ate a shoe", c.prepare("Do you remember my dog?"))
        self.assertEqual(c.prepare("My dog is asleep."), "My dog is asleep.")

    def test_time_note(self):
        c = Conversation("p")
        sent = c.prepare("What day is it?", datetime(2026, 12, 22, 9, 5))
        self.assertIn("It is Tuesday, 22 December 2026, 09:05.", sent)


class ProtocolTests(unittest.TestCase):
    def test_audio_round_trip(self):
        frame = pack_audio(7, b"\x01\x02\x03\x04")
        self.assertEqual(unpack_audio(frame), (7, b"\x01\x02\x03\x04"))

    def test_short_frame_rejected(self):
        with self.assertRaises(ValueError):
            unpack_audio(b"\x00")


if __name__ == "__main__":
    unittest.main()
