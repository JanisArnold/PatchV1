"""The Pi client against the real server, with a fake microphone, speaker and
llama. What needs a Pi, meaning ALSA, GPIO and the panel, is not covered."""
import asyncio
import unittest
from collections import deque

from core.power import wanted
from core.protocol import CAPTURE_RATE, SERVER_TURNS
from pi.audio import FRAME_BYTES, loudness
from pi.client import Client
from tests import test_session


class FakeMic:
    def __init__(self):
        self.on_frame, self.level = None, 0.0
        self.preroll = deque([b"\1\0" * (FRAME_BYTES // 2)] * 10, maxlen=10)


class FakeSpeaker:
    """Keeps "playing" until told otherwise, as a real one does while the
    server is long finished."""

    def __init__(self):
        self.playing, self.level = False, 0.0
        self.heard, self.finished, self.stops = 0, False, 0

    def start(self, rate):
        self.playing, self.rate = True, rate
        self.heard, self.finished = 0, False

    def feed(self, pcm):
        self.heard += len(pcm)

    def finish(self):
        self.finished = True

    def stop(self):
        self.playing = False
        self.stops += 1


class PiClientTests(unittest.IsolatedAsyncioTestCase):
    start = test_session.SessionTests.start

    async def boot(self, **options):
        await self.start(**options)
        url = str(self.core_srv.make_url("/ws")).replace("http", "ws", 1)
        self.mic, self.speaker = FakeMic(), FakeSpeaker()
        self.switched = []
        self.client = Client(url, "", self.mic, self.speaker,
                             power=self.switched.append)
        self.assertEqual(self.client.state, "disconnected")
        self.job = asyncio.create_task(self.client.run())
        await self.until(lambda: self.client.connected)

    async def asyncTearDown(self):
        self.job.cancel()
        await asyncio.gather(self.job, return_exceptions=True)
        await test_session.SessionTests.asyncTearDown(self)

    async def until(self, condition, timeout=5):
        async with asyncio.timeout(timeout):
            while not condition():
                await asyncio.sleep(0.01)

    async def talk(self, seconds=0.35):
        self.client.press()
        self.assertEqual(self.client.state, "listening")
        self.mic.on_frame(b"\0" * FRAME_BYTES)
        await asyncio.sleep(seconds)
        self.client.release()

    async def test_press_talk_hear(self):
        await self.boot()
        await self.talk()
        self.assertEqual(self.client.state, "thinking")
        await self.until(lambda: self.speaker.finished)
        self.assertEqual(self.speaker.heard, 20000)
        await self.until(lambda: self.client.server_state == "idle")
        # The server is done, the loudspeaker is not.
        self.assertEqual(self.client.state, "speaking")
        self.speaker.playing = False
        self.assertEqual(self.client.state, "idle")

    async def test_preroll_is_sent_first(self):
        await self.boot()
        self.client.press()
        await self.until(lambda: self.server.session.ear and self.server.session.ear.samples * 2
                         >= 10 * FRAME_BYTES)
        self.assertEqual(bytes(self.server.session.ear._rest[:2]), b"\1\0")
        self.client.release()

    async def test_slip_of_the_finger_is_ignored(self):
        await self.boot()
        await self.talk(seconds=0)
        await asyncio.sleep(0.2)
        self.assertEqual(self.client.state, "idle")
        self.assertEqual(self.conv.history, [])

    async def test_pressing_interrupts(self):
        await self.boot(llama_delay=0.1)
        await self.talk()
        await self.until(lambda: self.client.state == "speaking")
        self.client.press()
        self.assertEqual(self.client.state, "listening")
        self.assertFalse(self.speaker.playing)
        await asyncio.wait_for(self.fake.aborted.wait(), 2)
        heard = self.speaker.heard
        await asyncio.sleep(0.3)
        self.assertEqual(self.speaker.heard, heard)  # late audio is dropped
        self.client.release()

    async def test_reminder_is_heard_and_pressing_ends_it(self):
        await self.boot()
        await self.talk()  # so that both sides have counted a turn
        await self.until(lambda: self.speaker.finished)
        self.speaker.playing = False
        self.server.session._audible_until = 0
        self.server.reminders._add("reminder", "to stretch", 0)
        await self.until(lambda: self.client.hearing >= SERVER_TURNS
                         and self.speaker.finished)
        self.assertGreater(self.speaker.heard, 10000)  # chime and sentence
        self.assertEqual(self.client.state, "speaking")
        self.assertEqual(len(self.conv.store.reminders()), 1)
        self.client.press()
        await self.until(lambda: not self.conv.store.reminders())
        self.client.release()

    async def test_survives_an_outage(self):
        await self.boot()
        self.client.press()
        await self.server.session.ws.close()
        await self.until(lambda: self.client.state == "disconnected")
        self.assertIsNone(self.mic.on_frame)
        self.client.press()  # must do nothing
        await self.until(lambda: self.client.connected)
        await self.talk()
        await self.until(lambda: self.speaker.finished)


    async def test_shut_down_waits_for_the_goodbye(self):
        await self.boot(stt_text="Please shut down.")
        await self.talk()
        await self.until(lambda: self.speaker.finished)
        await asyncio.sleep(0.2)
        self.assertEqual(self.switched, [])     # still speaking
        self.speaker.playing = False
        await self.until(lambda: self.switched == ["off"])
        self.assertEqual(self.client.state, "disconnected")

    async def test_pressing_the_button_keeps_it_on(self):
        await self.boot(stt_text="Shut down.")
        await self.talk()
        await self.until(lambda: self.client._power_job)
        self.client.press()
        await asyncio.sleep(0.8)
        self.assertEqual(self.switched, [])
        self.client.release()


class PowerPhraseTests(unittest.TestCase):
    def test_only_the_bare_command_counts(self):
        for text in ("Shut down.", "Hey Patch, please shut yourself down",
                     "Can you turn off, please?", "Power off", "Shutdown now.",
                     "Turn yourself off for tonight."):
            self.assertEqual(wanted(text), "off", text)
        for text in ("Restart.", "Could you reboot the Pi?"):
            self.assertEqual(wanted(text), "restart", text)
        for text in ("I should shut down my laptop", "Turn off the timer",
                     "They shut down the factory.", "Shut up",
                     "How do I shut down?", "Turn off the light"):
            self.assertIsNone(wanted(text), text)


class LoudnessTests(unittest.TestCase):
    def test_range(self):
        self.assertEqual(loudness(b""), 0.0)
        self.assertEqual(loudness(b"\0\0" * CAPTURE_RATE), 0.0)
        self.assertEqual(loudness(b"\xff\x7f" * 1000), 1.0)


if __name__ == "__main__":
    unittest.main()
