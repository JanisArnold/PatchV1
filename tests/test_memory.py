import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from core.memory.distill import parse
from core.memory.store import Store
from core.services.stt import LocalSTT
from core.turn import speakable


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.s = Store()

    def test_search_survives_special_characters(self):
        self.s.add_exchange("a", "b")
        self.s.set_prompt_from(2)
        self.assertEqual(self.s.search('what about "quotes" AND (x)* NEAR?'), [])
        self.assertEqual(self.s.search("***"), [])

    def test_repeated_fact_counts_as_mention(self):
        for _ in range(2):
            self.s.save_distillation(0, "", [("user", "likes", "tea")])
        self.assertEqual(len(self.s.facts()), 1)

    def test_limit_prefers_pinned_and_keeps_id_order(self):
        self.s.save_distillation(0, "", [("user", "a", "1"), ("user", "b", "2"),
                                         ("user", "c", "3")])
        self.s.pin_fact("user", "a", "1")
        self.assertEqual([f.predicate for f in self.s.facts(2)], ["a", "c"])

    def test_new_value_replaces_the_old_one(self):
        self.s.save_distillation(0, "", [("user", "lives in", "Bern"),
                                         ("user", "sister", "Lena")])
        self.s.save_distillation(0, "", [("user", "lives in", "Basel"),
                                         ("user", "sister", "Mia")])
        self.assertEqual([f.value for f in self.s.facts()],
                         ["Lena", "Basel", "Mia"])

    def test_model_cannot_replace_pinned_facts(self):
        self.s.pin_fact("user", "lives in", "Bern")
        self.s.save_distillation(0, "", [("user", "lives in", "Basel")])
        self.assertEqual([f.value for f in self.s.facts()], ["Bern", "Basel"])

    def test_backup_is_a_complete_database(self):
        self.s.add_exchange("hello", "hi")
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "b" / "memory.db"
            self.s.backup(dest)
            with closing(sqlite3.connect(dest)) as db:
                n = db.execute("SELECT count(*) FROM exchanges").fetchone()[0]
        self.assertEqual(n, 1)


class DistillTests(unittest.TestCase):
    def test_parses_and_skips_malformed_lines(self):
        d = parse("SUMMARY: You hiked.\n"
                  "- FACT: The user | favourite_drink | tea.\n"
                  "FACT: no pipes here\nFACT: a | | b\n"
                  "FACT: user | asked about | black holes\nchatter")
        self.assertEqual(d.summary, "You hiked.")
        self.assertEqual(d.facts, [("user", "favourite drink", "tea")])


class SilenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_silence_never_reaches_the_engine(self):
        class Engine(LocalSTT):
            def run(self, audio):
                return "you"
        self.assertEqual(await Engine().transcribe(b"\1\0" * 16000), "")
        self.assertEqual(await Engine().transcribe(b"\0\x20" * 16000), "you")


class SpeakableTests(unittest.TestCase):
    def test_strips_markup_and_emoji(self):
        self.assertEqual(speakable("That is *great* 🎉 news!"),
                         "That is great news!")


if __name__ == "__main__":
    unittest.main()
