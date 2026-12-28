import asyncio
import unittest

import numpy as np

from core.listen import MAX_S, Listener
from core.prompt import MAX_PROMPT, Conversation

RATE = 16000


def noise(seconds, level=4000):
    rng = np.random.default_rng(1)
    return (rng.normal(0, level, int(RATE * seconds)).clip(-30000, 30000)
            .astype("<i2").tobytes())


class CountingSTT:
    def __init__(self):
        self.heard = []

    async def transcribe(self, pcm):
        self.heard.append(len(pcm) / 2 / RATE)
        return f"part{len(self.heard)}" if len(pcm) else ""


class ListenTests(unittest.IsolatedAsyncioTestCase):
    async def talk(self, *parts):
        self.stt, self.seen = CountingSTT(), []

        async def on_piece(text):
            self.seen.append(text)
        ear = Listener(self.stt, on_piece)
        for pcm in parts:
            for i in range(0, len(pcm), 640):
                ear.feed(pcm[i:i + 640])
            await asyncio.sleep(0)
        return ear

    async def test_short_talk_is_one_piece(self):
        ear = await self.talk(noise(4))
        self.assertEqual(await ear.finish(), "part1")
        self.assertEqual(self.seen, [])

    async def test_five_minutes_arrive_completely_and_early(self):
        sentence = noise(6) + noise(0.8, 20)
        ear = await self.talk(*[sentence] * 44)
        await asyncio.sleep(0.05)
        before = len(self.stt.heard)
        text = await ear.finish()
        self.assertGreater(before, 10)
        self.assertLess(self.stt.heard[-1], 26)      # little is left to do
        self.assertAlmostEqual(sum(self.stt.heard), 44 * 6.8, delta=0.1)
        self.assertEqual(text.split(), [f"part{i + 1}" for i in
                                        range(len(self.stt.heard))])
        self.assertTrue(text.startswith(self.seen[-1]))

    async def test_no_pause_is_cut_anyway(self):
        ear = await self.talk(noise(70))
        await ear.finish()
        self.assertLessEqual(max(self.stt.heard), 25.2)
        self.assertAlmostEqual(sum(self.stt.heard), 70, delta=0.1)

    async def test_there_is_a_limit(self):
        ear = await self.talk(noise(5) * (MAX_S // 5 + 10))
        self.assertLessEqual(ear.samples, (MAX_S + 1) * RATE)
        ear.cancel()

    async def test_long_message_makes_room(self):
        conv = Conversation("persona")
        for i in range(12):
            conv.commit(f"question {i} " + "x" * 500, "y" * 300)
        long = "word " * 1500
        sent = conv.prepare("remember when " + long, notes_after=True)
        self.assertTrue(sent.startswith("remember when"))
        self.assertLess(conv.tokens() + len(sent) // 4, MAX_PROMPT + 100)
