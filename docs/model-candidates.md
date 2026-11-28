# Model Candidates (September 2026)

A shortlist to benchmark, not a set of decisions. Every claim below comes from
release notes and third-party writeups — some of the "best models of 2026" search
results were plainly generated filler, and even the credible numbers were measured
on other hardware. Nothing here counts until it has run on the N100.

The V0 stack was chosen under Pi 4 constraints. Moving to an N100 does not just
make those choices faster — it makes some of them *wrong*, because they were
compromises for a machine that no longer runs the model.

---

## The language model

### Baseline: Gemma 4 E2B QAT Q4_0

Keep this as the control. It is the model V0 ran, so it is the only way to
attribute a speed change to the hardware rather than to a model swap. Benchmark it
first, then compare everything else against it.

One thing to check while measuring: the E-series uses selective parameter
activation, so "E2B" describes *effective* parameters, not what gets loaded off
disk. Note the actual GGUF file size and the resident memory — a dense 4B may turn
out to be no bigger in RAM despite the larger name. It will not be faster,
though: its compute per token is roughly double E2B's.

### Main challenger: Qwen3.5 4B

The Qwen3.5 family now spans 0.8B, 2B, 4B, and 9B, and 4B is the most consistently
recommended CPU-only pick in 2026 writeups. GGUFs are available from
`unsloth/Qwen3.5-4B-GGUF`, `bartowski/Qwen_Qwen3.5-4B-GGUF`, and
`lmstudio-community/Qwen3.5-4B-GGUF`.

Take **Q4_K_M**, not Q4_0. Q4_0 was correct for Gemma only because Google
QAT-trained for that specific format; for everything else Q4_K_M is better quality
at nearly the same size, and its block structure is usually slightly faster.

`Qwen3.5 2B` is the fallback if 4B lands under ~6 tok/s. Worth pulling both.

### Also worth a look

- **Gemma 4 E4B QAT** — the obvious upgrade if 8 GB allows it. Probably needs the
  16 GB stick.
- **Granite 4.0 Nano** (350M and ~1B, IBM) and **LFM2.5** (230M/350M, Liquid AI) —
  too small to carry a companion conversation, so not brain candidates. The
  interesting part is architectural: both are hybrid SSM designs whose KV cache
  barely grows with context. If context length ever becomes the RAM constraint
  rather than weights, this is the family to watch.

---

## Speech recognition — reconsider faster-whisper

This is the finding that actually changes the plan.

**Whisper always processes a 30-second window**, padding shorter audio to fill it.
A 2-second "what's the weather like" costs the same as a 30-second monologue.
PATCH's entire workload is short push-to-talk utterances, which is the worst
possible fit for that behaviour.

**Moonshine v2** is purpose-built for streaming and edge use, and its cost scales
with actual audio length instead of padding to a fixed window. For a voice
assistant handling 1–4 second utterances, that is the difference that matters — and
it is a bigger lever than picking a smaller Whisper checkpoint.

**Parakeet TDT 0.6B v3** (NVIDIA) is the accuracy option: reportedly better than
Whisper large-v3 on the Open ASR Leaderboard (~6.3% vs ~7.4% average WER) at under
half the size, with very high throughput. The open question is CPU inference —
it is a NeMo model, so check whether a usable ONNX export exists before counting
on it. English-focused.

**faster-whisper** stays the safe fallback. It is well-trodden, containerises
easily, and `base.en` int8 is known to work. It is no longer the obvious default.

Test order: Moonshine v2 first, faster-whisper `base.en` as the control, Parakeet
only if its CPU path turns out to be real. Measure wall-clock latency on a
**2-second** clip, not a 30-second one — a benchmark on long audio will rank these
in the wrong order for this use case.

---

## Speech synthesis — Piper is no longer the automatic answer

V0 chose Piper over Kokoro and wrote down the reason: *"keep it over Kokoro unless
you specifically want the quality bump."* That was a Pi 4 judgment. On an N100 the
quality bump may simply be affordable.

- **Piper** — still the speed king. ~0.03 real-time factor, first audio in roughly
  40 ms, tiny per-voice files, real-time even on a Pi 4. Nothing beats it on
  latency.
- **Kokoro-82M** — 82M params, Apache 2.0, 24 kHz output, 54 voices, and markedly
  better perceived quality (MOS ~4.2, topped the TTS arena at launch). Runs on CPU.

For a companion you talk to daily, voice quality is not cosmetic — it is most of
the personality. The question is whether Kokoro's first-audio latency stays inside
the budget on an N100.

Decide it with a measurement, not a preference: synthesise the same sentence with
both, compare **time to first audio chunk** (not total synthesis time — sentence
streaming means only the first chunk gates the reply), and listen to them back to
back. If Kokoro lands under ~200 ms for a short sentence, take the quality.

Measure it **while the LLM is generating**. In the real pipeline, sentence one is
synthesised while sentence two is still being generated. The two share four
cores and one memory channel. An engine that is fast on an idle box but drags
generation from 11 to 8 tok/s costs more than its own latency suggests.

---

## Language

Everything above assumes English. The `.en` Whisper checkpoints and Moonshine are
English-first, and the Piper voice named in V0 is `en_US`. If PATCH should ever
understand or speak another language, settle that before choosing STT and TTS,
not after. Parakeet v3 and Kokoro both cover several languages, and that changes
the ranking.

**Decided 2026-10-26: English only, for now.** The Phase 1 benchmark therefore
uses the English models: `.en` Whisper, Moonshine `en`, and Parakeet v2 rather
than v3.

---

## Tuning, once a model is chosen

**Measured 2026-09-07, Gemma 4 E2B Q4_0, `--threads 3`:**

| | measured | Phase 0 target | |
|---|---|---|---|
| Generation, short context | 11.3 tok/s | ≥ 6 | comfortably passes |
| Generation, ~900 token context | 8.7 tok/s | — | decays ~23% with context |
| Prompt evaluation | 24–27 tok/s | ≥ 40 | **misses** |

Generation is better than estimated. Prompt evaluation is far worse — I had
guessed 60–100 tok/s, and 24 changes the design rather than just the schedule.
See [architecture.md](architecture.md#anatomy-of-a-turn) for what it forces on
prompt construction. Everything below is about that number, not generation.

**Measured 2026-09-23 with `docker/bench/bench.py`:** medians of 5 runs,
128 generated tokens, `cache_prompt: false`. `baseline` is the config above;
`tb4` adds `--threads-batch 4` and `cpuset: "0-3"`.

| Prompt | Tokens | Prompt eval, baseline → tb4 | Generation, baseline → tb4 | Wait for first token, tb4 |
|---|---|---|---|---|
| short | 60 | 26.9 → 32.0 tok/s (+19%) | 9.5 → 9.4 tok/s | ~2 s |
| medium | 546 | 23.3 → 27.2 tok/s (+17%) | 8.5 → 8.4 tok/s | **~20 s** |
| long | 1287 | 22.0 → 25.5 tok/s (+16%) | 7.9 → 7.9 tok/s | **~50 s** |

What this settles:

- **The two earlier caveats are closed.** Realistic prompt sizes do *not*
  amortise into a faster rate; prompt eval gets slightly slower as the prompt
  grows. And the 4th core helps, but by ~17%, not the 33% it would give if
  prompt eval scaled perfectly with cores.
- **A medium turn waits ~20 s before the first word**, even with the extra core.
  No flag fixes that. Re-evaluating the full prompt every turn is not an option.
- **The 11.3 tok/s generation figure was a boost-clock number.** The first one or
  two short runs of each config hit 11–12.5 tok/s, then settle at ~9.4. The N100
  boosts briefly, then drops to its sustained clock. Plan around ~9.5 at short
  context and ~8 at 1300 tokens.
- One baseline run of the long prompt ended in a connection reset, after four
  identical runs had succeeded. The cause has not been checked yet (crash, or an
  OOM kill against the 6 GB `mem_limit`). The tb4 run completed all 15 runs
  cleanly.

The bigger lever is not a flag at all. It's making sure most of each turn's
prompt never needs evaluating. See
[architecture.md](architecture.md#designing-for-the-prompt-cache).

### Prompt eval — the one worth working on

Generation is memory-bandwidth bound and close to the ceiling of a single
DDR5-4800 channel. Prompt eval is compute-bound, which means it has actual
headroom. Test in this order:

1. **Done, kept: +17% on prompt eval, generation unchanged.**
   **`--threads-batch 4`, keeping `--threads 3`.** The single most likely win.
   Prompt eval is compute-bound and scales with cores; generation is
   bandwidth-bound and barely does. Nothing else runs during prompt eval, so it
   can have all four cores. Generation overlaps with TTS, so it keeps three and
   leaves one free. Needs `cpuset: "0-3"` on the container.
2. **Done: no gain at larger sizes, see above.**
   **Measure at a realistic prompt size.** 50 and 104 tokens are too small to
   amortise the matrix multiplications. A 600-token prompt may well run faster per
   token, which would soften the whole problem. Send it to `POST /completion`
   with `"cache_prompt": false` — otherwise a repeated prompt is served from
   cache and skips prompt eval entirely — and read `timings.prompt_per_second`
   and `timings.predicted_per_second` from the response.
3. **Don't expect a model swap to fix it.** Prompt eval cost scales with the
   parameters that do matrix work per token. Gemma's "effective" parameters
   mostly save embedding lookups, not matmuls, so E2B already costs roughly what
   a dense 2B does. Qwen3.5 2B should land near the current number, not far
   above it; Qwen3.5 4B will likely be smarter but slower here, possibly close
   to half. Benchmark them for quality, and treat any prompt-eval gain as a
   bonus rather than the plan.

### Generation — near the ceiling, leave it alone

11.3 tok/s at short context, decaying to 8.7 by ~900 tokens. The decay is the KV
cache growing. Worth doing:

- **`-fa on`** and **`--cache-type-k q8_0 --cache-type-v q8_0`** to shrink the KV
  cache and slow the decay. This is worth more than it looks, because a companion
  accumulates context all conversation long.
- **`--mlock`** to stop the model being paged out when UGOS gets busy. Does not
  raise the ceiling, but protects consistency on an 8 GB box.

Not worth chasing: with sentence streaming only the first ~15 tokens gate the
reply, so 11 → 13 tok/s saves under 0.2 s. Speculative decoding is out for the
reason V0 already established. More RAM is out — single channel, capacity only.

---

## What this means for the plan

1. **Phase 0** — speed measured for all three. Qwen3.5 4B is out (4.5 tok/s
   generation). Qwen3.5 2B beat the estimate above: ~30% faster than Gemma in
   both phases, but it cannot rewind its cache, and in the quality probes it
   invented facts. **Gemma 4 E2B stays.** Results are in
   [plan.md](plan.md#phase-0--prove-the-nas-can-do-this-go--no-go).
2. **Phase 1** — test Moonshine v2 against faster-whisper on short clips, and
   Kokoro against Piper on time-to-first-chunk. Both are cheap experiments that
   have to happen before anything is wired together, because both change what
   `patch-core` talks to. Run without recorded clips (decided 2026-11-28), so
   this settles speed only; accuracy on real speech follows in Phase 2 from
   clips the dev client saves.
3. Record the winners and the measured numbers in `docker/models/README.md`, and
   replace the estimates in `docs/plan.md` with real figures.
