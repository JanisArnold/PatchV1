# Architecture

## Topology

```
┌─────────────────────────────┐         ┌──────────────────────────────────────┐
│  Raspberry Pi 4  — "body"   │         │  DXP2800 (N100) — "brain"            │
│                             │         │  Docker Compose stack                │
│  ┌───────────┐              │         │                                      │
│  │ USB mic   │─┐            │         │   ┌────────────────────────────────┐ │
│  └───────────┘ │  PCM 16k   │         │   │ patch-core                     │ │
│                ├────────────┼────ws───┼──▶│  WebSocket server              │ │
│  ┌───────────┐ │  binary    │         │   │  turn lifecycle + state machine│ │
│  │ button    │─┘            │         │   │  prompt building + retrieval   │ │
│  └───────────┘              │         │   │  sentence assembler            │ │
│                             │         │   │  SQLite memory (bind mount)    │ │
│  ┌───────────┐   PCM out    │         │   └───┬────────┬─────────┬─────────┘ │
│  │ speaker   │◀─────────────┼────ws───┼───────┤        │         │           │
│  └───────────┘   binary     │         │       ▼        ▼         ▼           │
│                             │         │   ┌──────┐ ┌───────┐ ┌───────┐       │
│  ┌───────────┐   state      │         │   │ stt  │ │ llama │ │ tts   │       │
│  │ 2.1" face │◀─────────────┼────ws───┼───│      │ │       │ │       │       │
│  └───────────┘   JSON       │         │   └──────┘ └───────┘ └───────┘       │
└─────────────────────────────┘         └──────────────────────────────────────┘
        thin client                              everything else
     ~300 lines, few deps                   models on NVMe, DB on NVMe
```

One WebSocket carries all three streams — audio up, audio down, state events —
multiplexed by frame type. One connection means no per-turn handshake cost and
one obvious thing to monitor.

## Why a WebSocket and not HTTP

Three requirements rule out request/response: audio must flow up *while* it is
being spoken, audio must flow down *while* it is being generated, and the
display must react to state changes that are not tied to any request. A single
persistent bidirectional socket handles all three and costs nothing to keep open
on a LAN.

## Protocol sketch

Binary frames are raw audio. Text frames are JSON control and state messages.

**Pi → NAS**

| Message | Type | Meaning |
|---|---|---|
| audio chunk | binary | 16 kHz mono s16le, 20 ms frames, sent while the button is held / VAD is open |
| `{"t":"utterance_start"}` | json | user began speaking |
| `{"t":"utterance_end"}` | json | user stopped; transcribe and reply |
| `{"t":"cancel"}` | json | barge-in — stop generating and stop speaking |
| `{"t":"hello","client":"pi","caps":{...}}` | json | sent on connect; declares sample rates and display size |

**NAS → Pi**

| Message | Type | Meaning |
|---|---|---|
| audio chunk | binary | 22.05 kHz mono s16le TTS output, streamed per sentence |
| `{"t":"state","v":"listening\|thinking\|speaking\|idle\|error"}` | json | drives the face |
| `{"t":"transcript","text":...,"final":bool}` | json | optional, for debugging and for showing on the display |
| `{"t":"speech_end"}` | json | all audio for this turn has been sent |

Barge-in matters more than it sounds. If PATCH is three sentences into a reply
and you start talking, the Pi sends `cancel`, the NAS aborts the generation, and
the queued audio is dropped. Without it, talking over PATCH feels broken.

## Containers

| Service | Image / base | Job | Notes |
|---|---|---|---|
| `llama` | `ghcr.io/ggml-org/llama.cpp:server` | OpenAI-compatible completion endpoint | plain CPU build, pinned to a build tag; one model, always warm, `--parallel 1`, threads below core count |
| `stt` | faster-whisper (CTranslate2) | audio → text | int8 `base.en`, upgrade to `small.en` if accuracy demands; CTranslate2 beats whisper.cpp on x86 |
| `tts` | Piper | text → audio, one sentence at a time | `en_US-lessac-medium`; ~20× real time on N100 |
| `patch-core` | Python 3.12 slim | the conversation itself | the only service that holds state |

Separate containers rather than one, because each has a different runtime and
you will want to swap the model, the voice, or the recogniser independently.
Traffic between them stays on the Docker bridge, so the extra hop is free.

One caveat to settle in Phase 1: the widely-used Piper containers speak the
Wyoming protocol rather than plain HTTP, so `tts` either means teaching
`patch-core` a second protocol or wrapping Piper ourselves. Since Piper is a
small binary plus a voice file, the third option is probably best — build it into
the `patch-core` image and call it in-process. That removes a service, a
protocol, and a network hop from the most latency-sensitive step in the turn.
The heavier faster-whisper stack stays its own container regardless.

Bind-mount two host directories from NVMe: `/models` (read-only) and `/data`
(the SQLite database and logs). Both then survive container rebuilds and get
picked up by the NAS's own backup and snapshot tooling.

## Anatomy of a turn

The numbers are targets to measure against, not promises.

```
  t=0.0   button pressed          Pi: state → listening, start streaming audio
  0.0–2.5 user speaks             NAS: whisper transcribes incrementally
  2.5     button released         Pi sends utterance_end
  2.6     transcript final        ~100 ms tail, most of it already done
  2.6     retrieval               SQLite FTS5: facts + top-3 episodes, ~5 ms
  2.7     prompt eval             ~600 tokens at ~80 tok/s ≈ 750 ms
  3.5     first token             NAS: state → speaking
  3.5–4.0 first sentence forms    ~15 tokens at ~9 tok/s
  4.0     Piper synthesises       ~60 ms for a short sentence
  4.1     FIRST AUDIO OUT OF SPEAKER
  4.1+    rest streams behind it, sentence by sentence
```

**Time to first audio ≈ 1.5 s after the user stops talking.** On the Pi that
same turn was 20–40 s. This is the whole point of the rebuild, and it is the
number every phase gets judged against.

## Failure behaviour

| Failure | Behaviour |
|---|---|
| NAS off, container down, LAN drop | Pi shows a distinct "disconnected" face, retries with backoff, never blocks |
| Model still loading after NAS boot | `patch-core` reports `error` state until `llama` health check passes |
| STT returns empty | PATCH says nothing and returns to idle; no invented input |
| Generation exceeds a time cap | truncate at a sentence boundary, speak what exists |
| Pi loses power | stateless client, comes back and reconnects; no data lives on the Pi |

The database lives only on the NAS. The Pi holds nothing worth backing up,
which means reflashing it is a non-event.

## Repository layout to build toward

```
docker/
  compose.yml               the four services
  patch-core/Dockerfile
  models/README.md          which GGUF/whisper/piper files to fetch, and how
core/                       the NAS application (Python)
  server.py                 websocket server, connection lifecycle
  session.py                one connected client, its state machine
  turn.py                   the turn: retrieve → prompt → stream → speak
  streaming.py              token → sentence assembler
  memory/                   SQLite store, FTS5 retrieval, distillation
  services/                 thin clients for llama / stt / tts
  config.py
pi/                         the thin client (Python)
  client.py                 websocket, audio in, audio out
  display.py                the face
  install.sh                everything a fresh Pi OS Lite image needs
docs/
tests/
```

## Deliberately deferred

- **Camera.** The N100 can run a multimodal model, but vision belongs after the
  voice loop is solid.
- **Wake word.** Push-to-talk first. Wake-word detection eventually runs on the
  NAS with the Pi as an always-open microphone — the Pi should not be doing that
  work either.
- **Multiple clients.** The protocol assumes one Pi. Nothing in it prevents a
  second, but no effort goes into that until one works.
- **Cloud escalation.** Designed around, never depended on.
