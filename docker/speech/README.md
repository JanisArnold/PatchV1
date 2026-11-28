# Speech benchmark (Phase 1)

Picks PATCH's speech recogniser (STT) and voice (TTS) by measuring them on the
NAS itself. It runs as a one-shot container from the UGOS Container Manager,
so it needs no SSH.

| File | Runs on | What it does |
|---|---|---|
| `record_clips.py` | PC | records your test sentences as 16 kHz WAVs |
| `speech_bench.py` | NAS, in the container | runs every engine, writes the report |
| `requirements.txt` | NAS, in the container | the pinned engine versions |
| `compose.speech.yml` | Container Manager | the one-shot container |

## What it compares

**Recognition.** Each engine transcribes every clip, three times per clip.

| Engine | Why it is here |
|---|---|
| Moonshine v2 small-streaming, medium-streaming | built for short live speech; cost scales with clip length |
| faster-whisper `base.en`, `small.en` (int8) | the known-good control; pads every clip to 30 s |
| Parakeet TDT 0.6B v2 (int8, via `onnx-asr`) | the accuracy option |

**Synthesis.** Each engine speaks five typical first sentences.

| Engine | Why it is here |
|---|---|
| Piper `en_US-lessac-medium`, `en_US-ryan-high` | V0's choice; the fastest by far |
| Kokoro v1.0, int8 and fp32 (via `kokoro-onnx`) | clearly better voice, if the N100 can afford it |

English only, by decision (see [docs/plan.md](../../docs/plan.md#phase-1--the-inference-stack)).

## Running it

1. **Record clips on the PC. Optional, and skipped for now** (decided
   2026-11-28). Without clips the benchmark uses synthetic speech: every
   speed number is valid, but WER is not, so the recogniser is picked on
   latency. Accuracy on your voice is checked in Phase 2, on clips the dev
   client saves during normal use. Go straight to step 2 unless you want a
   deliberate recording session:

   ```
   py -m pip install sounddevice numpy
   py docker/speech/record_clips.py
   ```

   Twelve sentences, one at a time: Enter to start, Enter to stop. Speak as
   you would to PATCH, with the mic PATCH will use if you have it. A clip
   whose peak is very low gets a warning; record it again. The clips land in
   `docker/speech/clips/` as `NN.wav` plus `NN.txt` with the sentence.

   Without clips, the benchmark falls back to synthetic speech made by Piper.
   That still tests that everything runs, but every recogniser scores close
   to 0% WER on it, so the accuracy column means nothing.

2. **Copy to the NAS**, by File Manager or SMB:

   ```
   /volume1/docker/patch/speech/speech_bench.py
   /volume1/docker/patch/speech/requirements.txt
   /volume1/docker/patch/speech/clips/NN.wav, NN.txt   only if you recorded
   ```

3. **Leave the llama container running** (Gemma, from
   [compose.phase0.yml](../compose.phase0.yml)). The benchmark uses it to
   measure synthesis while the LLM generates.

4. **Start the benchmark.** Container Manager > Project > Create, paste
   [compose.speech.yml](compose.speech.yml). The container installs the
   engines, runs once, and stops. Follow it in the container log.

   The first run downloads ~1.5 GB of models into `speech/cache/` and takes
   roughly 10–20 minutes. Later runs reuse the cache. To run again, start the
   same container again; it never restarts by itself.

5. **Read the results** in `/volume1/docker/patch/speech/out/`:
   - `speech-<date>.md`: the report; its name ends in `-synthetic` if no clips
     were found
   - `sample-*.wav`: the same reply in every voice, for listening

## Reading the report

**Recognition table**

| Column | Meaning |
|---|---|
| Load | model load plus warm-up; includes the download on a first run |
| RAM | growth of the process while loading; approximate |
| Latency | end of speech to text, median over clips (worst clip in brackets) |
| Streamed tail | Moonshine only: the time still left after the last audio chunk when the clip is fed while it is spoken. This is the latency PATCH would see if it transcribes while the button is held |
| WER | word error rate against your sentences, ignoring case and punctuation |

Below the table, every transcript is listed, and wrong ones are marked
`(wrong)`. Read them. A WER that is low overall can still hide the errors
that matter, such as "Raft" or "Brienz".

**Synthesis table**

| Column | Meaning |
|---|---|
| First sentence | time to synthesise one whole sentence; with sentence streaming this is what gates the reply |
| RTF | synthesis time divided by audio length; under 1 is faster than real time |

**Synthesis while llama generates.** llama's generation speed alone and with
each TTS engine running beside it, plus TTS latency under that load. The TTS
loop runs non-stop here, so the slowdown is a worst case. In PATCH, TTS only
runs while a reply is being spoken.

**Targets**, from the plan:

| | Target |
|---|---|
| Recognition, 3 s clip | under 400 ms (streamed tail counts if streaming is used) |
| Synthesis, first sentence | under 150 ms for Piper-class; take Kokoro only if it lands under ~200 ms |
| llama generation with TTS | no worse than ~10% below llama alone |

## Options

Set in the `environment:` block of the compose file.

| Variable | Default | Use |
|---|---|---|
| `ONLY` | empty (all) | comma-separated parts of engine names, e.g. `moonshine,piper` |
| `LLAMA_URL` | `http://host.docker.internal:8080` | where llama answers; empty skips the under-load test |

## When something goes wrong

| Symptom | Cause and fix |
|---|---|
| `can't open file '/work/speech_bench.py'` | Wrong host path. Docker silently mounts an empty folder when the path does not exist, the same trap as in Phase 0. Check the files are in `/volume1/docker/patch/speech/` |
| `Could not reach llama` | `host.docker.internal` does not resolve on this Docker version. Set `LLAMA_URL` to `http://<NAS-IP>:8080` |
| An engine row says `failed:` | That engine did not install or load; the rest still ran. The traceback is in the container log |
| Container killed partway through | Probably the 3 GB `mem_limit`. Run fewer engines at once with `ONLY` |
| Report ends in `-synthetic` | Expected while running without clips. If you did record some, check `speech/clips/` has matching `.wav` and `.txt` files |

## Running it on the PC

Useful as a smoke test, not for numbers: a desktop CPU is several times faster
than the N100. Voice quality is the same anywhere, so the PC is fine for
listening to the samples.

```
py -m venv .speech-venv
.speech-venv\Scripts\python -m pip install -r docker/speech/requirements.txt
$env:WORK = "docker/speech"; .speech-venv\Scripts\python docker/speech/speech_bench.py
```

`kokoro-onnx` declares Python below 3.14. On 3.14, install it separately with
`--ignore-requires-python`; it worked in testing. The RAM column shows `nan`
on Windows.

## Privacy

`clips/` holds recordings of your voice. It is gitignored along with `cache/`
and `out/`, and the benchmark never sends audio anywhere: only the model
downloads leave the NAS.
