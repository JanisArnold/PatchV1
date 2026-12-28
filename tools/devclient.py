"""Laptop stand-in for the Pi: push-to-talk with the Enter key.

    py tools/devclient.py --url ws://localhost:8765/ws

Enter starts talking, Enter again stops. Pressing Enter while PATCH is
thinking or speaking interrupts it and starts a new utterance (barge-in).
Type q and Enter to quit.

With --hands-free no key is needed: say "Hey PATCH, ...". After an answer it
keeps listening for a few seconds. "Hey PATCH, just listen" starts a long
story, "that's it" ends it. Hands-free talk is not saved as clips.

Anything else you type is sent as if you had said it, so PATCH can be tried
without a microphone. Commands:

    /memory           what PATCH knows, and what it just looked up
    /remember <text>  pin a fact
    /forget <number>  delete a fact

It speaks exactly the protocol the Pi will (core/protocol.py), so anything
that works here works there, minus the audio hardware.

Every utterance is saved to tools/clips/ as NN.wav plus NN.txt holding what
STT heard. Correct the .txt files where STT got it wrong, and the folder is a
real-voice test set for the speech benchmark (docker/speech/): copy it to
/volume1/docker/patch/speech/clips/. --no-save turns this off.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import threading
import wave
from pathlib import Path

import aiohttp
import numpy as np
import sounddevice as sd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from core.protocol import (CAPTURE_RATE, FRAME_MS, OPEN_MIC, msg,  # noqa: E402
                           pack_audio, unpack_audio)

CLIPS = Path(__file__).resolve().parent / "clips"
FRAME = CAPTURE_RATE * FRAME_MS // 1000


class Player:
    """Plays PCM as it arrives. Audio from any turn but the current one is
    dropped, which is what makes barge-in clean."""

    def __init__(self, device):
        self.device = device
        self.rate = None
        self.stream = None
        self.buf = bytearray()
        self.lock = threading.Lock()
        self.turn = None

    def start(self, turn: int, rate: int) -> None:
        self.turn = turn
        self.clear()
        if rate != self.rate:
            if self.stream:
                self.stream.close()
            self.rate = rate
            self.stream = sd.RawOutputStream(
                samplerate=rate, channels=1, dtype="int16",
                device=self.device, callback=self._callback, blocksize=1024)
            self.stream.start()

    def feed(self, turn: int, pcm: bytes) -> None:
        if turn == self.turn:
            with self.lock:
                self.buf += pcm

    def stop(self) -> None:
        self.turn = None
        self.clear()

    def clear(self) -> None:
        with self.lock:
            self.buf.clear()

    def _callback(self, out, frames, _time, _status) -> None:
        n = frames * 2
        with self.lock:
            chunk = bytes(self.buf[:n])
            del self.buf[:n]
        out[:len(chunk)] = chunk
        out[len(chunk):] = b"\0" * (n - len(chunk))


async def run(args) -> None:
    loop = asyncio.get_running_loop()
    keys: asyncio.Queue[str] = asyncio.Queue()
    out: asyncio.Queue[bytes | str] = asyncio.Queue()
    recording = {"turn": None, "pcm": bytearray()}
    pending_clips: dict[int, bytes] = {}

    def on_mic(indata, _frames, _time, _status):
        turn = recording["turn"]
        if turn is not None:
            data = bytes(indata)
            recording["pcm"] += data
            loop.call_soon_threadsafe(out.put_nowait, pack_audio(turn, data))
        elif args.hands_free:
            loop.call_soon_threadsafe(out.put_nowait,
                                      pack_audio(OPEN_MIC, bytes(indata)))

    def read_keys():
        # readline, not `for line in sys.stdin`, which reads ahead in blocks.
        while line := sys.stdin.readline():
            loop.call_soon_threadsafe(keys.put_nowait, line.strip())
        loop.call_soon_threadsafe(keys.put_nowait, "q")

    player = Player(args.output_device)
    try:
        mic = sd.RawInputStream(
            samplerate=CAPTURE_RATE, channels=1, dtype="int16",
            blocksize=FRAME, device=args.input_device, callback=on_mic)
    except sd.PortAudioError as e:
        print(f"no usable microphone ({e}); typing still works")
        mic = None
    threading.Thread(target=read_keys, daemon=True).start()

    async with aiohttp.ClientSession() as http, \
            http.ws_connect(args.url, heartbeat=5) as ws:
        await ws.send_str(msg("hello", token=args.token, caps={
            "capture_rate": CAPTURE_RATE, "client": "devclient"}))
        welcome = await ws.receive(timeout=5)
        if welcome.type != aiohttp.WSMsgType.TEXT:
            print("server refused the connection (check --token)")
            return
        print("connected. Enter = talk / stop / interrupt, or type a message. "
              "/memory, q = quit.")
        if mic and args.hands_free:
            out.put_nowait(msg("mic", open=True))
            print("The microphone is open. Say: Hey PATCH, how are you?")
        if mic:
            mic.start()
        state = {"turn": 0, "hearing": 0, "server": "idle"}

        async def pump_frames():
            # The only sender, so control messages and audio frames reach
            # the server in exactly the order they were queued.
            while True:
                item = await out.get()
                if isinstance(item, bytes):
                    await ws.send_bytes(item)
                else:
                    await ws.send_str(item)

        async def receive():
            async for m in ws:
                if m.type == aiohttp.WSMsgType.BINARY:
                    turn, pcm = unpack_audio(m.data)
                    player.feed(turn, pcm)
                    continue
                if m.type != aiohttp.WSMsgType.TEXT:
                    continue
                d = json.loads(m.data)
                t = d.get("t")
                if t == "state":
                    state["server"] = d["v"]
                    extra = f"  ({d['msg']})" if d.get("msg") else ""
                    print(f"  [{d['v']}]{extra}")
                elif t == "transcript":
                    print(f"  you: {d['text']!r}")
                    pcm = pending_clips.pop(d["turn"], None)
                    if pcm and d["text"].strip() and not args.no_save:
                        save_clip(pcm, d["text"])
                elif t == "announce":
                    state["hearing"] = d["turn"]
                    if d.get("by") != "voice":
                        print("  (PATCH speaks up)")
                elif t == "speech_start" and d["turn"] == state["hearing"]:
                    player.start(d["turn"], d["rate"])
                elif t == "say":
                    print(f"  PATCH: {d['text']}")
                elif t == "metrics" and d["first_audio_ms"] is not None:
                    print(f"  first audio {d['first_audio_ms']} ms, "
                          f"{d['prompt_n']} new prompt tokens, "
                          f"{d['tok_per_s']} tok/s")
                elif t == "memory":
                    show_memory(d)
            print("disconnected.")

        async def handle_keys():
            while True:
                key = await keys.get()
                if key.lower() == "q":
                    return
                if key.startswith("/"):
                    command, _, rest = key[1:].partition(" ")
                    if command == "forget" and rest.strip().isdigit():
                        out.put_nowait(msg("forget", id=int(rest)))
                    elif command == "remember" and rest.strip():
                        out.put_nowait(msg("remember", text=rest))
                    else:
                        out.put_nowait(msg("memory"))
                    continue
                if recording["turn"] is not None:
                    turn = recording["turn"]
                    recording["turn"] = None
                    pending_clips[turn] = bytes(recording["pcm"])
                    out.put_nowait(msg("utterance_end", turn=turn))
                    continue
                if state["server"] in ("thinking", "speaking"):
                    out.put_nowait(msg("cancel", turn=state["hearing"]))
                    print("  (interrupted)")
                # Also cuts audio still buffered after the server finished.
                player.stop()
                state["turn"] += 1
                state["hearing"] = state["turn"]
                if key:
                    out.put_nowait(msg("text", turn=state["turn"], text=key))
                    continue
                if not mic:
                    print("  no microphone; type a message instead")
                    continue
                recording["pcm"] = bytearray()
                out.put_nowait(msg("utterance_start", turn=state["turn"]))
                recording["turn"] = state["turn"]
                print("  talking... Enter to stop")

        tasks = [asyncio.create_task(c) for c in
                 (pump_frames(), receive(), handle_keys())]
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in tasks:
            task.cancel()
    if mic:
        mic.close()
    if player.stream:
        player.stream.close()


def show_memory(d: dict) -> None:
    print(f"  summary: {d['summary'] or '(none yet)'}")
    for f in d["facts"]:
        print(f"  {f['id']:>4}. {f['text']}{'  (pinned)' if f['pinned'] else ''}")
    print(f"  in the prompt: {d['history']} exchanges, ~{d['tokens']} tokens; "
          f"background: {d['background']}")
    for note in d["last_notes"]:
        print(f"  looked up last turn: {note}")


def save_clip(pcm: bytes, text: str) -> None:
    CLIPS.mkdir(exist_ok=True)
    taken = [int(p.stem) for p in CLIPS.glob("*.wav") if p.stem.isdigit()]
    n = max(taken, default=0) + 1
    with wave.open(str(CLIPS / f"{n:02d}.wav"), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(CAPTURE_RATE)
        w.writeframes(pcm)
    (CLIPS / f"{n:02d}.txt").write_text(text.strip() + "\n", encoding="utf-8")
    peak = int(np.abs(np.frombuffer(pcm, np.int16)).max(initial=0))
    if peak < 2000:
        print(f"  (clip {n:02d} is very quiet, peak {peak}; check the mic)")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--url", default="ws://localhost:8765/ws")
    p.add_argument("--token", default="")
    p.add_argument("--input-device", default=None,
                   help="sounddevice input name or index; see --list-devices")
    p.add_argument("--output-device", default=None)
    p.add_argument("--list-devices", action="store_true")
    p.add_argument("--hands-free", action="store_true",
                   help="keep the microphone open and react to 'Hey PATCH'")
    p.add_argument("--no-save", action="store_true",
                   help="do not save utterances to tools/clips/")
    args = p.parse_args()
    for name in ("input_device", "output_device"):
        v = getattr(args, name)
        if v is not None and v.isdigit():
            setattr(args, name, int(v))
    if args.list_devices:
        print(sd.query_devices())
        return
    try:
        asyncio.run(run(args))
    except KeyboardInterrupt:
        pass
    except aiohttp.ClientError as e:
        print(f"could not connect to {args.url}: {e}")


if __name__ == "__main__":
    main()
