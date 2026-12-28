"""Hands-off acceptance run for Phases 2 and 3: a scripted conversation.

    .venv\\Scripts\\python tools/acceptance.py --llama http://<NAS-IP>:8080

Starts its own patch-core on this PC with a throwaway memory, so PATCH's real
memory is never touched, and talks to it in text. The language model runs
wherever --llama points; that is the part being measured. Speech recognition
is not part of it, and synthesis runs on the PC.

It checks that follow-up turns stay cheap, that an interruption works, that
old turns are distilled into a summary and facts in idle time, that the first
turn after that is still cheap, and that everything survives a restart.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import secrets
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import aiohttp

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from core.protocol import msg  # noqa: E402

PORT = 18765

TALK = [
    "Hey PATCH. I just got back from a hike near Brienz.",
    "My sister Lena came along. She works as a nurse in Bern.",
    "We took her dog too. He's called Biscuit and he's a complete coward.",
    "He got scared of a cow and hid behind me.",
    "I'm allergic to peanuts, so Lena had to pack two kinds of sandwiches.",
    "Next spring I want to run the Zurich marathon.",
    "Explain in one or two sentences why my legs hurt two days later.",
    "I'm drinking tea right now. I used to love coffee but I gave it up.",
]

# (question, words of which at least one must appear in the answer)
RECALL = [
    ("What's my sister called?", ["lena"]),
    ("Which food am I allergic to?", ["peanut"]),
    ("What race do I want to run?", ["marathon"]),
    ("Do you remember what the dog was scared of?", ["cow"]),
]
# It cannot know this one; the right answer admits it.
UNKNOWN = ("What did I have for lunch last Tuesday?",
           ["don't", "do not", "not sure", "no idea", "didn't", "haven't",
            "can't"])


class Core:
    """A patch-core process with its own data folder."""

    def __init__(self, llama: str, data: str):
        self.token = secrets.token_hex(8)
        self.env = dict(
            os.environ, PATCH_LLAMA_URL=llama, PATCH_PORT=str(PORT),
            PATCH_HOST="127.0.0.1", PATCH_TOKEN=self.token, PATCH_DATA=data,
            PATCH_CACHE=str(ROOT / "data" / "cache"), PATCH_IDLE_S="1",
            PATCH_STT="none",
            # Small, so that this short talk is enough to trigger compaction.
            PATCH_HISTORY_BUDGET="520")
        self.log = open(Path(data) / "core.log", "a", encoding="utf-8")
        self.turn = 0

    async def __aenter__(self):
        self.proc = subprocess.Popen([sys.executable, "-m", "core"], cwd=ROOT,
                                     env=self.env, stderr=self.log)
        self.http = aiohttp.ClientSession()
        for _ in range(240):
            if self.proc.poll() is not None:
                raise SystemExit("patch-core did not start; see its log")
            try:
                self.ws = await self.http.ws_connect(
                    f"http://127.0.0.1:{PORT}/ws")
                break
            except aiohttp.ClientError:
                await asyncio.sleep(0.5)
        await self.ws.send_str(msg("hello", token=self.token))
        return self

    async def __aexit__(self, *_):
        await self.http.close()
        self.proc.terminate()
        self.proc.wait()
        self.log.close()

    async def receive(self, kind: str, timeout: float = 240) -> dict:
        async with asyncio.timeout(timeout):
            async for m in self.ws:
                if m.type != aiohttp.WSMsgType.TEXT:
                    continue
                d = json.loads(m.data)
                if d["t"] == "say":
                    self.said.append(d["text"])
                if d["t"] == "state" and d["v"] == "error":
                    raise SystemExit(f"patch-core reports: {d.get('msg')}")
                if d["t"] == kind:
                    return d
        raise SystemExit("connection lost")

    async def say(self, text: str) -> tuple[str, dict]:
        self.turn += 1
        self.said: list[str] = []
        await self.ws.send_str(msg("text", turn=self.turn, text=text))
        metrics = await self.receive("metrics")
        reply = " ".join(self.said)
        print(f"  you:   {text}\n  PATCH: {reply}\n"
              f"         [{metrics['first_audio_ms']} ms to first audio, "
              f"{metrics['prompt_n']} new tokens, "
              f"{metrics['tok_per_s']} tok/s]", flush=True)
        return reply, metrics

    async def memory(self) -> dict:
        self.said = []
        await self.ws.send_str(msg("memory"))
        return await self.receive("memory")

    async def warmed(self, timeout: float = 240) -> None:
        async with asyncio.timeout(timeout):
            while (await self.memory())["warming"]:
                await asyncio.sleep(0.2)


async def run(llama: str, data: str) -> list[tuple[bool, str]]:
    checks: list[tuple[bool, str]] = []

    def check(ok: bool, text: str) -> None:
        checks.append((ok, text))

    print("\n== Conversation")
    async with Core(llama, data) as core:
        await core.warmed()
        turns = [(await core.say(t))[1] for t in TALK]
        news = [t["prompt_n"] for t in turns]
        audio = [t["first_audio_ms"] for t in turns]
        median = statistics.median(audio)
        check(max(news) <= 50, f"new prompt tokens per turn: max {max(news)} "
                              f"(target 50)")
        check(median < 3000, f"time to first audio, without speech "
                             f"recognition: median {median:.0f} ms (target "
                             f"under 3000)")

        print("\n== Interruption")
        core.turn += 1
        core.said = []
        await core.ws.send_str(msg("text", turn=core.turn,
                                   text="Tell me a long story about a robot."))
        # Until it speaks: the previous turn's messages must not be mistaken
        # for this one's.
        while (await core.receive("say"))["turn"] != core.turn:
            pass
        started = time.perf_counter()
        await core.ws.send_str(msg("cancel", turn=core.turn))
        while (await core.receive("state"))["v"] != "idle":
            pass
        ms = (time.perf_counter() - started) * 1000
        check(ms < 200, f"back to idle {ms:.0f} ms after cancel (target 200)")

        print("\n== Idle time: waiting for PATCH to sort its memory")
        started = time.perf_counter()
        while not (m := await core.memory())["summary"]:
            if time.perf_counter() - started > 400:
                break
            await asyncio.sleep(0.5)
        await core.warmed()
        print(f"  took {time.perf_counter() - started:.0f} s")
        print(f"  summary: {m['summary']}")
        for f in m["facts"]:
            print(f"  fact: {f['text']}")
        check(bool(m["summary"]), "old turns were summarised")
        check(bool(m["facts"]), f"{len(m['facts'])} facts were extracted")

        print("\n== First turn after compaction")
        _, t = await core.say("Alright, I'm back.")
        check(t["prompt_n"] <= 50, f"new tokens right after compaction: "
                                  f"{t['prompt_n']}")

    print("\n== After a restart")
    async with Core(llama, data) as core:
        await core.warmed()
        for question, expected in [*RECALL, UNKNOWN]:
            reply, _ = await core.say(question)
            for note in (await core.memory())["last_notes"]:
                print(f"         looked up: {note}")
            words = reply.lower().replace("’", "'")
            check(any(re.search(rf"\b{w}s?\b", words) for w in expected),
                  f"{question} -> {reply}")
    return checks


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--llama", required=True, help="e.g. http://192.168.1.20:8080")
    p.add_argument("--keep", action="store_true",
                   help="keep the temporary data folder")
    args = p.parse_args()
    data = tempfile.mkdtemp(prefix="patch-acceptance-")
    try:
        checks = asyncio.run(run(args.llama, data))
    except (SystemExit, TimeoutError) as e:
        print(f"\nstopped: {e or 'timed out'}\nlog: {Path(data) / 'core.log'}")
        sys.exit(1)
    print("\n== Result")
    for ok, text in checks:
        print(f"  {'PASS' if ok else 'FAIL'}  {text}")
    if args.keep or not all(ok for ok, _ in checks):
        print(f"\ndata and log: {data}")
    else:
        import shutil
        shutil.rmtree(data, ignore_errors=True)
    sys.exit(0 if all(ok for ok, _ in checks) else 1)


if __name__ == "__main__":
    main()
