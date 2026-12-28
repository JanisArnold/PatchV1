# Build Plan

Eight phases, each ending in something you can actually use. Nothing is built on
an assumption that has not been measured yet — which is why Phase 0 exists and
why it comes before a single line of application code.

---

## Phase 0 — Prove the NAS can do this (go / no-go)

**Half a day. Do not skip it and do not write app code first.** The LLM numbers
have now been measured (see the result below). STT, TTS, memory use, and prompt
eval at a realistic size are still estimates. Replace them with measurements
before relying on them.

1. Get a shell. UGOS Pro is Debian 12 underneath, but the terminal is off by
   default — sign in as an administrator, then **Control Panel → Terminal →
   enable SSH**, keep the security level high, and restrict access to the local
   network. Then log in from any SSH client and confirm `docker` and
   `docker compose` respond (expect to need `sudo`).

   You do not strictly *need* SSH — see "getting the image without a shell" below
   — but Phase 0 is a measurement phase, and `docker stats`, `free -h`, container
   logs, and temperature readings are all far easier with a shell than without.
2. Copy one GGUF onto NVMe — start with the model V0 already used, so behaviour
   is a known quantity and the only variable is the hardware. Then benchmark
   Qwen3.5-4B Q4_K_M against it as the main challenger. See
   [model-candidates.md](model-candidates.md) for the shortlist and why.
3. Run the server in a container by hand, no compose file yet. The image is
   `ghcr.io/ggml-org/llama.cpp:server` — the plain CPU build, not `full` (adds
   conversion tools you will never use) and not `light` (CLI only). Skip the
   `-intel`, `-vulkan`, and `-openvino` variants for now; see "the iGPU" below.

   ```bash
   docker run -d --name patch-llama \
     -v /volume1/docker/patch/models:/models:ro \
     -p 8080:8080 --cpus 3 \
     ghcr.io/ggml-org/llama.cpp:server \
     -m /models/<model>.gguf \
     --host 0.0.0.0 --port 8080 \
     --ctx-size 4096 --parallel 1 --threads 3
   ```

   **Pin the build tag** once this works. `:server` moves daily and a silent
   `docker pull` should never be able to change PATCH's behaviour.

   **Check the startup log says `AVX2 = 1`.** Recent CPU images dispatch to the
   best instruction set at runtime and should pick the AVX2 path on Gracemont —
   but confirm it rather than assume, because it is the difference between a
   fast box and a slow one.

   Paths follow the existing `docker` shared folder, so PATCH sits alongside the
   other projects already there:

   ```
   /volume1/docker/patch/models/   the .gguf files
   /volume1/docker/patch/data/     the memory database, from Phase 3 onward
   ```

   If the container fails with a mount error, check the pool number with `df -h` —
   a share is usually `/volume1/<name>`, but not always volume1.

   ### Getting the image without a shell

   The Container Manager's image search only covers Docker Hub, and llama.cpp
   publishes to GitHub's registry instead — so searching for it in the UI finds
   nothing. That is a search limitation, not a pull limitation. Three ways round
   it, best first:

   - **Compose in the GUI.** Container Manager → Project → Create, and paste
     [`docker/compose.phase0.yml`](../docker/compose.phase0.yml) — it names the
     image in full as `ghcr.io/ggml-org/llama.cpp:server`. A fully-qualified
     reference pulls straight from ghcr.io, and these images are public so no
     login is needed. This is also the path the rest of the project uses anyway,
     so it is worth getting working early.

     Two things in that file may need adjusting for your Container Manager
     version: `cpuset` and `mem_limit` are non-swarm keys that some compose
     parsers reject (the equivalent is `deploy.resources.limits`), and the
     healthcheck assumes the `curl` binary exists inside the image — if the
     container reports unhealthy while the server is plainly answering, drop the
     healthcheck rather than debugging it.
   - **Add ghcr.io as a custom registry**, if the Container Manager version
     exposes registry settings: name it `GitHub`, URL `ghcr.io`. Then it appears
     in the search UI like any other.
   - **Sideload a tar**, if the NAS cannot reach ghcr.io at all. On a PC with
     Docker: `docker pull ghcr.io/ggml-org/llama.cpp:server`, then
     `docker save -o llama-server.tar ghcr.io/ggml-org/llama.cpp:server`, copy the
     tar to a NAS share, and import it from the Images tab. Clumsy, but it works
     with no registry access whatsoever.
4. Send requests and read the `print_timing` lines in the container log — they
   report prompt-eval and generation tok/s per request. That is a better
   benchmark than `llama-bench` for this purpose (which is not in the `:server`
   image anyway), because it is the real request path at the real context size.
5. Send a realistic ~600-token prompt, then the same prompt plus one short
   message, and record both. The first is the cold cost; the second is what a
   normal turn costs when the cache hits.
6. Watch RAM headroom with UGOS running, and watch fan noise and package
   temperature under a sustained minute of generation.

**Acceptance:** at least 6 tok/s generation and 40 tok/s prompt eval on a 2–4B q4
model, with at least 1.5 GB of RAM still free.

**Result, 2026-09-07 (Gemma 4 E2B Q4_0, threads 3):** generation 11.3 tok/s —
passes. Prompt eval 24–27 tok/s — **misses the target**. Not a stop, because
prompt caching means most turns evaluate only a short tail, but it converts a
scheduling assumption into a design constraint: `patch-core` must be built
around the prompt cache. See
[architecture.md](architecture.md#designing-for-the-prompt-cache).

**Retest, 2026-09-23 (`docker/bench/bench.py`, sustained clocks):** with
`--threads-batch 4`, prompt eval is 27.2 tok/s at 546 tokens, up 17%. Larger
prompts are not faster per token. Generation is 9.4 tok/s at short context. The
11.3 above was a boost-clock reading. Both still pass or miss as before. Details
in [model-candidates.md](model-candidates.md#tuning-once-a-model-is-chosen).

**Cache hit, 2026-09-23 (`bench.py --cache`): proven.** Run twice. The
second run went to a freshly recreated container, so nothing could come from
the RAM cache, and it is the cleaner of the two:

| | Evaluated | Prompt eval | Generation |
|---|---|---|---|
| medium, prime | 546 | 15.1 s | 8.4 tok/s |
| medium, 5 follow-ups | 10–18 | 0.6–1.1 s | 7.9–8.4 tok/s |
| long, prime | 1258 | 50.8 s | 7.9 tok/s |
| long, 5 follow-ups | 9–18 | 0.6–1.2 s | 7.4–7.8 tok/s |

A follow-up turn pays only for the new line, at 0.6–1.2 s. The design's central
assumption holds. The cold prime is as expensive as the speed test predicted,
which is why rule 4 (warm the cache during idle time) is not optional.

Findings from the two runs:

- **Partial prefix reuse did not work.** The long prime shares roughly 300
  tokens of persona and memories with the medium conversation that was in the
  slot. It reused 29 of them and re-evaluated the remaining 1258. Appending to
  a cached prompt works; rewinding to a point in its middle apparently does
  not. The likely cause is Gemma's sliding-window attention. Once the context
  is longer than the window, the server cannot roll the cache back to an
  arbitrary earlier position. This matters for the prompt layout. See
  [architecture.md](architecture.md#designing-for-the-prompt-cache).
- **The host-RAM prompt cache restores whole conversations.** In the first run,
  both primes evaluated only 5 tokens, because the server restored them from
  earlier benchmark runs. The log confirms it: the medium prime was assigned by
  LRU after a 60-token warm-up, and the long one matched the slot by only 24%.
  This is `--cache-ram`, whose default cap is 8 GiB. The compose file now sets
  1 GiB, and the server accepts the flag.
- **RAM is not a constraint.** During the second run the container used
  ~1.5 GB, and the whole NAS 2.4 GB used plus 4.8 GB page cache. The model file
  is memory-mapped, so it lives in that page cache. It is reclaimable, which
  means UGOS can evict it under pressure, so `--mlock` is worth setting in the
  real stack. OOM is therefore an unlikely cause of the earlier connection
  reset. That reset remains unexplained: the baseline container's log was lost
  when it was recreated. If it recurs, check `OOMKilled` and `RestartCount` in
  `docker inspect patch-llama` before redeploying anything.
- **Generation depends on what the CPU just did.** It ran at ~11 tok/s in the
  first run and ~8 tok/s in the second, after a 15–50 s cold prime had used up
  the boost. Plan on ~8.

**Rewind, 2026-10-26 (`bench.py --rewind`): fixed by `--swa-full`.** The
1287-token prompt was primed, then re-sent cut off at an earlier point with a
new 14-token ending. Ideally only those 14 tokens are evaluated:

| Cut at token | Default: evaluated | `--swa-full`: evaluated |
|---|---|---|
| 1271, 1223, 1031 | 14 (0.8 s) | 14 (0.7–0.8 s) |
| 643 (midpoint) | **657, full re-eval (23.6 s)** | 14 (0.7 s) |
| 300 | **174, partial (6.4 s)** | 14 (0.7 s) |

By default, rewinding works only near the end of the cache, back to somewhere
between ~260 and ~650 tokens. Deeper, the server re-evaluates most or all of
the prompt. This confirms the sliding-window explanation for the earlier 29-of-300
result. With `--swa-full`, every rewind costs only the new tokens, so the
compose file now sets it. Its RAM cost is negligible at a 4096 context. With
`--swa-full` on, the container stayed at ~1.7 GB for a whole cache test, as
read in the Container Manager. That is within the 1.5–2 GB range seen before.

**Qwen3.5, 2026-10-26 (all three tests, Q4_K_M, same config):**

| | Prompt eval | Generation | Follow-up turn | Rewind |
|---|---|---|---|---|
| Gemma 4 E2B, `--swa-full` | 25–27 tok/s | 7.9–8.4 tok/s | 0.6–1.2 s | only new tokens, always |
| Qwen3.5 2B | 33–36 tok/s | 10.2–10.5 tok/s | 0.4–0.7 s | 274–652 tokens, 5.6–19.7 s |
| Qwen3.5 4B | 12.5 tok/s | 4.5–4.8 tok/s | 1.2–2.0 s | 274–652 tokens, 14–52 s |

- **Qwen3.5 4B is out.** Its generation speed is below the 6 tok/s bar.
- **Qwen3.5 2B is ~30% faster than Gemma in both phases.** Estimated first
  audio after a follow-up turn is ~2.0 s, against ~2.7 s for Gemma.
- **Qwen3.5 cannot rewind.** Changing even the last 16 tokens re-evaluated
  514. The pattern across cut points suggests the server falls back to a few
  saved checkpoints (around tokens 136 and 760 here), not to the change
  itself. Gemma without `--swa-full` showed the same fallback at token 300.
  Appending works normally (`--cache`: 9–16 tokens per follow-up).

So Qwen3.5 2B only works with a prompt that strictly appends. A retrieved
episode would have to stay in the history once added, and history would then
fill and compact sooner. That is workable, but it is a real constraint on
`patch-core`, and it rules out ever editing anything above the tail between
compactions.

**Quality, 2026-10-26 (`bench.py --sample`): Gemma stays.** Eight probes on
top of the long conversation, read side by side in
`docker/bench/samples-gemma.md` and `samples-qwen2b.md`. Qwen3.5 2B made things
up: weather for Bern, yesterday's lunch, a two-hour marathon. It also confused
itself with the user ("I hate recipes with more than ten"). Confabulation
disqualifies a companion whose job is remembering things correctly. Gemma
admitted what it could not know and used the memories well. Its faults are
fixable in the prompt, so they are carried into Phase 2:

- It referred to the user in the third person ("Janis' sister").
- It gave a marathon in miles, despite the metric preference.
- It offered to "look it up", which it cannot do.

**Phase 0 verdict: go.** Gemma 4 E2B Q4_0 with `--threads 3
--threads-batch 4 --cache-ram 1024 --swa-full`. A follow-up turn costs
0.6–1.2 s of prompt eval, generation runs at ~8 tok/s, and the container uses
~1.7 GB.

**If it fails:** stop and reconsider before building anything. Options in order
of preference — drop to a smaller model (Qwen3.5 2B); try a smaller quant, since
generation is bandwidth-bound and fewer bytes per token means more tokens per
second; test the iGPU via a Vulkan build; or accept that the NAS is not the right
brain and price a used mini PC.

**More RAM will not help speed.** The DXP2800 has a single SODIMM slot, so it
runs single-channel no matter what is in it. A 16 GB stick buys headroom for the
rest of the stack and nothing else — generation speed is capped by the memory
bandwidth of one DDR5-4800 channel, and that number does not move.

**If the fans are loud:** keep generation at `--threads 3`. Prompt eval can
still use all four cores, because it runs in short bursts. A companion that
makes the NAS audible from the next room is a companion nobody turns on.

**The iGPU, if the CPU numbers disappoint.** The N100's UHD graphics can run the
model via `:server-vulkan` or `:server-intel` (SYCL), but temper expectations:
generation speed is bound by memory bandwidth, and the iGPU shares the same
single-channel DDR5 as the CPU, so the ceiling barely moves. Prompt evaluation is
compute-bound and might improve. Both variants need `/dev/dri` passed into the
container, which UGOS may complicate. Treat it as an experiment to run only after
the CPU baseline is measured — `-vulkan` first, since it avoids the oneAPI
runtime that `-intel` drags in.

---

## Phase 1 — The inference stack

Two services, each independently testable with `curl`, plus a TTS decision. No
PATCH logic yet.

1. `docker/compose.yml` — the Phase 0 file grown up: `llama` plus `stt`, health
   checks, restart policies, and bind mounts under `/volume1/docker/patch`.
2. `llama` — always warm, two slots (`--parallel 2 --ctx-size 8192`),
   q8_0 KV cache, `--threads 3 --threads-batch 4`, `--swa-full`. The reasoning for each flag
   is in [architecture.md](architecture.md#designing-for-the-prompt-cache).
3. `stt` — settle the recogniser first. Whisper pads every clip to a 30-second
   window, which is the wrong shape for 1–4 second push-to-talk utterances, so
   test Moonshine v2 against faster-whisper `base.en` on a **short** clip before
   committing. See [model-candidates.md](model-candidates.md).
4. Piper vs Kokoro-82M on time-to-first-chunk. The V0 choice of Piper was a Pi 4
   compromise and deserves rechecking on the N100. Run the comparison **while
   `llama` is generating**: TTS runs concurrently with generation in the real
   pipeline, so how much each engine slows generation counts as much as its own
   latency. The winner most likely runs in-process inside `patch-core` (see
   [architecture.md](architecture.md#containers)), so there is no `tts` service.
   Prove it produces acceptable audio on the N100 now, before it is wired into
   anything.
5. **Decided 2026-10-26: English only, for now.** That keeps the `.en` Whisper
   models, Moonshine and Parakeet v2 in the running. Adding a language later
   means re-running the speech benchmark with multilingual models; nothing
   else in the pipeline depends on it.

**How to run 3 and 4:** [docker/speech/](../docker/speech/) holds a one-shot
benchmark container for the Container Manager, so no SSH is needed. It
compares Moonshine v2 (small, medium), faster-whisper (`base.en`, `small.en`)
and Parakeet TDT 0.6B v2 on recognition, and Piper (lessac, ryan) against
Kokoro (int8, fp32) on synthesis, including while `llama` generates.

**Decided 2026-11-28: run it without recorded clips.** The benchmark falls
back to synthetic speech, which settles every speed question (latency, RAM,
TTS time, slowdown under load) but makes every recogniser look perfect, so it
cannot judge accuracy on Janis's accent. Pick the recogniser on latency for
now. Accuracy is checked later on real speech that the Phase 2 dev client
saves as a side effect of use (Phase 2, step 7); if transcripts are poor,
rerun the benchmark on those clips and swap the engine, which is one config
line behind the STT interface. `docker/speech/record_clips.py` stays for a
deliberate recording session if one is ever wanted.

A local smoke test on the PC (12 threads, synthetic clips)
already put Kokoro int8 at ~1.1 s per first sentence against ~0.1 s for
Piper, so Kokoro may not fit on the N100 at all. Step-by-step instructions,
how to read the report, and troubleshooting are in
[docker/speech/README.md](../docker/speech/README.md).
6. `docker/models/README.md` recording exactly which files were downloaded and
   from where, so this is reproducible after a disk failure.

**Acceptance:** completion and transcription both reachable with a `curl`
one-liner, the chosen TTS produces a playable file, and the stack survives a NAS
reboot and comes back on its own.

**Status, 2026-12-22:** `docker/compose.yml` and `docker/patch-core/Dockerfile`
exist. They have not been built, because the PC has no Docker; it is checked
that all Python packages exist for the container's platform. Speech recognition
runs inside `patch-core` for now, not as a service of its own, which saves a
container and a network hop. All engines of the benchmark can be selected with
one line (`PATCH_STT`, `PATCH_TTS`).

**Benchmark result on the NAS, 2026-12-22** (synthetic speech, so the
latencies count and the error rates only roughly):

| Recogniser | Latency, median (max) | Errors |
|---|---|---|
| **Parakeet TDT 0.6B v2, int8** | **811 ms (1845)** | none |
| faster-whisper `base.en` | 953 ms (1054) | "leader" heard as "liter" |
| Moonshine small | 1091 ms (2344), 532 ms if streamed | invents a "you" |
| Moonshine medium | 1672 ms (1894), 1155 ms if streamed | invents a "Yeah." |
| faster-whisper `small.en` | 3121 ms (3143) | "Raft" heard as "REFT" |

| Voice | First sentence, median | While llama generates |
|---|---|---|
| **Piper `lessac-medium`** | **209 ms** | **668 ms** |
| Piper `ryan-high` | 1290 ms | 3147 ms |
| Kokoro int8 | 2415 ms | 5453 ms |
| Kokoro fp32 | 2517 ms | 3563 ms |

- **Parakeet and a Piper `medium` voice are set.** Both miss the targets above
  (400 ms, 150 ms); nothing tested meets them. Changing either is one line.
- **Parakeet needs about 0.8 GB of memory**, measured on the PC; the RAM
  column of the benchmark report is not reliable.
- **On a CPU without VNNI, int8 Parakeet returns empty text without an
  error.** Found on the PC (i7-8700). `stt.py` switches to a slower, correct
  mode there. The N100 is not affected.
- **Continuous synthesis cuts generation from 9.0 to 2.3 tok/s.** Piper needs
  only 7% of the time it speaks, so in a real reply the effect is short.
- **If recognition feels slow:** streaming Moonshine while the user speaks
  would save ~0.3 s, at the price of its invented words.

**First start of the real stack, 2026-12-28:** the image builds on the NAS and
`patch-core` starts. `llama` refused `--mlock` (`invalid argument`, build
b13597), so the flag is gone. Without it UGOS may evict the model from memory
when it is short; if replies are slow after a long pause, look there first.

**First spoken conversation on the NAS, 2026-12-28:** everything works,
including a timer that speaks up. Recognition coped with a real voice except
for the abbreviation "HSLU". The voice was annoying, so it is now Piper
`en_GB-northern_english_male-medium`: 83 ms per sentence on the PC against 89
for `lessac` and 95 for `en_US-joe-medium`, the second choice. Janis's rule: it
may sound robotic, speed matters more.

**Replies started after 5.5-10 s, and why.** The NAS's `turns.jsonl` showed
~4 s of prompt evaluation per spoken turn, whether 11 or 44 tokens were new;
~1.8 s for a typed one; 0.3-0.4 s on the Phase 0 container. Two causes, both
ours: onnxruntime's spinning threads stalled the model, and the second slot
slowed it. Details in
[architecture.md](architecture.md#sharing-four-cores).

Whole spoken turns on four cores of the PC, before and after: first audio
1.1-2.8 s, now 0.6-1.0 s.

**Confirmed on the NAS the same day**, spoken turns, without the first one
after a start:

| | Before | After |
|---|---|---|
| Prompt evaluation | ~4.0 s | 0.5-1.6 s |
| Generation | 3-10 tok/s | 9.4-10.9 tok/s |
| First audio | 5.5-10.5 s | 3.1-4.4 s |

Still above the 3 s target. What is left, for later:

- Recognition takes 0.7-1.4 s, and the first sentence 0.6-2.2 s to be written.
- The first turn after a start took 6.7 s, with 1,141 page-ins. Later turns
  with many page-ins (`turns.jsonl`) also read slower than the ones with few,
  though ~3.3 GB were free. Probably parts of the model come from disk. Worth
  trying: keeping the model in memory with whatever replaced `--mlock`.

**The voice jumps between high and deep, and stays that way for now**
(Janis, 2026-12-28). Piper picks a new pitch for every sentence, 104 to 142 Hz
for the same speaker, and switching off its randomness does not help. Shifting
each sentence to one pitch by playing it slower or faster measured well and
sounded worse, because it changes the timbre too. If this comes up again: try a
steadier voice, or a pitch shift that keeps the timbre.

**Measure:** transcription time for a 3 s clip (target under 400 ms), synthesis
time for a 12-word sentence (target under 150 ms).

---

## Phase 2 — `patch-core` and the protocol

The conversation loop, with a laptop standing in for the Pi. Building the
protocol against a laptop client first means the Pi never blocks progress.

1. WebSocket server; one session per connection; explicit state machine
   (`idle -> listening -> thinking -> speaking -> idle`).
2. Turn pipeline: buffer audio, transcribe, build prompt, stream tokens, assemble
   sentences, synthesise per sentence, stream audio back.
3. Port the sentence assembler from V0 (`main:patch/streaming.py`) — it is small
   and it was already correct.
4. Cancellation: a `cancel` message aborts the llama request, drops queued
   sentences, and returns to idle within ~200 ms. Turn ids on every message so
   the client can drop audio that was already in flight.
5. Prompt assembly ordered by volatility, and `llama` on two slots with
   foreground turns pinned to slot 0 — from the first version, not retrofitted.
   Both are cheap now and painful later; see
   [architecture.md](architecture.md#designing-for-the-prompt-cache).
6. Structured per-turn logging: one JSONL line with `stt_ms`, `prompt_n` (prompt
   tokens actually evaluated, from the response's `timings`), `prompt_eval_ms`,
   `first_token_ms`, `first_audio_ms`, `total_ms`, and token counts.
   `first_audio_ms` is the headline number; `prompt_n` is the early warning.
7. A `tools/devclient.py` that uses the laptop microphone and speakers and speaks
   the same protocol the Pi will. It saves every utterance as a 16 kHz WAV
   with what STT heard beside it, in the same `NN.wav` / `NN.txt` layout the
   speech benchmark reads. Correcting the `.txt` files turns ordinary use into
   the accent test Phase 1 skipped. The folder is gitignored, like
   `docker/speech/clips/`.
8. STT and TTS sit behind small interfaces in `patch-core`, chosen by config,
   so the engine can change without touching the turn pipeline.
9. Only `patch-core`'s port is published. `llama` and `stt` stop exposing theirs.

**Acceptance:** hold a five-turn spoken conversation from the laptop. Median
`first_audio_ms` under 3000 ms (the budget works out to ~2.8 s), and `prompt_n`
under ~50 on every turn after the first. Barge-in works. Killing the `llama`
container mid-turn produces an `error` state, not a hang.

**Status, 2026-11-28: built and tested on the PC; acceptance not yet run.**
Steps 1–8 exist in `core/` and `tools/devclient.py`; step 9 is in
`docker/compose.yml`. The update of 2026-12-22 is under Phase 3.

- The tests (`tests/`) cover the turn lifecycle over a real WebSocket against
  a fake llama-server: full turn, empty transcript, cancel, barge-in by a new
  utterance, llama down (an `error` state, not a hang), token check, and
  cache warming at startup. Cancel and barge-in are verified to close the
  stream to llama, which is what stops generation server-side.
- An end-to-end run of `python -m core` with the real engines on the PC
  (faster-whisper `base.en`, Piper lessac, fake llama) transcribed a
  synthesised question exactly and spoke the reply. Warm on the PC: Piper
  ~85 ms per sentence, Whisper `base.en` ~650 ms for 3 s of audio. Both are
  several times slower on their first call, so `patch-core` warms them at
  startup. Whisper's 650 ms is on a 12-thread desktop; on the N100 it will be
  worse, which is the latency case for Moonshine in the Phase 1 benchmark.
- Design choices made while building:
  - The prompt is rendered by llama-server's own template (`/apply-template`)
    and sent raw to `/completion`, so the cached prefix is under byte-exact
    control and the same text can warm the cache with `n_predict: 0`.
  - A cancelled turn keeps the user's message and whatever was generated.
    Those tokens are in slot 0 already, so recording them keeps the next
    prefix intact.
  - A new connection replaces the old one, and the conversation survives
    reconnects.

**Running it on the PC** against the NAS's llama (port 8080 is still
published by `compose.phase0.yml`):

```
py -m venv .venv
.venv\Scripts\python -m pip install -r core/requirements.txt -r tools/requirements.txt
$env:PATCH_LLAMA_URL = "http://<NAS-IP>:8080"; .venv\Scripts\python -m core
.venv\Scripts\python tools/devclient.py          # second terminal
```

The first start downloads the Whisper and Piper models into `data/cache/`.
Per-turn timings are appended to `data/turns.jsonl`; that file is the
acceptance evidence. `.venv\Scripts\python -m pytest tests` runs the tests.

---

## Phase 3 — Memory

V0's memory design was the strongest part of it, and the reasoning behind it is
documented on `main`. Rebuild it rather than copy it. The storage side carries
over almost unchanged. How memory gets *into the prompt* has to change, because
V0 never had a prompt cache to protect.

1. SQLite (WAL) on the `/data` bind mount: sessions, turns, summaries, episodes,
   facts. FTS5 virtual tables with triggers; BM25 ranking in SQL, not Python.
2. **Core facts go into the stable block wholesale**: a capped set of the most
   important ones, not a per-turn top-k. Per-turn fact retrieval reshuffles tokens
   near the top of the prompt and discards the cache below them.
3. **Episodes are retrieved only when the turn asks for them**, using V0's
   memory-cue classifier. They sit at the tail of the prompt with a budget of a
   few dozen tokens. Keep V0's aggressive clipping: 41 ms per prompt token is
   cheaper than the Pi's 175, not cheap.
4. **History compaction in large steps.** Let recent turns grow to a threshold
   (~1,500 tokens of working prompt), then summarise the older half into the
   summary block in one go. Never drop one old turn per new turn — that
   invalidates the cache on every turn.
5. Distillation (summary plus `FACT: subject | predicate | value` lines) and
   compaction run as background jobs on slot 1. They are idle-gated as in V0,
   and also **preemptible**: aborted on `utterance_start`, retried at the next
   idle.
6. **Cache warming.** After anything rewrites the stable block, send the new
   prefix to slot 0 with `n_predict: 0` during idle. The user's next turn should
   pay only for the user's own message.
7. Introspection over the socket for debugging what was retrieved and why.

**Acceptance:** tell PATCH three facts across separate sessions, restart every
container, and have it recall them. `first_audio_ms` must not regress by more
than 200 ms versus Phase 2. That includes the turn right after a distillation
or compaction, which is the turn that would expose a missing cache warm.

**Status, 2026-12-22: built, and passing on the PC against the real Gemma.**
The PC has the same GGUF file the NAS runs and a `llama-server` (from Ollama),
so Phases 2 and 3 no longer depend on a fake. `tools/acceptance.py` holds a
scripted eight-turn conversation, interrupts it, waits for compaction, restarts
`patch-core`, and asks what it remembers. Run on the PC's CPU, with the flags
of `docker/compose.yml`:

| Check | Result | Target |
|---|---|---|
| New prompt tokens per turn, worst | 24 | 50 |
| New prompt tokens right after compaction | 12 | 50 |
| Back to idle after `cancel` | 3 ms | 200 ms |
| Three facts recalled after a restart, plus one old exchange | yes | yes |
| Admits what it was never told | yes | yes |

The run also passes with the Phase 0 flags (one slot), which is what the NAS
runs today; background jobs then share the conversation's slot.

Token counts carry over to the NAS, because they depend on the server and not
on its speed. Times do not. The NAS result is below. **Still open:** real speech.

Differences from the plan above:

- **One background job, not two.** Distillation and compaction are the same
  model call. Facts from a conversation that is still in the prompt gain
  nothing from being listed as well, and adding them early would re-evaluate
  the whole prompt.
- **No sessions table.** The conversation simply continues after a restart.
  Two pointers in the database say where the prompt starts and how far
  distillation has come.
- **A new value replaces the old one in code** ("lives in: Basel" retires
  "lives in: Bern"). Asked to name outdated facts, Gemma never did.
- **Episodes hold only the user's side**, at most two, at most 110 characters
  each. PATCH's own replies are mostly reactions.
- **Notes stay in history** with the turn they belong to. Removing them would
  change text that is already cached.
- **Date and time** are added when the wording asks for them. Not planned, but
  "what day is it" is a question people ask.

What the real model showed that the fake could not:

- The text used to warm the cache was not a true prefix of the next prompt:
  Gemma's template formats a trailing reply as unfinished. Fixed by rendering
  the next turn with a placeholder and cutting there.
- A reply does not always tokenise the way it was generated, which made some
  turns cost 55 tokens. The cache is now warmed after every turn, while the
  reply is still playing.
- llama-server closes idle connections, and reusing one at that moment failed
  the turn. Every request now opens its own.
- "Say plainly that you don't know" made PATCH deny things it had just been
  told. The persona now names its sources first.
- Gemma assigns the sister's dog to the user, whatever the prompt says. This
  is not solved. It is a limit of the model.

**Result on the NAS, 2026-12-22: all checks pass**, against the unchanged
Phase 0 container (one slot, build b13597). Speech recognition was not part of
it, and synthesis ran on the PC.

| | Target | Measured |
|---|---|---|
| New prompt tokens per turn | 50 | at most 24 |
| Time to first audio, median | 3000 ms | 1536 ms |
| Generation | 6 tok/s | 9-14 tok/s |
| Prompt eval, 217-295 tokens cold | 40 tok/s | 73-84 tok/s |
| First turn after compaction | - | 5.8 s |

- **The first run failed** with 77 new tokens. A cache warm-up could run after
  a reply was generated but before it was in the history, and rewound the
  cache by one turn. A turn now holds the slot until it is committed.
- **Prompt eval is about three times faster than in Phase 0** (27 tok/s). The
  reason is not known; a newer llama.cpp build is the likely one.
- **The 5.8 s are a wait, not work:** only 12 tokens were new. With one slot,
  the turn waits until the server notices that a background job was cancelled.
  Two slots and `--batch-size 128` in `docker/compose.yml` are meant to fix
  this. **Still open:** measure that once the stack runs on the NAS.

---

## Phase 3b — Timers, reminders, web page

Not in the original plan; added 2026-12-22. It needs no hardware and gives the
daily use that Phase 7 is about. How it works is in
[architecture.md](architecture.md#timers-reminders-and-the-web-page).

**Status:** built, tested on the PC with the real Gemma.

**Acceptance, open:** on the device, a reminder set by voice is spoken on time,
stops when the button is pressed, and survives a restart of the stack.

---

## Phase 4 — The Pi as a thin client

Now the real body.

1. Fresh Pi OS Lite 64-bit. `pi/install.sh` from the first command onward, so the
   image is reproducible.
2. Audio in: ALSA capture at 16 kHz mono, 20 ms frames, straight to the socket.
3. Audio out: play incoming PCM through ALSA with a small jitter buffer.
4. Push-to-talk on a GPIO button.
5. Reconnect with exponential backoff. Disconnection is a state, never an
   exception trace.
6. Systemd unit, starting on boot, restarting on failure.

**Acceptance:** press the button, talk, hear PATCH — with no terminal attached
and no keyboard. Unplug the NAS mid-sentence and the Pi recovers on its own when
it returns. `first_audio_ms` from the Pi is within 300 ms of the laptop client;
anything worse points at the audio path or the network.

**Status, 2026-12-28: voice works on the Pi 4, hands-free.** Recognition is
weaker than on the PC; the cheap USB microphone is the suspect, not yet proven.
The button is untested, and Janis does not plan one. `pi/` holds the client, and
`pi/install.sh` sets up a fresh Pi OS Lite. Its logic is tested against the
real server with a fake microphone and speaker: talking, interrupting, a slip
of the finger, a lost connection.

- Audio goes through `arecord` and `aplay`: nothing to compile, and ALSA
  converts the sample rate. Everything is installed with apt.
- The microphone is always open, and the last 200 ms are sent along with the
  button press, so the first word is not cut off. Nothing leaves the Pi while
  the button is up.
- "Speaking" is shown until the loudspeaker is done, not until the server is:
  synthesis is faster than speech.
- Wiring: the button between GPIO 17 (pin 11) and ground (pin 9).

**Watch for:** USB mic sample-rate mismatches, ALSA underruns on playback, and
Wi-Fi jitter. Use Ethernet while debugging so the network is not a variable.

---

## Phase 5 — The face

**The look, decided by Janis on 2026-12-28:** not a face but **one eye**, a
glowing amber pixel chevron "^" in a dark round lens. The body around it is
planned as an off-white, angular 3D-printed head with an olive lens ring and
side covers, an antenna with orange bands, a tilting neck on a dark base, and
the lettering "PATCH SCOUT". The lens sits a little left of the middle, seen from
the front. The head does not move, and there is no button.

| State | The eye |
|---|---|
| idle | "^", breathing, glancing around, blinking |
| listening | opens into a full triangle that grows with your voice |
| thinking | a light runs round the triangle |
| speaking | "^" that stretches with its own voice |
| error | red-orange, upside down |
| disconnected | shut: a dim line |


The panel is a cheap AliExpress round LCD on an HDMI driver board, which is the
easy case: no vendor kernel module, no device-tree overlay, no SPI bandwidth
ceiling. It is an ordinary framebuffer.

1. Get a picture at the right resolution first, before writing any render code.
   Cheap HDMI boards frequently report wrong EDID or none at all, so expect to
   force the mode in `/boot/firmware/config.txt` — `hdmi_force_hotplug=1` plus an
   explicit `hdmi_cvt` line, or a `video=HDMI-A-1:<w>x<h>@60D` kernel parameter on
   the KMS stack. Note the working lines in `pi/install.sh` the moment they work;
   this is exactly the setting that gets lost on a reflash.
2. Render straight to the framebuffer with SDL2 (pygame on KMSDRM or fbcon). No X,
   no desktop.
3. Design inside the inscribed circle. The panel is round, so the corners of the
   framebuffer are simply not visible — anything that must be seen stays well
   inside the circle.
4. Eye states driven by the `state` messages already flowing: `idle`,
   `listening`, `thinking`, `speaking`, `error`, `disconnected`.
5. Blinks and small idle motion, so it looks alive rather than frozen.
6. Run the display in its own thread or process — a slow frame must never delay
   audio.

**Status, 2026-12-28: works on the round 480x480 display.** It is drawn straight
into `/dev/fb0`: the first version, through pygame's KMSDRM, left the boot text
on the display. KMSDRM remains the fallback. `pi/face.py` runs as its own
process at 30 fps. `python -m pi.face --demo` shows it in a window. All
measures are relative to the display's radius, so the unknown resolution does
not matter. To force a mode: `sudo DISPLAY_MODE=480x480 pi/install.sh`, which
sets the `video=` kernel parameter. The `hdmi_*` lines in `config.txt` named
above are ignored by the KMS driver that current Pi OS uses.

**Acceptance:** the face reacts within ~100 ms of a state change, audio timings
are unchanged with the display running, and the display survives a reboot with no
monitor ever attached.

**Watch for:** the Pi dropping HDMI output when nothing is detected at boot —
`hdmi_force_hotplug=1` exists for exactly this — and a frame loop that quietly
eats a core. Cap it at 30 fps; the face does not need more.

---

## Phase 6 — Hands-free

**Moved forward on 2026-12-28:** Janis has no button and does not want one, and
chose the name ("Hey PATCH") over reacting to everything.

**Status: built, works on the PC** (`core/handsfree.py`, described in
[architecture.md](architecture.md#hands-free)). It differs from the plan below:
the Pi streams all sound to the NAS, Parakeet recognises the name instead of a
wake-word model, and the microphone is ignored while PATCH speaks.

- 18 synthetic voices: the name was recognised in 50 of 54 sentences, and none
  of 54 sentences without it woke PATCH. The misses ("He patch") now count too.
- A 80-second scene in real time with the real model went right throughout:
  other people talking, name, follow-up, name alone, timer, "just listen".
- **First try with a real voice on the NAS, the same day:** it works, including
  a story of nearly two minutes. The name only counted after a pause, which
  was annoying, and phrases behind an "um, okay, so" were missed. Both are
  changed since; not yet tried on the NAS.
- **Open:** a television inside the
  8 seconds after a reply will be taken for an answer.
- **Open:** a mute control, and interrupting by voice.

The original plan:

1. **Echo first.** With push-to-talk, the mic is only live while the button is
   held. With an open mic it hears PATCH's own voice from the speaker, and
   barge-in fires on PATCH talking over itself. A USB mic plus a separate speaker
   has no hardware echo cancellation, so choose one before anything else. Either
   software AEC using the known playback signal as the reference (WebRTC's AEC
   or speexdsp, feasible on the Pi), or a speakerphone-style USB device with AEC
   built in. The fallback is to mute the mic during playback, which works but
   gives up barge-in.
2. VAD gate on the Pi (webrtcvad or silero-onnx, both cheap enough) so silence is
   not streamed constantly.
3. Wake word on the NAS (openWakeWord), running on the VAD-gated audio with a
   short pre-roll so the start of the wake word is not clipped. The Pi stays
   dumb, which is the whole design.
4. An unmistakable mute control. An always-listening microphone in a home needs
   an off switch that is physical and obvious.

**Acceptance:** the wake word fires reliably from a few metres, PATCH does not
interrupt itself when it speaks, false positives are rare enough not to be
annoying, and muting is instant and visible on the face.

---

## Phase 7 — Living with it

### Faster answers, 2026-12-28

From the last hands-free turns on the NAS (`turns.jsonl`), roughly: 1.0-1.6 s of
silence before PATCH believes you are done, 0.5-1.7 s to recognise speech,
0.3-1.0 s to read it, and 0.6-2.3 s for the first sentence and its sound.

- **Done: use the silence** ([how](architecture.md#hands-free)). On the PC, from
  the last word to the first sound, four questions: 2.25, 2.19, 3.12, 2.50 s
  before; 1.90, 1.63, 2.50, 2.27 s now. The replies differ in length, so single
  pairs are rough. **Not yet measured on the NAS.**
- **Not done: a shorter first sentence**, by asking for it in the persona. It
  shrank from 49 to 27 characters on average, about 0.5 s at the NAS's speed.
  But whole replies fell from 101 to 55 characters, sounded flat, and one
  invented a meal. Janis decides.
- **Not done: speaking at the first comma.** Few first sentences have a useful
  one, and every extra piece adds one of the pitch jumps Janis disliked.
- **Open: slow outliers.** Some turns took 4 s to read a few words. Several of
  those had over 1,000 page-ins, so parts of the 3.3 GB model came back from disk; at
  least one had few and must have another cause, perhaps other work on the NAS.
  This llama.cpp has `--load-mode mmap+mlock` in place of `--mlock`, but the NAS
  had only 2.1-3.5 GB available, so locking the model could starve it.

1. Compose stack on `restart: unless-stopped`, verified across a full NAS reboot.
2. Model, voice, and persona swappable by editing config and restarting one
   container.
3. A weekly glance at the JSONL log to catch latency drift:
   `tools/report.py data/turns.jsonl`.
4. Back up `/data` — the memory database is the only irreplaceable thing in the
   project. `patch-core` already writes a daily copy to `data/backups/` and
   keeps 14; that folder still has to leave the NAS's own disks.
5. Only now: revisit reasoning tokens for hard questions, longer context, and the
   camera. None of them is cheap at the measured speeds. A few hundred reasoning
   tokens is 30+ seconds of generation, and an image is hundreds of prompt
   tokens. They can only exist as explicit, opt-in, visibly slow actions, never
   on a normal turn.

---

## Open questions to resolve early

| Question | Blocks | When |
|---|---|---|
| Which model, given real measured speed? | everything downstream | **Resolved:** Gemma 4 E2B. Qwen3.5 2B was faster but confabulated |
| English only, or other languages too? | STT and TTS model choice | **Resolved:** English only, for now |
| Is `/volume1` on HDD or NVMe? | cold start, spin-up stalls, `--mlock` | Phase 0 — the 28 s load is a hint |
| 8 GB, or a 16 GB stick? | capacity only — never speed, single channel | after `docker stats` on the full stack |
| Is the NAS somewhere fan noise matters? | thread caps | Phase 0 |
| Ethernet or Wi-Fi to the Pi? | latency stability | Phase 4 |
| Which echo-cancellation approach? | hands-free listening | before Phase 6 |
| What resolution does the HDMI board actually report? | Phase 5 config.txt | Phase 5 |

## Risks, honestly

- **The N100 underdelivers — partly realised.** Generation beat the estimate;
  prompt eval came in at a quarter of it. The design now depends on the prompt
  cache working. If something defeats it (a chat template, a retrieval
  shortcut, a background job evicting the slot), latency degrades to ~4 s per
  100 tokens with no gradual warning. That is why `prompt_n` is logged on
  every turn.
- **The cache discipline is the complex part of `patch-core`.** Slot pinning,
  preemption, compaction, and warming are each simple, but together they are
  the part most likely to hide bugs. They deserve tests from the start.
- **8 GB is tight.** UGOS takes 2–3 GB before PATCH starts, and a second KV slot
  adds to the stack's share. A 16 GB SODIMM buys capacity (never speed) if
  `docker stats` shows it is needed.
- **The NAS becomes a single point of failure.** It is also already the single
  point of failure for the household's files, so this is a known and accepted
  trade.
- **Audio over the network is where the fiddly bugs live.** Sample rates, buffer
  sizes, underruns, clock drift. Budget more time for Phase 4 than it looks like
  it needs.
- **Scope creep.** Camera, wake word, and reasoning are all sitting right there
  and all affordable now. Every one of them costs latency. The voice loop has to
  be good first.
