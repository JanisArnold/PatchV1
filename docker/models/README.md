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

## Later additions

- **STT** — Moonshine v2 or faster-whisper `base.en` int8, decided in Phase 1.
- **TTS** — Piper `en_US-lessac-medium` or Kokoro-82M, decided in Phase 1.

Both choices are open; the candidates and how to compare them are in
[docs/model-candidates.md](../../docs/model-candidates.md). Record the exact
model ids and file names here once chosen.

## After a model changes

Update the `-m` flag in the compose file, restart only the `llama` service, and
re-run the Phase 0 benchmark. Model swaps invalidate every latency number in
`docs/plan.md`, so note the new ones.
