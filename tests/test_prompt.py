import unittest

from core.prompt import Conversation
from core.protocol import pack_audio, unpack_audio


class ConversationTests(unittest.TestCase):
    def test_order_is_system_history_new_message(self) -> None:
        c = Conversation("persona")
        c.commit("hi", "hello")
        roles = [m["role"] for m in c.messages("next")]
        self.assertEqual(roles, ["system", "user", "assistant", "user"])
        self.assertEqual(c.messages("next")[-1]["content"], "next")

    def test_history_is_append_only_below_budget(self) -> None:
        c = Conversation("persona", budget=10_000)
        c.commit("one", "a")
        before = c.messages()
        self.assertFalse(c.commit("two", "b"))
        # Everything that was there is still there, byte for byte, in order:
        # that is what keeps the cached prefix valid.
        self.assertEqual(c.messages()[:len(before)], before)

    def test_compaction_drops_older_half_in_one_step(self) -> None:
        c = Conversation("p", budget=10_000)
        for i in range(8):
            c.commit(f"user {i}", f"reply {i}")
        c.budget = 1
        self.assertTrue(c.commit("user 8", "reply 8"))
        users = [m["content"] for m in c.history if m["role"] == "user"]
        self.assertEqual(users, ["user 4", "user 5", "user 6", "user 7",
                                 "user 8"][-len(users):])
        self.assertLessEqual(len(users), 5)
        self.assertEqual(c.history[0]["role"], "user")

    def test_empty_reply_keeps_alternation(self) -> None:
        c = Conversation("p")
        c.commit("hi", "")
        self.assertEqual(c.history[-1], {"role": "assistant", "content": "..."})


class ProtocolTests(unittest.TestCase):
    def test_audio_round_trip(self) -> None:
        frame = pack_audio(7, b"\x01\x02\x03\x04")
        self.assertEqual(unpack_audio(frame), (7, b"\x01\x02\x03\x04"))

    def test_short_frame_rejected(self) -> None:
        with self.assertRaises(ValueError):
            unpack_audio(b"\x00")


if __name__ == "__main__":
    unittest.main()
