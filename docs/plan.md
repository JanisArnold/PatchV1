# Build Plan

Eight phases, each ending in something you can actually use. Nothing is built on
an assumption that has not been measured yet — which is why Phase 0 exists and
why it comes before a single line of application code.

---

## Phase 0 — Prove the NAS can do this (go / no-go)

**Half a day. Do not skip it and do not write app code first.** Every number in
these documents is an estimate from N100 specifications. Replace them with
measurements before committing to the architecture.

1. Get a shell. UGOS Pro is Debian 12 underneath, but the terminal is off by
   default — sign in as an administrator, then **Control Panel → Terminal →
   enable SSH**, keep the security level high, and restrict access to the local
   network. Then log in from any SSH client and confirm `docker` and
   `docker compose` respond (expect to need `sudo`).

   You do not strictly *need* SSH — see "getting the image without a shell" below
   — but Phase 0 is a measurement phase, and `llama-bench`, `free -h`, container
   logs, and temperature readings are all far easier with a shell than without.
2. Copy one GGUF onto NVMe — start with the model V0 already used, so behaviour
   is a known quantity.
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
4. Run `llama-bench` against the model. Record prompt-eval tok/s and generation
   tok/s.
5. Send a realistic ~600-token prompt and time it end to end.
6. Watch RAM headroom with UGOS running, and watch fan noise and package
   temperature under a sustained minute of generation.

**Acceptance:** at least 6 tok/s generation and 40 tok/s prompt eval on a 2–4B q4
model, with at least 1.5 GB of RAM still free.

**If it fails:** stop and reconsider before building anything. Options in order
of preference — upgrade to 16 GB RAM; drop to a smaller model; test the iGPU via
a Vulkan build of llama.cpp; or accept that the NAS is not the right brain and
price a used mini PC.

**If the fans are loud:** cap threads at 3 and pin with `--cpuset-cpus`. A
companion that makes the NAS audible from the next room is a companion nobody
turns on.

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

Three containers, each independently testable with `curl`. No PATCH logic yet.

1. `docker/compose.yml` — the Phase 0 file grown up: `llama` plus `stt`, health
   checks, restart policies, and bind mounts under `/volume1/docker/patch`.
2. `llama` — always warm, `--parallel 1`, `--ctx-size 4096`, threads capped.
3. `stt` — faster-whisper, `base.en` int8, HTTP endpoint taking a WAV.
4. Piper: decide between a Wyoming container and building it into `patch-core`.
   The latter is likely — see the caveat in
   [architecture.md](architecture.md#containers) — in which case there is no
   `tts` service and this step is a Phase 2 concern instead. Either way, prove
   Piper synthesises acceptable audio on the N100 now, before it is wired into
   anything.
5. `docker/models/README.md` recording exactly which files were downloaded and
   from where, so this is reproducible after a disk failure.

**Acceptance:** completion and transcription both reachable with a `curl`
one-liner, Piper produces a playable file, and the stack survives a NAS reboot
and comes back on its own.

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
   sentences, and returns to idle within ~200 ms.
5. Structured per-turn logging: one JSONL line with `stt_ms`, `retrieval_ms`,
   `prompt_eval_ms`, `first_token_ms`, `first_audio_ms`, `total_ms`, and token
   counts. `first_audio_ms` is the headline number.
6. A `tools/devclient.py` that uses the laptop microphone and speakers and speaks
   the same protocol the Pi will.

**Acceptance:** hold a five-turn spoken conversation from the laptop. Median
`first_audio_ms` under 2500 ms. Barge-in works. Killing the `llama` container
mid-turn produces an `error` state, not a hang.

---

## Phase 3 — Memory

V0's memory design was the strongest part of it, and the reasoning behind it is
documented on `main`. Rebuild it rather than copy it, because the constraints
that shaped some of its compromises are gone.

1. SQLite (WAL) on the NVMe bind mount: sessions, turns, summaries, episodes,
   facts. FTS5 virtual tables with triggers; BM25 ranking in SQL, not Python.
2. Retrieval per turn: top facts, top-3 episodes, recent turns. Now that prompt
   evaluation is roughly 15x faster, the aggressive V0 clipping can be relaxed —
   but relax it *while watching* `prompt_eval_ms`, not on faith.
3. Distillation: one background model call every N turns producing a summary and
   `FACT: subject | predicate | value` lines. Gated to idle, exactly as in V0 —
   with `--parallel 1` the model is still a single shared resource.
4. Introspection over the socket for debugging what was retrieved and why.

**Acceptance:** tell PATCH three facts across separate sessions, restart every
container, and have it recall them. `first_audio_ms` must not regress by more
than 200 ms versus Phase 2.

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

**Watch for:** USB mic sample-rate mismatches, ALSA underruns on playback, and
Wi-Fi jitter. Use Ethernet while debugging so the network is not a variable.

---

## Phase 5 — The face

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

**Acceptance:** the face reacts within ~100 ms of a state change, audio timings
are unchanged with the display running, and the display survives a reboot with no
monitor ever attached.

**Watch for:** the Pi dropping HDMI output when nothing is detected at boot —
`hdmi_force_hotplug=1` exists for exactly this — and a frame loop that quietly
eats a core. Cap it at 30 fps; the face does not need more.

---

## Phase 6 — Hands-free

Only after push-to-talk has been genuinely comfortable for a while.

1. VAD gate on the Pi (webrtcvad or silero-onnx, both cheap enough) so silence is
   not streamed constantly.
2. Then wake word: the Pi streams continuously and openWakeWord runs on the NAS.
   16 kHz mono is 256 kbit/s — nothing on a LAN — and it keeps the Pi dumb, which
   is the whole design.
3. An unmistakable mute control. An always-listening microphone in a home needs
   an off switch that is physical and obvious.

**Acceptance:** the wake word fires reliably from a few metres, false positives
are rare enough not to be annoying, and muting is instant and visible on the face.

---

## Phase 7 — Living with it

1. Compose stack on `restart: unless-stopped`, verified across a full NAS reboot.
2. Model, voice, and persona swappable by editing config and restarting one
   container.
3. A weekly glance at the JSONL log to catch latency drift.
4. Back up `/data` — the memory database is the only irreplaceable thing in the
   project.
5. Only now: revisit reasoning tokens for hard questions, longer context, and the
   camera. They are affordable on the N100, but they are all regressions to
   `first_audio_ms` and must be opt-in per turn.

---

## Open questions to resolve early

| Question | Blocks | When |
|---|---|---|
| What resolution does the HDMI board actually report? | Phase 5 config.txt | Phase 5; interface itself is settled — HDMI |
| Ethernet or Wi-Fi to the Pi? | latency stability | Phase 4 |
| 8 GB, or upgrade to 16 GB? | model size and stack comfort | decide on Phase 0's numbers |
| Which model, given real measured speed? | everything downstream | Phase 0 |
| Is the NAS somewhere fan noise matters? | thread caps | Phase 0 |

## Risks, honestly

- **The N100 underdelivers.** Estimates here come from specifications, not from
  your box. Phase 0 exists precisely to find this out cheaply.
- **8 GB is tight.** UGOS takes 2–3 GB before PATCH starts, and the stack wants
  about 4.5 GB. It should fit; a 16 GB SODIMM removes the question entirely.
- **The NAS becomes a single point of failure.** It is also already the single
  point of failure for the household's files, so this is a known and accepted
  trade.
- **Audio over the network is where the fiddly bugs live.** Sample rates, buffer
  sizes, underruns, clock drift. Budget more time for Phase 4 than it looks like
  it needs.
- **Scope creep.** Camera, wake word, and reasoning are all sitting right there
  and all affordable now. Every one of them costs latency. The voice loop has to
  be good first.
