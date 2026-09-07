# The Idea

## What PATCH is

A small desk companion with a face, a voice, and a memory. You talk to it, it
answers out loud, and it knows who you are because it remembers previous
conversations. It is a companion first and an assistant second — it does not
open every reply by asking how it can help.

## What has not changed from V0

These were right the first time and carry forward unchanged.

**Local only.** Everything runs on hardware in the house. No API keys, no cloud
inference, no conversation data leaving the LAN. A cloud escape hatch for heavy
one-off tasks may be added later, but nothing may ever *depend* on it.

**Perceived speed beats raw speed.** The model is ~95% of the wait. The trick
that makes it feel alive is that PATCH starts speaking the first sentence while
the rest is still generating. Tokens stream into a sentence assembler, each
completed sentence is synthesised and played immediately. This single mechanism
matters more than any model choice.

**Memory lives on disk, not in the prompt.** Three tiers: the rolling recent
turns, retrievable past exchanges, and durable facts about the user. Only the
relevant slice enters each prompt — top facts, top few episodes, recent turns.
The conversation history grows forever; the prompt does not.

**Memory work happens when nobody is waiting.** Summarising a conversation and
extracting facts is a second model call. It runs on idle, never while a reply is
being generated.

**Short replies.** One to three sentences unless asked for more. Spoken text has
no scrollback — a paragraph is punishing to listen to.

## What changed, and why

**V0 assumption:** the Pi runs everything, so every design decision is a
concession to a 2.3 tok/s CPU. Thinking tokens were unaffordable. Context was
capped at 2048. Telemetry had to be cheaper than the work it measured. Camera
support was theoretical. Speech recognition on-device took longer than the
speech itself.

**V1 assumption:** the Pi runs no inference at all. An Intel N100 with DDR5
memory does the thinking. That reopens choices V0 had to refuse:

| | Pi 4 (V0) | DXP2800 (V1) |
|---|---|---|
| Prompt evaluation | ~5.7 tok/s | ~60–100 tok/s |
| Generation (4B q4) | ~2.3 tok/s | ~8–10 tok/s |
| Time to first spoken word | 15–40 s | 1.5–3 s |
| Speech recognition | slower than real time | ~10× real time |
| Speech synthesis | ~1–2× real time | ~20× real time |
| Usable context | 2048 tokens | 4096–8192 tokens |
| Reasoning tokens | unaffordable | affordable when asked for |

The honest limit: an N100 makes a 2–4B model *conversational*. It does not make
an 8B model conversational. The sweet spot stays small — the win is that a small
model now responds fast enough to hold a conversation, not that a bigger model
becomes possible.

## The rules this build must obey

1. **The Pi never waits on itself.** If a task on the Pi takes more than a few
   milliseconds of CPU, it belongs on the NAS.
2. **A dead NAS is a visible state, not a hang.** The Pi shows a distinct face
   and reconnects. It never freezes waiting for a socket.
3. **Audio starts flowing before generation finishes.** Any change that breaks
   sentence streaming is a regression regardless of what it improves.
4. **Every phase is measurable.** Time to first audio is the number that
   matters. It gets logged on every turn and it must not drift upward.
5. **Configuration is data, not code.** Model choice, voice, persona, and
   thresholds live in config files and environment variables.
6. **The Pi image stays reproducible.** Whatever the Pi needs must be
   installable from a short script, because it will be reflashed.

## Hardware

**Body — Raspberry Pi 4 (8 GB)**
- 2.1" round LCD on an HDMI driver board — an ordinary framebuffer, no vendor
  driver or overlay needed; expect to force the mode in `config.txt`
- USB microphone
- Speaker (3.5 mm or USB)
- A button for push-to-talk, at least at first
- Pi OS Lite 64-bit, wired Ethernet preferred over Wi-Fi

**Brain — UGREEN NASync DXP2800**
- Intel N100, 4 cores, AVX2
- 8 GB DDR5 — **upgrading to 16 GB is the single best money-for-comfort
  purchase in this project**; UGOS Pro itself uses 2–3 GB and the stack wants
  ~4.5 GB
- 2.5 GbE, NVMe slot for models and the database
- UGOS Pro with Docker and Docker Compose, which is what makes this whole plan
  possible

Sources for the NAS capabilities:
[UGREEN Docker & Compose guide](https://ai.ugreen.com/blogs/knowledge/docker-docker-compose-ugreen-nas),
[DXP2800 product page](https://ai.ugreen.com/products/ugreen-nasync-dxp2800-nas-storage),
[UGOS Pro software overview](https://ai.ugreen.com/pages/solution-software).
