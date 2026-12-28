"""The wire format shared by patch-core, the Pi client and the dev client.

Text frames are JSON control messages with a "t" field. Binary frames are
audio: a 4-byte little-endian turn id, then mono s16le PCM. Client to server
is always 16 kHz; server to client uses the rate announced in speech_start.

The turn id lets the client drop audio from a cancelled turn that was
already in flight when the cancel went out. See docs/architecture.md.

This module has no dependencies, so the Pi client can copy it as is.
"""
from __future__ import annotations

import json
import struct

CAPTURE_RATE = 16000
FRAME_MS = 20
_HEADER = struct.Struct("<I")

# States the server reports; they drive the face.
IDLE, LISTENING, THINKING, SPEAKING, ERROR = (
    "idle", "listening", "thinking", "speaking", "error")


# Turns PATCH starts itself, such as a due reminder, are numbered from here, so
# they can never be mistaken for one the client counted.
SERVER_TURNS = 1 << 31
# Microphone frames with this id belong to no turn: the microphone is open, and
# patch-core decides what is meant for it.
OPEN_MIC = 0


def pack_audio(turn: int, pcm: bytes) -> bytes:
    return _HEADER.pack(turn) + pcm


def unpack_audio(frame: bytes) -> tuple[int, bytes]:
    if len(frame) < _HEADER.size:
        raise ValueError("audio frame shorter than its header")
    (turn,) = _HEADER.unpack_from(frame)
    return turn, frame[_HEADER.size:]


def msg(t: str, **fields) -> str:
    return json.dumps({"t": t, **fields}, separators=(",", ":"))
