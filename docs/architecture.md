# Architecture

## Topology

```
┌─────────────────────────────┐         ┌──────────────────────────────────────┐
│  Raspberry Pi 4  — "body"   │         │  DXP2800 (N100) — "brain"            │
│                             │         │  Docker Compose stack                │
│  ┌───────────┐              │         │                                      │
│  │ USB mic   │─┐            │         │   ┌────────────────────────────────┐ │
│  └───────────┘ │  PCM 16k   │         │   │ patch-core        (port 8765)  │ │
│                ├────────────┼────ws───┼──▶│  WebSocket server              │ │
│  ┌───────────┐ │  binary    │         │   │  turn lifecycle + state machine│ │
│  │ button    │─┘            │         │   │  prompt building + retrieval   │ │
│  └───────────┘              │         │   │  sentence assembler            │ │
│                             │         │   │  STT and TTS                   │ │
│  ┌───────────┐   PCM out    │         │   │  SQLite memory                 │ │
│  │ speaker   │◀─────────────┼────ws───┼───│  background jobs + cache warm  │ │
│  └───────────┘   binary     │         │   └───────────────────────┬────────┘ │
│                             │         │                           ▼          │
│  ┌───────────┐   state      │         │                     ┌──────────┐     │
│  │ 2.1" face │◀─────────────┼────ws───┼──                   │  llama   │     │
│  └───────────┘   JSON       │         │                     │ (inner)  │     │
└─────────────────────────────┘         │                     └──────────┘     │
        thin client                     └──────────────────────────────────────┘
     few dependencies                      only patch-core is reachable from the LAN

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

Binary frames are audio. Text frames are JSON control and state messages.

Every turn has an integer id, assigned by the Pi at `utterance_start` and echoed
on everything the NAS sends for that turn. Binary frames carry it in a small
header. Without it, audio from a cancelled turn that is already in flight arrives
after the `cancel` and gets played — the Pi must be able to drop stale frames.

**Pi → NAS**

| Message | Type | Meaning |
|---|---|---|
| `{"t":"hello","token":...,"caps":{...}}` | json | on connect: shared secret, capture rate, display size |
| `{"t":"mic","open":true}` | json | hands-free: audio with turn id 0 follows all the time |
| `{"t":"utterance_start","turn":n}` | json | user began speaking (button) |
| audio chunk | binary | turn id + 16 kHz mono s16le, 20 ms frames |
| `{"t":"utterance_end","turn":n}` | json | user stopped; transcribe and reply |
| `{"t":"cancel","turn":n}` | json | barge-in — stop generating, drop queued audio |
| `{"t":"text","turn":n,"text":...}` | json | a typed turn, from the dev client |
| `{"t":"memory"}`, `remember`, `forget` | json | read or correct the memory; the answer is a `memory` message |

**NAS → Pi**

| Message | Type | Meaning |
|---|---|---|
| `{"t":"state","v":...}` | json | `idle`, `listening`, `thinking`, `speaking`, `error` — drives the face |
| `{"t":"speech_start","turn":n,"rate":24000}` | json | audio for this turn follows, at this sample rate |
| audio chunk | binary | turn id + mono s16le TTS output, streamed per sentence |
| `{"t":"speech_end","turn":n}` | json | all audio for this turn has been sent |
| `{"t":"transcript","turn":n,"text":...}` | json | optional, for debugging and for the display |
| `{"t":"announce","turn":n}` | json | PATCH speaks unasked; audio for this turn follows |
| `{"t":"say","turn":n,"text":...}` | json | the sentence whose audio follows |
| `{"t":"metrics","turn":n,...}` | json | timings and token counts of the finished turn |
| `{"t":"power","v":"off"}` | json | or `restart`: switch the device, once it has finished speaking. Only sent to a client with `"power":true` in its `caps` |

Turns the server starts itself, such as a due reminder, are numbered from 2³¹,
so they cannot collide with the client's own count. The client plays audio of
exactly one turn: the last one it started, or the last one announced.

The sample rate travels in `speech_start` rather than being fixed, because it
depends on the TTS engine — Piper voices are 22.05 kHz, Kokoro is 24 kHz — and
that choice is still open.

`disconnected` is not a protocol state. The Pi infers it from a dead socket,
using WebSocket ping/pong so a silently vanished NAS is noticed in seconds,
not at the next TCP timeout.

The face shows `thinking` until the first audio frame arrives, not until the
first token is generated. A face that says "speaking" for a second and a half
of silence looks broken.

Barge-in matters more than it sounds. If PATCH is three sentences into a reply
and you start talking, the Pi sends `cancel`, the NAS aborts the generation, and
the queued audio is dropped. Without it, talking over PATCH feels broken.

## Containers

| Service | Image / base | Job | Exposed |
|---|---|---|---|
| `patch-core` | Python 3.12 slim | the conversation, memory, TTS (probably), background jobs | **yes** — the one LAN port |
| `llama` | `ghcr.io/ggml-org/llama.cpp:server`, pinned build tag | completions | no — internal network only |

**Only `patch-core` publishes a port.** The Phase 0 compose file exposes 8080
because it is a benchmark and there is no `patch-core` yet. In the real stack,
`llama` lives on the Compose network and nothing else on the LAN can
reach them. This also takes care of llama-server's warning about open CORS and
no API key.

**TTS and STT live inside `patch-core`.** The widely-used Piper containers
speak the Wyoming protocol rather than plain HTTP, and Piper is a small binary
plus a voice file anyway. Calling it in-process removes a service, a protocol,
and a network hop from the most latency-sensitive step in the turn. Kokoro is a
heavier Python dependency but the same argument holds. STT was planned as a
container of its own. As built, it is one more in-process engine chosen by
`PATCH_STT`; `http:` still allows a separate service if its runtime turns out
to be too heavy.

## Where the time goes

Measured on the DXP2800 on 2026-09-23 with Gemma 4 E2B Q4_0, `--threads 3`,
`--threads-batch 4`. These are sustained numbers: medians of 5 runs, after the
N100's short boost has worn off. Method and raw data are in
[model-candidates.md](model-candidates.md#tuning-once-a-model-is-chosen).

| | measured |
|---|---|
| Prompt evaluation, 60–550 tokens | **27–32 tok/s** (~37 ms per token) |
| Prompt evaluation, ~1300 tokens | 25.5 tok/s |
| Generation, short context | 9.4 tok/s (11–12.5 for the first run or two, while boosting) |
| Generation, ~550 tokens of context | 8.4 tok/s |
| Generation, ~1300 tokens of context | 7.9 tok/s |
| Model load, cold | ~28 s |

The generation number is fine. **The prompt-eval number is the problem**, and
it dictates the design of everything that touches the prompt.

At ~27 tok/s, every 100 tokens of *uncached* prompt costs nearly 4 seconds. A
546-token prompt evaluated from scratch took 20 seconds before the first token,
and a 1300-token one took 50. That is Pi-grade latency, on a machine that
generates four times faster.

Both hopes for a better rate have now been tested. Larger prompts do not run
faster per token; they run slightly slower. `--threads-batch 4` gave +17%, not
the +33% perfect scaling would. The design has to work at ~27 tok/s.

### Anatomy of a turn

```
  t=0.0   button pressed          Pi: state → listening, audio starts streaming
  0.0–2.5 user speaks             NAS buffers audio (or transcribes as it arrives,
                                  if the chosen STT model supports streaming)
  2.5     button released         Pi sends utterance_end; state → thinking
  2.5–2.8 STT finishes            ~0.3 s for a short clip — unmeasured, Phase 1
  2.8     retrieval               SQLite FTS5, a few ms — usually skipped entirely
  2.8–3.7 prompt eval             ONLY the uncached tail: the new user message and
                                  its chat-template wrapping, ~25 tokens ≈ 0.9 s
  3.7–5.3 first sentence          ~15 tokens at ~9.5 tok/s ≈ 1.6 s
  5.3     TTS, first chunk        Piper ~40 ms; Kokoro to be measured
  5.4     FIRST AUDIO             state → speaking
```

**Time to first audio ≈ 2.9 s after the user stops talking.** That's still a
different world from the Pi's 20–40 s. But the margin is thin, and it's spent
almost entirely on prompt tokens. Each extra 25 uncached tokens adds a second.

## Designing for the prompt cache

`llama-server` reuses the longest common prefix between a new prompt and what
the slot already has in its KV cache — visible in the logs as `selected slot by
LCP similarity`. Tokens in that prefix cost nothing. Everything after the first
changed token is re-evaluated at ~37 ms each. Every rule below follows from that.

### 1. Order the prompt by volatility

```
  system prompt + persona      never changes
  core facts about the user    changes only at compaction (below)
  conversation summary         changes only at compaction
  recent turns                 append-only — cache-friendly by nature
  [retrieved episodes]         only on turns that need them, tiny budget
  new user message             always new, always paid for
```

**Core facts are included wholesale, not retrieved per turn.** Per-turn
relevance ranking returns a different set of facts for each message. That
changes tokens near the top of the prompt and throws away the cache for
everything below them. A capped set of the most important facts (a dozen or so
short lines) belongs in the stable block. They get rewritten only when facts
change, and then only during idle time (see rule 4).

**Episodes are retrieved only when the turn asks for them.** V0 already
classified turns by memory cues ("remember", "what did I say", "last time")
before retrieving anything. Keep that. Most turns then add zero volatile tokens,
and the ones that do pay for a tight block — a few dozen tokens, not a few
hundred. It sits at the tail, so it never invalidates the history above it,
and it stays there: removing it later would change text already in the cache.

**Rewinding needs `--swa-full`.** Gemma uses sliding-window attention, and by
default the server keeps only a window's worth of those layers' cache. The
Phase 0 rewind test (2026-10-26) showed what that means. A prompt that changed
within ~260 tokens of the cached end reused everything before the change. A
change at the midpoint re-evaluated the *whole* prompt, 657 tokens in 23.6 s.
With `--swa-full`, every rewind, down to token 300, cost only the new tokens.
So the server runs with `--swa-full`. The prompt layout above, including an
episode block that is present on one turn and gone on the next, is then safe.
Any other model must pass the same test (`bench.py --rewind`) before it
replaces Gemma. Qwen3.5 in particular is a hybrid whose linear-attention
layers keep a running state that cannot be rolled back.

### 2. Compact history in large steps, never one turn at a time

The context window is finite, so old turns must eventually leave the prompt. The
naive way drops the oldest turn every time a new one is added. That's the worst
possible pattern for the cache, because it changes the prompt right after the
stable block on every single turn. The entire history is then re-evaluated every
turn.

Instead, let history grow to a threshold, then compact once. Summarise the older
half into the summary block, drop those turns, and keep the recent ones. That
invalidates the cache once per compaction, not once per turn. The threshold also
bounds the context, and that matters for more than prompt eval: generation fell
from 9.4 to 7.9 tok/s by ~1,300 tokens of context. Aim to keep the working prompt
within roughly 1,500 tokens.

### 3. Background work must not evict the conversation

With `--parallel 1` there is one slot and one KV cache. The background
distillation call — summary plus fact extraction, several hundred tokens —
overwrites it. The next user turn then re-evaluates the entire conversation
prompt from scratch: 20+ seconds, right when someone is waiting.

The first design was **two slots**, one of them for background jobs. On the
first day on the NAS that turned out to be a bad trade: with `--parallel 2`,
prompts evaluate about three times slower (measured on the PC, ~70 against
~200 tok/s), and every turn pays for that.

So there is **one slot**, and llama-server's host-RAM prompt cache
(`--cache-ram`) brings the conversation back after a background job displaced
it. After a job, `patch-core` also warms the slot again. The RAM cache needs an
explicit cap below the container's memory limit, because its default is larger
than the whole box can spare.

Background jobs must also be **preemptible**. The idle gate stops a job from
*starting* while a turn is active. But a distillation that starts during a pause
takes 20–30 seconds at these speeds, and the user will often speak before it
finishes. On `utterance_start`, `patch-core` aborts any running background
request (closing the streaming connection stops it server-side) and retries it
at the next idle.

An abort is only noticed between two batches of prompt evaluation, so the
server runs with `--batch-size 128`. With the default of 2048, a job of 1,000
tokens could block the user's turn for its full evaluation time.

`patch-core` asks the server for its number of slots. If there is a second one,
background jobs use it.

### Long utterances

Someone may talk for up to ten minutes (`core/listen.py`). The recording is cut
at pauses into pieces of 12 to 25 seconds, and each is transcribed while the
person is still talking. After each piece the model also reads what was said so
far (`Session._read_ahead`). So at the end only the last piece is left to do.
Tested on four cores of the PC with 5:09 minutes of speech and the real model:
892 words arrived, 94 tokens were still new, first audio came after 1.7 s.

Notes then go after the message instead of before it, because its beginning is
already in the cache. If a long message does not fit into the context, older
history leaves the prompt first; it is still summarised later.

### Hands-free

With an open microphone the client streams everything to `patch-core`, and
`core/handsfree.py` decides there what is meant for PATCH. Silero's detector
finds speech (0.2 ms per 32 ms of sound). While somebody speaks, Parakeet
transcribes the last few seconds at every pause, after 1.8 seconds and then
every 2.5, and unless PATCH's name was called the recording is dropped: not
stored, not logged, not shown to the model. No wake word had to be trained. The
price is that a television keeps the NAS lightly busy.

A pause of 1.0 s ends a question, 1.6 s a longer story. That pause is used:
after 0.35 s of silence PATCH supposes that was all, transcribes it and lets the
model read it (`Listener.guess`, `Session.read_whole`). If the person goes on
talking, the guess is thrown away. If the name was found at a pause, that
transcript already is the guess. `turns.jsonl` logs the silence as `pause_ms`;
`first_audio_ms` starts after it, so what a person waits is the sum of the two. After PATCH has spoken,
an answer needs no name for 8 seconds. "Just listen" switches pauses off until
"that's it", or 30 seconds of silence. While PATCH thinks or speaks the
microphone is ignored, because it would hear itself; so interrupting by voice
needs a microphone with echo cancellation, and is not built yet.

Turns that begin this way are numbered by the server and announced with
`{"t":"announce","turn":n,"by":"voice"}`.

### Sharing four cores

llama-server's threads wait for each other at every step of the calculation.
One busy neighbour on one of their cores therefore stalls all of them.
onnxruntime, which runs both Parakeet and Piper, keeps its threads spinning
while they wait for work, and by default takes every core. Measured on four
cores of the PC while Piper speaks without a pause:

| Piper | Sentence, alone | Model meanwhile |
|---|---|---|
| default: 4 threads, spinning | 112 ms | **0.1 tok/s** |
| 4 threads, no spinning | 140 ms | 6.9 tok/s |
| 2 threads, no spinning | 142 ms | 5.4 tok/s |
| **1 thread, no spinning** | 233 ms | **14.1 tok/s** |

So Piper gets one core, the model writes with three (`--threads 3`), and
neither spins. Parakeet uses four, because the model has nothing to do until it
is done. `core/services/onnx.py` holds these settings. Any other onnxruntime
engine added later must use them too.

### 4. Idle time is for warming the cache

Compaction, fact updates, and the first turn after a restart all change the
stable part of the prompt. So none of them may be paid for on a user's turn.
After any such change, and after every turn, `patch-core` sends the new prompt prefix to
slot 0 with no generation (`n_predict: 0`). Slot 0 then already holds it when the
user next speaks. After a NAS reboot, the same warm-up runs as soon as `llama`
passes its health check.

The goal is that **a user turn only ever pays for the user's own message.**

Two details matter. The text to warm is made by rendering the *next* turn with
a placeholder message and cutting there, because templates format a trailing
reply differently from one in the middle. And turns and warm-ups take turns
through a lock: a warm-up that ran late, with the prompt from before a turn,
would roll the cache back.

### 5. Measure it on every turn

The streaming response's `timings` object reports how many prompt tokens were
actually evaluated (`prompt_n`) as opposed to served from the cache. Log it on
every turn next to `first_audio_ms`. If `prompt_n` creeps above ~50 on ordinary
turns, something is breaking the prefix, and it shows up there before anyone
feels it.

One known way to break the prefix silently is the chat template. Some templates
rewrite earlier turns when rendering. Qwen's, for example, strips reasoning
blocks from past assistant messages. That changes tokens the cache already
holds. If `prompt_n` stays high for no visible reason, `patch-core` renders the
prompt itself and calls the raw `/completion` endpoint instead. That gives
byte-exact control of the prefix.

## CPU and memory

**Four cores, shared by everything.** The pipeline is mostly sequential: STT
while the user speaks, prompt eval after, then generation. The exception is the
part that makes PATCH feel alive: TTS synthesises sentence one while the model is
still generating sentence two. So TTS and generation compete for the same cores
and the same memory bandwidth. The split that fits:

- `llama`: `--threads-batch 4` for prompt eval, because nothing else runs then
  and it is compute-bound. `--threads 3` for generation, which leaves a core for
  TTS and gives up little, since generation is bandwidth-bound anyway. The
  container may use all four cores (`cpuset: "0-3"`).
- TTS inside `patch-core` effectively gets the fourth core during generation.
  The TTS comparison has to be measured *while the LLM is generating*. Kokoro's
  own latency is only half its cost; the other half is how much it slows
  generation.

**Memory is unmeasured.** 8 GB total, UGOS takes 2–3 GB, and there is one
SODIMM slot — single-channel always, so a bigger stick adds capacity but never
speed. Record `docker stats` for the whole stack once it exists. The two-slot KV
cache, STT model, TTS voice, and Python processes all add up, and the 6 GB
`mem_limit` on `llama` is a ceiling, not a reservation.

## Storage

The 28-second cold load of a ~3 GB model is slow enough to check where
`/volume1` physically lives. It is consistent with spinning disks, or with
llama.cpp repacking weights at load time — find out which. It matters because:

- If the model's pages are ever evicted and have to come back from a disk that
  has spun down, a user turn waits for the disk to spin up. `--mlock` keeps the
  weights resident and prevents that.
- The SQLite database does small synchronous writes on every turn. On an NVMe
  pool that is invisible. On sleeping HDDs it can add a spin-up to a turn.

If the NVMe slots are configured as a cache rather than a storage pool, consider
giving PATCH a small NVMe volume of its own for models and the database.

## Timers, reminders, and the web page

Every transcript goes to `reminders.handle` before the language model sees it.
If it is a command, code does the work and phrases the answer, and the model
is not asked. The alternative, letting the model call a tool, would cost prompt
tokens on every turn, and a 2B model gets times wrong. Tested against the real
model, it also promised reminders it had no way of setting, even when the
persona forbade it.

Reminders live in the database and survive restarts. One is spoken only when
a client is connected and nobody is talking. The server knows how much audio it
has sent, so it also waits until the last reply has been heard to its end.

The web page is served by `patch-core` on the same port, and its API needs the
same token. It loads nothing from elsewhere. There is no TLS: like the
WebSocket, it is meant for the home network and must not be forwarded to the
internet.

## Failure behaviour

| Failure | Behaviour |
|---|---|
| NAS off, container down, LAN drop | ping/pong notices within seconds; Pi shows the disconnected face and reconnects with backoff, never blocks |
| Model still loading after NAS boot | `patch-core` reports `error` until `llama` is healthy, then warms slot 0 before accepting turns |
| Audio arrives for a cancelled turn | dropped on the Pi by turn id |
| STT returns empty | PATCH says nothing and returns to idle; no invented input |
| Background job running when the user speaks | aborted, retried at the next idle |
| Generation exceeds a time cap | truncate at a sentence boundary, speak what exists |
| Pi loses power | stateless client, comes back and reconnects; no data lives on the Pi |

The database lives only on the NAS. The Pi holds nothing worth backing up,
which means reflashing it is a non-event.

## Repository layout

```
docker/
  compose.yml               the real stack: patch-core and llama
  compose.phase0.yml        benchmark: llama alone, port exposed
  patch-core/Dockerfile
  bench/, speech/           the Phase 0 and Phase 1 benchmarks
  models/README.md          which model files to fetch, and how
core/                       the NAS application
  server.py                 websocket server, auth, cache warming
  session.py                one connected client, its state machine
  turn.py                   the turn: transcribe → prompt → stream → speak
  prompt.py                 volatility-ordered prompt, compaction
  reminders.py, when.py     timers and reminders; spoken times
  web/                      the page on the same port
  background.py             idle gate, interruptible jobs, daily backup
  streaming.py              token → sentence assembler
  protocol.py               the wire format; the only file the Pi shares
  memory/                   SQLite store, recall, distillation
  services/                 llama client, STT and TTS engines
  persona.md, config.py
pi/                         the thin client
  client.py                 connection and push-to-talk
  audio.py, face.py         arecord/aplay, the display
  install.sh                everything a fresh Pi OS Lite needs
tools/                      dev client, acceptance run, deploy, report
tests/
```

## Deliberately deferred

- **Camera.** The N100 can run a multimodal model, but an image costs hundreds
  of prompt tokens, which is ten or more seconds at the measured prompt-eval
  rate. Vision comes after the voice loop is solid, and only as an explicit,
  slow action.
- **Hands-free listening.** Push-to-talk first. Open-mic listening has a problem
  push-to-talk hides: the mic hears PATCH's own voice from the speaker, so
  barge-in would trigger on PATCH talking over itself. A USB mic plus a separate
  speaker has no hardware echo cancellation. Phase 6 has to solve that first.
- **Multiple clients.** The protocol assumes one Pi. Nothing in it prevents a
  second, but no effort goes into that until one works.
- **Cloud escalation.** Designed around, never depended on.
