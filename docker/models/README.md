# Models

Nothing in this folder is committed. This file records exactly what to fetch and
where it goes, so the stack is reproducible after a reflash or a disk failure.

Everything lives on the NAS under the existing `docker` share:

```
/volume1/docker/patch/models/
```

## LLM — Gemma 4 E2B, QAT Q4_0

The model V0 already ran on the Pi, so its behaviour is a known quantity. That is
the point for Phase 0: measure the *hardware* change, not a model change at the
same time.

- Repo: `google/gemma-4-E2B-it-qat-q4_0-gguf`
- File: `gemma-4-E2B_q4_0-it.gguf` — mixed case, underscore before `q4_0`

```bash
pip install -U "huggingface_hub[cli]"
hf auth login          # the google/gemma repos are gated; accept the licence on HF first
hf download google/gemma-4-E2B-it-qat-q4_0-gguf gemma-4-E2B_q4_0-it.gguf --local-dir .
```

Always take the `-qat-` checkpoint, never a community PTQ quant of the base
model. Same RAM, meaningfully smarter. Unsloth's dynamic `UD-Q4_K_XL` GGUFs are
worth comparing once a baseline exists.

**Download it somewhere with a browser and copy the file into the share.** It is
tempting to let `llama-server` fetch it with `-hf` instead, but these repos are
gated, which means putting a Hugging Face token into the compose file. Not worth
it for a file that gets downloaded once.

If the model is still sitting on the Pi from V0, copying it across the LAN is
faster than downloading it again:

```bash
scp admin@<pi-ip>:~/models/gemma-4-E2B_q4_0-it.gguf .
```

## LLM challengers — Qwen3.5 4B and 2B, Q4_K_M

The Phase 0 comparison against Gemma. Both repos are open, so no login is needed.

- Repos: `unsloth/Qwen3.5-4B-GGUF`, `unsloth/Qwen3.5-2B-GGUF`
- Files: `Qwen3.5-4B-Q4_K_M.gguf`, `Qwen3.5-2B-Q4_K_M.gguf`
- Skip the `mmproj-*.gguf` files. They are the vision encoder, not needed for text.

```bash
hf download unsloth/Qwen3.5-4B-GGUF Qwen3.5-4B-Q4_K_M.gguf --local-dir .
hf download unsloth/Qwen3.5-2B-GGUF Qwen3.5-2B-Q4_K_M.gguf --local-dir .
```

Or download them in a browser from the repos' "Files" tab.

**Expect the cache to behave differently.** Qwen3.5 is a hybrid: 24 of its 32
layers use linear attention, which keeps a running state instead of a per-token
cache. A running state cannot be rolled back, so `bench.py --rewind` may show
full re-evaluation where Gemma with `--swa-full` reused everything. `--swa-full`
does nothing for these layers. Appending (the `--cache` test) should still work.

## Later additions

- **STT** — Moonshine v2, faster-whisper `.en` int8 or Parakeet TDT 0.6B v2,
  decided in Phase 1.
- **TTS** — Piper `en_US-lessac-medium` / `ryan-high` or Kokoro v1.0, decided
  in Phase 1.

The speech benchmark in [docker/speech/](../speech/README.md) downloads all of
these into its own cache. Only the winners get recorded here, with exact files.

Both choices are open; the candidates and how to compare them are in
[docs/model-candidates.md](../../docs/model-candidates.md). Record the exact
model ids and file names here once chosen.

## After a model changes

Update the `-m` flag in the compose file, restart only the `llama` service, and
re-run the Phase 0 benchmark. Model swaps invalidate every latency number in
`docs/plan.md`, so note the new ones.
