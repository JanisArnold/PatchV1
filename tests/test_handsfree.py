"""Hands-free over a real WebSocket. Loud frames count as speech, and the fake
recogniser reads which sentence it is from the loudness."""
import asyncio
import unittest

import numpy as np

from core import handsfree, session
from core.protocol import OPEN_MIC, msg, pack_audio
from tests import test_session

QUIET = b"\0\0" * 1600   # 0.1 s


class ScriptSTT:
    def __init__(self, *sentences):
        self.sentences = sentences
        self.calls = 0

    def say(self, n, seconds=1.0):
        return np.full(int(16000 * seconds), (n + 1) * 1000, "<i2").tobytes()

    async def transcribe(self, pcm):
        self.calls += 1
        a = np.frombuffer(pcm, np.int16) // 1000
        heard = [int(v) - 1 for i, v in enumerate(a)
                 if v and (i == 0 or a[i - 1] != v)]
        return " ".join(self.sentences[n] for n in heard)


class HandsFreeTests(unittest.IsolatedAsyncioTestCase):
    start = test_session.SessionTests.start
    connect = test_session.SessionTests.connect
    collect = test_session.SessionTests.collect
    states = staticmethod(test_session.SessionTests.states)
    asyncTearDown = test_session.SessionTests.asyncTearDown

    async def boot(self, *sentences):
        await self.start()
        self.addCleanup(setattr, session, "ECHO_S", session.ECHO_S)
        session.ECHO_S = 0.0
        self.stt = self.server.svc.stt = ScriptSTT(*sentences)
        self.server.svc.tts.rate = 200000      # speaks in no time
        self.server.svc.make_vad = lambda: (
            lambda f: float(np.abs(np.frombuffer(f, np.int16)).max() > 500))
        self.ws = await self.connect()
        await self.ws.send_str(msg("mic", open=True))
        await self.collect(self.ws, lambda ev: "idle" in self.states(ev))
        self.mic = self.server.session.mic

    async def play(self, *parts):
        """Numbers are sentences, floats are silence in seconds."""
        for p in parts:
            pcm = (self.stt.say(p) if isinstance(p, int)
                   else QUIET * round(p * 10))
            for i in range(0, len(pcm), 3200):
                await self.ws.send_bytes(pack_audio(OPEN_MIC, pcm[i:i + 3200]))
                await asyncio.sleep(0.002)

    async def answer(self):
        events = await self.collect(self.ws, lambda ev: any(
            isinstance(e, dict) and e.get("t") == "metrics" for e in ev))
        return next(e["text"] for e in events if isinstance(e, dict)
                    and e.get("t") == "transcript")

    def asked(self):
        return [c for c in self.fake.completions if c["n_predict"]]

    async def test_name_wakes_it_and_is_removed(self):
        await self.boot("Hey Patch, what's the time?")
        await self.play(0.5, 0, 1.3)
        self.assertEqual(await self.answer(), "What's the time?")

    async def test_other_talk_is_ignored(self):
        await self.boot("Did you see the news?", "Hey Patch, hello there.")
        await self.play(0.3, 0, 1.5, 0, 1.5)
        self.assertEqual(self.mic.mode, handsfree.WAITING)
        self.assertEqual(self.asked(), [])
        await self.play(1, 1.3)
        self.assertEqual(await self.answer(), "Hello there.")

    async def test_name_alone_waits_for_the_question(self):
        await self.boot("Hey Patch.", "Tell me a joke.")
        await self.play(0.3, 0, 3.0)
        self.assertEqual(self.mic.mode, handsfree.ACTIVE)
        await self.play(1, 1.3)
        self.assertEqual(await self.answer(), "Tell me a joke.")

    async def test_follow_up_needs_no_name_for_a_while(self):
        await self.boot("Hey Patch, hello.", "And why?", "Something else.")
        await self.play(0.3, 0, 1.3)
        await self.answer()
        await self.play(1.0)
        await asyncio.sleep(0.3)
        await self.play(0.5)
        self.assertEqual(self.mic.mode, handsfree.ATTENDING)
        await self.play(1, 1.3)
        self.assertEqual(await self.answer(), "And why?")
        await asyncio.sleep(0.3)
        await self.play(9.0)
        self.assertEqual(self.mic.mode, handsfree.WAITING)
        await self.play(2, 1.5)
        self.assertEqual(len(self.asked()), 2)

    async def test_just_listen_until_thats_it(self):
        await self.boot("Hey Patch, just listen.", "I went out.",
                        "Then it rained.", "That's it.")
        await self.play(0.3, 0, 1.3)
        await asyncio.sleep(0.1)
        await self.play(0.5, 1, 5.0, 2, 5.0)
        self.assertEqual(self.asked(), [])
        await self.play(3, 1.2)
        self.assertEqual(await self.answer(), "I went out. Then it rained")

    async def test_name_in_the_middle_of_talking(self):
        await self.boot("I think it works like this", "so let us see",
                        "hey Patch, how's the weather?")
        for n in (0, 1, 0, 1):
            await self.play(n)
        self.assertEqual(self.asked(), [])
        await self.play(2, 1.3)
        self.assertEqual(await self.answer(), "How's the weather?")

    async def test_never_mind_ends_it_silently(self):
        await self.boot("Hey Patch, never mind.")
        await self.play(0.3, 0, 1.3, 0.5)
        await asyncio.sleep(0.1)
        self.assertEqual(self.asked(), [])
        self.assertEqual(self.server.session.state, "idle")


    async def test_question_is_understood_before_the_pause_is_over(self):
        await self.boot("Hey Patch, what's the time?")
        await self.play(0.5, 0, 0.8)    # a second of silence would end it
        await asyncio.sleep(0.1)
        self.assertEqual(self.mic.mode, handsfree.ACTIVE)
        self.assertIn("What's the time?", self.fake.completions[-1]["prompt"])
        self.assertEqual(self.asked(), [])
        calls = self.stt.calls
        await self.play(0.5)
        self.assertEqual(await self.answer(), "What's the time?")
        self.assertEqual(self.stt.calls, calls)     # not transcribed again

    async def test_going_on_after_a_short_pause(self):
        await self.boot("Hey Patch, tell me", "a joke", "about cows.")
        await self.play(0.5, 0, 0.7, 1, 0.7, 2, 1.3)
        self.assertEqual(await self.answer(), "Tell me a joke about cows.")
        self.assertEqual(len(self.asked()), 1)


class PhraseTests(unittest.TestCase):
    def test_phrases_as_people_really_say_them(self):
        for text, rest in [
                ("Okay, so um just listen for now. Um", ""),
                ("Can you just listen? I was at the lake", "I was at the lake"),
                ("I just listen to music", None),
                ("Listen, I tell you what", None)]:
            m = handsfree.JUST_LISTEN.match(text)
            self.assertEqual(m and text[m.end():], rest, text)
        for text, ends in [
                ("Um wait, wait, wait. Wasn't there like a command? Ah, I have "
                 "to say it in the beginning. Um okay, never mind, never mind.",
                 True),
                ("Um, stop.", True), ("Never mind the rain, was it fun?", False),
                ("Stop the timer", False)]:
            self.assertEqual(bool(handsfree.NEVER_MIND.match(text)), ends, text)
        self.assertEqual(
            handsfree.without_call("Let's try again. Hey, Patch, how are you?"),
            "How are you?")
        story = "So the hey patch command kind of works"
        self.assertEqual(handsfree.without_name(story), story)


if __name__ == "__main__":
    unittest.main()
