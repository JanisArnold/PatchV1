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
millisecond. On the NAS, measured with the same model, generation is ~4× faster
and prompt evaluation ~5× faster than on the Pi. That is enough for a
conversation, but only if the software is built around the model's prompt cache.
That constraint shapes most of the design.

## Documents

- **[Guide](docs/guide.md) — start here:** what happens inside, where it stands, what to decide, what else is possible
- [The idea](docs/concept.md) — what PATCH is meant to be, and the rules it must obey
- [Architecture](docs/architecture.md) — the two boxes, the protocol, the containers, the prompt cache
- [Build plan](docs/plan.md) — phased plan with acceptance criteria, starting from zero
- [Model candidates](docs/model-candidates.md) — LLM, STT, and TTS options to benchmark, and tuning notes

## Status

- **Phase 0, done:** the NAS can do it. Gemma 4 E2B runs on the NAS from
  [docker/compose.phase0.yml](docker/compose.phase0.yml); a follow-up turn
  costs ~1 s of prompt eval thanks to the prompt cache.
- **Phase 1, engines chosen:** on the NAS, Parakeet recognises speech in
  ~0.8 s and Piper starts speaking in ~0.2 s. The real stack is in
  [docker/compose.yml](docker/compose.yml), not yet built.
- **Phases 2 and 3, passing with the NAS as brain:** conversation and memory
  ([core/](core/)) pass [tools/acceptance.py](tools/acceptance.py), with a
  median of 1.5 s to first audio. Speech recognition is not measured there yet.
- **Timers, reminders, and a web page** (`http://<NAS-IP>:8765`) for looking
  into PATCH's memory.
- **Phases 4 and 5, written:** the Pi client and the face ([pi/](pi/)). Neither
  has run on a Pi yet.

The previous implementation lives in full on `main` (commit `4ae3818`) and is
worth reading for the memory design, which Phase 3 rebuilds.
