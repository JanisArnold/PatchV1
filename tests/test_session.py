"""End to end over a real WebSocket, with a fake llama-server and fake
STT/TTS, so the whole turn lifecycle is tested without the NAS."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer

from core.config import Config
from core.prompt import Conversation
from core.protocol import msg, pack_audio, unpack_audio
from core.server import Server
from core.services.llama import Llama
from core.turn import Services

REPLY = ["Sure", ", that", " works", " fine. ", "Want", " anything", " else", "?"]


class FakeLlama:
    def __init__(self, delay=0.0):
        self.delay = delay
        self.completions = []
        self.aborted = asyncio.Event()
        self.background_reply = [
            "SUMMARY: You talked about a hike.\n", "FACT: user | sister | Lena\n"]

    def app(self):
        app = web.Application()
        app.router.add_get("/health", self.health)
        app.router.add_get("/props", self.props)
        app.router.add_post("/apply-template", self.template)
        app.router.add_post("/completion", self.completion)
        return app

    async def health(self, _request):
        return web.json_response({"status": "ok"})

    async def props(self, _request):
        return web.json_response({"total_slots": 2})

    async def template(self, request):
        body = await request.json()
        text = "".join(f"<{m['role']}>{m['content']}" for m in body["messages"])
        return web.json_response({"prompt": text})

    async def completion(self, request):
        body = await request.json()
        self.completions.append(body)
        timings = {"prompt_n": 12, "prompt_ms": 400.0,
                   "predicted_n": len(REPLY), "predicted_ms": 800.0}
        if not body.get("stream"):
            return web.json_response({"content": "", "timings": timings})
        resp = web.StreamResponse()
        await resp.prepare(request)
        try:
            for piece in self.background_reply if body["id_slot"] == 1 else REPLY:
                await asyncio.sleep(self.delay)
                await resp.write(b"data: " + json.dumps(
                    {"content": piece, "stop": False}).encode() + b"\n\n")
            await resp.write(b"data: " + json.dumps(
                {"content": "", "stop": True, "timings": timings}).encode()
                + b"\n\n")
        except (ConnectionResetError, asyncio.CancelledError):
            self.aborted.set()
            raise
        return resp


class FakeSTT:
    def __init__(self, text="what's up"):
        self.text = text

    async def transcribe(self, pcm):
        return self.text


class FakeTTS:
    rate = 22050

    async def synthesize(self, text):
        return b"\x00\x01" * 5000  # a bit over two frames


class SessionTests(unittest.IsolatedAsyncioTestCase):
    async def start(self, llama_delay=0.0, stt_text="what's up", token="",
                    llama_up=True, budget=1500, idle_s=60.0):
        self.fake = FakeLlama(llama_delay)
        if llama_up:
            self.llama_srv = TestServer(self.fake.app())
            await self.llama_srv.start_server()
            url = str(self.llama_srv.make_url("")).rstrip("/")
        else:
            url = "http://127.0.0.1:9"  # nothing listens there
        self.tmp = tempfile.TemporaryDirectory()
        self.log_path = Path(self.tmp.name) / "turns.jsonl"
        self.conv = Conversation("persona", budget=budget)
        svc = Services(llama=Llama(url), stt=FakeSTT(stt_text), tts=FakeTTS(),
                       log_path=self.log_path)
        self.server = Server(
            Config(token=token, llama_url=url, idle_s=idle_s, backups=False),
            self.conv, svc)
        self.core_srv = TestServer(self.server.app())
        await self.core_srv.start_server()
        self.http = aiohttp.ClientSession()

    async def asyncTearDown(self):
        await self.http.close()
        await self.core_srv.close()
        if getattr(self, "llama_srv", None):
            await self.llama_srv.close()
        self.tmp.cleanup()

    async def connect(self, token=""):
        ws = await self.http.ws_connect(self.core_srv.make_url("/ws"))
        await ws.send_str(msg("hello", token=token))
        return ws

    async def collect(self, ws, until, timeout=5.0):
        """Read messages until `until(events)` is true. Events are dicts for
        JSON and ("audio", turn, n_bytes) tuples for binary frames."""
        events = []
        async with asyncio.timeout(timeout):
            while not until(events):
                m = await ws.receive()
                if m.type == aiohttp.WSMsgType.TEXT:
                    events.append(json.loads(m.data))
                elif m.type == aiohttp.WSMsgType.BINARY:
                    turn, pcm = unpack_audio(m.data)
                    events.append(("audio", turn, len(pcm)))
                else:
                    break
        return events

    @staticmethod
    def states(events):
        return [e["v"] for e in events if isinstance(e, dict)
                and e.get("t") == "state"]

    async def speak(self, ws, turn):
        await ws.send_str(msg("utterance_start", turn=turn))
        await ws.send_bytes(pack_audio(turn, b"\x00\x00" * 16000))
        await ws.send_str(msg("utterance_end", turn=turn))

    async def test_full_turn(self):
        await self.start()
        ws = await self.connect()
        await self.collect(ws, lambda ev: self.states(ev) == ["idle"])
        await self.speak(ws, 1)
        events = await self.collect(
            ws, lambda ev: self.states(ev)[-1:] == ["idle"]
            and "speaking" in self.states(ev))

        self.assertEqual(self.states(events),
                         ["listening", "thinking", "speaking", "idle"])
        kinds = [e["t"] if isinstance(e, dict) else e[0] for e in events]
        # Audio is announced, then sent, then closed, all for turn 1.
        self.assertLess(kinds.index("speech_start"), kinds.index("audio"))
        self.assertLess(kinds.index("audio"), kinds.index("speech_end"))
        self.assertTrue(all(e[1] == 1 for e in events if isinstance(e, tuple)))
        self.assertEqual(sum(e[2] for e in events if isinstance(e, tuple)),
                         2 * 10000)  # two sentences of 10000 bytes each

        self.assertEqual(self.conv.history[-1].reply,
                         "Sure, that works fine. Want anything else?")
        call = self.fake.completions[-1]
        self.assertEqual(call["id_slot"], 0)
        self.assertTrue(call["cache_prompt"])
        self.assertTrue(call["prompt"].endswith("<user>what's up"))

        rec = json.loads(self.log_path.read_text().splitlines()[-1])
        self.assertEqual(rec["outcome"], "ok")
        self.assertEqual(rec["prompt_n"], 12)
        self.assertEqual(rec["sentences"], 2)
        self.assertIsNotNone(rec["first_audio_ms"])
        await ws.close()

    async def test_empty_transcript_says_nothing(self):
        await self.start(stt_text="  ")
        ws = await self.connect()
        await self.speak(ws, 1)
        events = await self.collect(
            ws, lambda ev: self.states(ev)[-2:] == ["thinking", "idle"])
        self.assertNotIn("speech_start",
                         [e.get("t") for e in events if isinstance(e, dict)])
        self.assertEqual(self.conv.history, [])
        await ws.close()

    async def test_cancel_stops_generation(self):
        await self.start(llama_delay=0.3)
        ws = await self.connect()
        await self.speak(ws, 1)
        await self.collect(ws, lambda ev: "thinking" in self.states(ev))
        await asyncio.sleep(0.5)  # a token or two in
        await ws.send_str(msg("cancel", turn=1))
        events = await self.collect(
            ws, lambda ev: self.states(ev)[-1:] == ["idle"])
        self.assertNotIn("speaking", self.states(events))
        # Closing the stream is what stops llama-server generating.
        await asyncio.wait_for(self.fake.aborted.wait(), 2)
        rec = json.loads(self.log_path.read_text().splitlines()[-1])
        self.assertEqual(rec["outcome"], "cancelled")
        # The partial reply is kept: those tokens are in the KV cache.
        self.assertEqual(self.conv.history[0].sent, "what's up")
        await ws.close()

    async def test_barge_in_with_new_utterance(self):
        await self.start(llama_delay=0.3)
        ws = await self.connect()
        await self.speak(ws, 1)
        await self.collect(ws, lambda ev: "thinking" in self.states(ev))
        await asyncio.sleep(0.5)  # generation under way
        await ws.send_str(msg("utterance_start", turn=2))
        events = await self.collect(
            ws, lambda ev: "listening" in self.states(ev))
        self.assertEqual(self.states(events)[-1], "listening")
        await asyncio.wait_for(self.fake.aborted.wait(), 2)
        await ws.close()

    async def test_llama_down_is_an_error_not_a_hang(self):
        await self.start(llama_up=False)
        ws = await self.connect()
        await self.speak(ws, 1)
        events = await self.collect(
            ws, lambda ev: "error" in self.states(ev))
        self.assertEqual(self.states(events)[-1], "error")
        self.assertEqual(self.conv.history, [])
        await ws.close()

    async def test_wrong_token_is_rejected(self):
        await self.start(token="secret")
        ws = await self.connect(token="nope")
        m = await ws.receive(timeout=2)
        self.assertEqual(m.type, aiohttp.WSMsgType.CLOSE)
        ws2 = await self.connect(token="secret")
        m = await ws2.receive(timeout=2)
        self.assertEqual(json.loads(m.data)["t"], "welcome")
        await ws2.close()

    async def test_cache_is_warmed_at_startup(self):
        await self.start()
        await asyncio.wait_for(self._wait_for_warm(), 3)
        warm = self.fake.completions[0]
        self.assertEqual(warm["n_predict"], 0)
        self.assertEqual(warm["id_slot"], 0)

    async def test_warm_up_waits_until_the_turn_is_in_the_history(self):
        await self.start()
        await self._wait_for_warm()
        ws = await self.connect()
        speaking, go_on = asyncio.Event(), asyncio.Event()

        async def slow(text):
            speaking.set()
            await go_on.wait()
            return b"\x00\x01" * 5000
        self.server.svc.tts.synthesize = slow
        await ws.send_str(msg("text", turn=1, text="hello"))
        await asyncio.wait_for(speaking.wait(), 3)
        # Generation ends while the voice is still busy. A warm-up now would
        # not know this turn yet.
        before = len(self.fake.completions)
        self.server.schedule_warm()
        await asyncio.sleep(0.3)
        self.assertEqual(len(self.fake.completions), before)
        go_on.set()
        await self.collect(ws, lambda ev: any(
            isinstance(e, dict) and e.get("t") == "metrics" for e in ev))
        async with asyncio.timeout(3):
            while self.server.svc.warming:
                await asyncio.sleep(0.02)
        warm = [c for c in self.fake.completions if c["n_predict"] == 0]
        self.assertGreater(len(warm), 1)
        for c in warm[1:]:
            self.assertIn("anything else?", c["prompt"])

    async def test_typed_turn_skips_recognition(self):
        await self.start(stt_text="not this")
        ws = await self.connect()
        await ws.send_str(msg("text", turn=1, text="hello there"))
        await self.collect(ws, lambda ev: "speaking" in self.states(ev)
                           and self.states(ev)[-1] == "idle")
        self.assertEqual(self.conv.history[0].sent, "hello there")
        await ws.close()

    async def test_idle_time_distils_and_rewarms(self):
        await self.start(budget=1, idle_s=0.05)
        ws = await self.connect()
        for turn in (1, 2):
            await ws.send_str(msg("text", turn=turn, text=f"message {turn}"))
            await self.collect(ws, lambda ev: "speaking" in self.states(ev)
                               and self.states(ev)[-1] == "idle")
        async with asyncio.timeout(3):
            while "Lena" not in self.conv.system or \
                    self.fake.completions[-1]["n_predict"] != 0:
                await asyncio.sleep(0.02)
        self.assertIn("talked about a hike", self.conv.system)
        # Only the job used slot 1, and the new prefix went back to slot 0.
        self.assertEqual({c["id_slot"] for c in self.fake.completions
                          if "New conversation:" in c["prompt"]}, {1})
        self.assertIn("Lena", self.fake.completions[-1]["prompt"])
        await ws.close()

    async def test_speaking_interrupts_background_work(self):
        await self.start(budget=1, idle_s=0.05)
        self.conv.commit("a", "b")
        self.conv.commit("c", "d")
        self.fake.background_reply = ["SUMMARY: slow"] * 50
        self.fake.delay = 0.1
        ws = await self.connect()
        async with asyncio.timeout(3):
            while 1 not in [c["id_slot"] for c in self.fake.completions]:
                await asyncio.sleep(0.02)
        await asyncio.sleep(0.15)
        await ws.send_str(msg("utterance_start", turn=1))
        await asyncio.wait_for(self.fake.aborted.wait(), 2)
        self.assertEqual(len(self.conv.history), 2)  # nothing half-applied
        await ws.close()

    async def test_memory_can_be_read_and_edited(self):
        await self.start()
        ws = await self.connect()

        async def ask(*a, **k):
            await ws.send_str(msg(*a, **k))
            ev = await self.collect(ws, lambda ev: any(
                isinstance(e, dict) and e["t"] == "memory" for e in ev))
            return ev[-1]
        m = await ask("remember", text="allergic to peanuts")
        self.assertIn("allergic to peanuts", self.conv.system)
        self.assertTrue(m["facts"][0]["pinned"])
        m = await ask("forget", id=m["facts"][0]["id"])
        self.assertEqual(m["facts"], [])
        self.assertNotIn("peanuts", self.conv.system)
        await ws.close()

    async def test_reminder_command_skips_the_model(self):
        await self.start()
        ws = await self.connect()
        await self._wait_for_warm()
        before = [c for c in self.fake.completions if c.get("stream")]
        await ws.send_str(msg("text", turn=1, text="Set a timer for ten minutes"))
        events = await self.collect(ws, lambda ev: "speaking" in self.states(ev)
                                    and self.states(ev)[-1] == "idle")
        said = [e["text"] for e in events if isinstance(e, dict) and e["t"] == "say"]
        self.assertEqual(said, ["Okay, 10 minutes, starting now."])
        self.assertEqual([c for c in self.fake.completions if c.get("stream")], before)
        await ws.close()

    async def test_web_page(self):
        await self.start(token="secret")
        url = self.core_srv.make_url
        key = {"Authorization": "Bearer secret"}
        async with self.http.get(url("/")) as r:
            self.assertIn("PATCH", await r.text())
        for headers in ({}, {"Authorization": "Bearer wröng"}):
            async with self.http.get(url("/api/state"), headers=headers) as r:
                self.assertEqual(r.status, 401)
        async with self.http.post(url("/api/facts"), headers=key, json={"text": "likes tea"}):
            pass
        async with self.http.post(url("/api/say"), headers=key, json={"text": "hello"}) as r:
            self.assertEqual(await r.text(), "Sure, that works fine.\nWant anything else?\n")
        async with self.http.post(url("/api/say"), headers=key, data="x") as r:
            self.assertEqual(r.status, 415)
        async with self.http.get(url("/api/state"), headers=key) as r:
            s = await r.json()
        self.assertEqual(s["facts"][0]["text"], "note: likes tea")
        self.assertEqual(s["turns"][0]["user"], "hello")
        async with self.http.delete(url(f"/api/facts/{s['facts'][0]['id']}"), headers=key):
            pass
        self.assertEqual(self.conv.store.facts(), [])

    async def test_device_interrupts_the_web_page(self):
        await self.start(llama_delay=0.2)
        ws = await self.connect()

        async def ask():
            async with self.http.post(self.core_srv.make_url("/api/say"),
                                      json={"text": "hello"}) as r:
                return await r.text()
        answer = asyncio.create_task(ask())
        await asyncio.sleep(0.5)
        await ws.send_str(msg("utterance_start", turn=1))
        self.assertIn("(interrupted)", await asyncio.wait_for(answer, 2))
        await ws.close()

    async def _wait_for_warm(self):
        while not self.fake.completions:
            await asyncio.sleep(0.02)


if __name__ == "__main__":
    unittest.main()
