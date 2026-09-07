# PATCH — Remote Brain Architecture

PATCH is a voice-first AI companion: a small physical device you talk to, that
remembers you, and that runs entirely on hardware you own. No cloud, no
accounts, no telemetry leaving the house.

**This branch is a restart.** The previous version ran the language model on the
Raspberry Pi itself. It worked, but a Pi 4 generates roughly 2.3 tokens per
second and evaluates prompts at 5.7 — a short reply took 30+ seconds to begin.
That is not a companion, it is a waiting room.

The fix is to split the device in two:

- **The Pi is the body.** Microphone, speaker, round display, buttons. It
  captures audio, plays audio, and shows what PATCH is doing. Nothing else.
- **The NAS is the brain.** A UGREEN NASync DXP2800 already running in the house
  hosts a Docker stack: speech recognition, the language model, speech
  synthesis, memory, and the conversation loop.

They talk over one WebSocket on the LAN. Latency across the wire is under a
millisecond; the model runs 4–15× faster than it did on the Pi. Same hardware in
your hands, a very different experience.

## Documents

- [The idea](docs/concept.md) — what PATCH is meant to be, and the rules it must obey
- [Architecture](docs/architecture.md) — the two boxes, the protocol, the containers
- [Build plan](docs/plan.md) — phased plan with acceptance criteria, starting from zero

## Status

Planning. No code on this branch yet. The previous implementation lives in full
on `main` (commit `4ae3818`) and is worth reading for the memory design and the
sentence-streaming trick, both of which carry over.
