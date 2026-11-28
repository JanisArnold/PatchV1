"""Phase 1 speech benchmark: speech recognition and synthesis on the NAS.

Runs inside the container from compose.speech.yml and needs no shell on the
NAS. Results go to /work/out/, which is the share folder
/volume1/docker/patch/speech/out/, so they can be read from any PC.

Speech recognition (STT). Each engine transcribes every clip in /work/clips/.
For each one it records:
  - latency: time from end of speech to text, median of 3 runs per clip
  - WER: word error rate against the clip's .txt transcript
Moonshine is also run as a stream, fed while "speaking". Only the time after
the last chunk counts, because PATCH can transcribe while the button is held.

Speech synthesis (TTS). Each engine speaks a set of typical first sentences.
For each one it records:
  - time to the first sentence's audio, which gates the reply
  - real-time factor
It also writes a sample reply per voice to out/ for listening.

If LLAMA_URL is set, both TTS engines are measured again while llama is
generating, and the generation speed is recorded with and without TTS. In
PATCH the two run at the same time and compete for the same four cores.

Each engine is guarded, so one that fails to install or load is reported and
skipped, and the rest still run.
"""

import json
import os
import re
import statistics
import threading
import time
import traceback
import urllib.request
import wave
from datetime import datetime
from pathlib import Path

import numpy as np

WORK = Path(os.environ.get("WORK", "/work"))
CLIPS = WORK / "clips"
CACHE = WORK / "cache"
OUT = WORK / "out"
LLAMA_URL = os.environ.get("LLAMA_URL", "").rstrip("/")
# Optional comma-separated filter, e.g. ONLY="moonshine,kokoro v1.0 int8".
# An engine runs if its label contains any of the parts.
ONLY = [s.strip() for s in os.environ.get("ONLY", "").split(",") if s.strip()]
RUNS = 3


def wanted(label):
    return not ONLY or any(part in label for part in ONLY)

# Used only if clips/ is empty. Synthetic speech is far easier to recognise
# than a real voice, so these flatter every engine: the speed numbers hold,
# the WER does not. Real clips come from docker/speech/record_clips.py or,
# from Phase 2 on, from the dev client.
FALLBACK_CLIPS = [
    "Hey PATCH, what's the time?",
    "Remind me to take a break in an hour.",
    "What did we talk about yesterday?",
    "Okay, that makes sense.",
    "Can you explain how Raft picks a leader?",
    "I just made a coffee, don't judge me.",
]

# Typical first sentences of a reply. Only the first sentence gates the reply,
# because the rest is synthesised while it plays.
TTS_SENTENCES = [
    "Morning!",
    "Ha, fair enough.",
    "You said you wanted to stop drinking coffee after four.",
    "Raft's leader election is one of those things that clicks all at once.",
    "So they don't all get impatient at the exact same moment.",
]
TTS_SAMPLE = ("Morning! You're up early for once. Big plans today, or just an "
              "ambush by the alarm clock? Either way, I'm glad you're here.")

KOKORO_BASE = ("https://github.com/thewh1teagle/kokoro-onnx/releases/"
               "download/model-files-v1.0/")

report = []


def say(line=""):
    print(line, flush=True)
    report.append(line)


def rss_mb():
    """Resident memory of this process, in MB."""
    try:
        pages = int(Path("/proc/self/statm").read_text().split()[1])
        return pages * os.sysconf("SC_PAGE_SIZE") / 2**20
    except OSError:
        return float("nan")


def fetch(url, dest):
    if not dest.exists():
        print(f"  downloading {dest.name}...", flush=True)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".part")
        with urllib.request.urlopen(url, timeout=600) as r, tmp.open("wb") as f:
            while chunk := r.read(1 << 20):
                f.write(chunk)
        tmp.rename(dest)
    return dest


# --- audio helpers ---------------------------------------------------------

def resample(audio, rate, target=16000):
    if rate == target:
        return audio.astype(np.float32)
    n = int(len(audio) * target / rate)
    x = np.linspace(0, len(audio) - 1, n)
    return np.interp(x, np.arange(len(audio)), audio).astype(np.float32)


def read_wav(path):
    with wave.open(str(path)) as w:
        rate, ch, width = w.getframerate(), w.getnchannels(), w.getsampwidth()
        raw = w.readframes(w.getnframes())
    if width != 2:
        raise ValueError(f"{path.name}: only 16-bit WAV is supported")
    audio = np.frombuffer(raw, np.int16).astype(np.float32) / 32768
    if ch > 1:
        audio = audio.reshape(-1, ch).mean(axis=1)
    return resample(audio, rate)


def write_wav(path, audio, rate):
    pcm = (np.clip(audio, -1, 1) * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())


def words(text):
    return re.sub(r"[^a-z0-9' ]", " ", text.lower()).split()


def edit_distance(a, b):
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        prev, row[0] = row[0], i
        for j, y in enumerate(b, 1):
            prev, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1,
                                       prev + (x != y))
    return row[-1]


# --- clips -----------------------------------------------------------------

def load_clips():
    clips = []
    for wav in sorted(CLIPS.glob("*.wav")):
        txt = wav.with_suffix(".txt")
        if txt.exists():
            clips.append((wav.stem, read_wav(wav),
                          txt.read_text(encoding="utf-8").strip()))
    if clips:
        say(f"{len(clips)} recorded clips from {CLIPS}")
        return clips, False

    say("No recorded clips found; synthesising fallback clips with Piper.")
    say("**Speed numbers are valid. WER is not: synthetic speech flatters "
        "every engine, so compare recognisers on latency only.**")
    voice = piper_voice("en_US-ryan-high")
    for i, text in enumerate(FALLBACK_CLIPS):
        chunks = list(voice.synthesize(text))
        audio = np.concatenate([c.audio_float_array for c in chunks])
        rate = chunks[0].sample_rate
        # A little silence either side, as a push-to-talk clip would have.
        pad = np.zeros(int(rate * 0.3), np.float32)
        clips.append((f"synthetic-{i}", resample(np.concatenate(
            [pad, audio, pad]), rate), text))
    return clips, True


# --- speech recognition ----------------------------------------------------

def stt_faster_whisper(name):
    from faster_whisper import WhisperModel
    model = WhisperModel(name, device="cpu", compute_type="int8",
                         cpu_threads=4, download_root=str(CACHE / "whisper"))

    def run(audio):
        segments, _ = model.transcribe(audio, language="en", beam_size=1,
                                       without_timestamps=True,
                                       vad_filter=False)
        return " ".join(s.text.strip() for s in segments)
    return run, None


def stt_moonshine(arch_name):
    from moonshine_voice import Transcriber, get_model_for_language
    from moonshine_voice.moonshine_api import ModelArch
    arch = ModelArch[arch_name]
    path, arch = get_model_for_language("en", arch,
                                        cache_root=CACHE / "moonshine")
    t = Transcriber(model_path=path, model_arch=arch)

    def text_of(transcript):
        return " ".join(line.text.strip() for line in transcript.lines)

    def run(audio):
        return text_of(t.transcribe_without_streaming(audio.tolist(), 16000))

    def stream(audio):
        """Feed the clip in 100 ms chunks; time only what is left at the end."""
        s = t.create_stream(update_interval=0.5)
        s.start()
        step = 1600
        for i in range(0, len(audio), step):
            s.add_audio(audio[i:i + step].tolist(), 16000)
        t0 = time.perf_counter()
        result = s.stop()
        latency = time.perf_counter() - t0
        s.close()
        return text_of(result) if result else "", latency
    return run, stream


def stt_parakeet(name):
    import onnx_asr
    model = onnx_asr.load_model(name, quantization="int8")

    def run(audio):
        return model.recognize(audio, sample_rate=16000)
    return run, None


STT_ENGINES = [
    ("moonshine small-streaming", stt_moonshine, "SMALL_STREAMING"),
    ("moonshine medium-streaming", stt_moonshine, "MEDIUM_STREAMING"),
    ("faster-whisper base.en", stt_faster_whisper, "base.en"),
    ("faster-whisper small.en", stt_faster_whisper, "small.en"),
    ("parakeet-tdt-0.6b-v2 int8", stt_parakeet, "nemo-parakeet-tdt-0.6b-v2"),
]


def bench_stt(clips):
    say("\n## Speech recognition\n")
    say("| Engine | Load | RAM | Latency, median (max) | Streamed tail | WER |")
    say("|---|---|---|---|---|---|")
    transcripts = []
    for label, factory, arg in STT_ENGINES:
        if not wanted(label):
            continue
        try:
            before = rss_mb()
            t0 = time.perf_counter()
            run, stream = factory(arg)
            run(clips[0][1])  # warm-up, not counted
            load = time.perf_counter() - t0
            ram = rss_mb() - before

            latencies, tails, errors, ref_words = [], [], 0, 0
            for name, audio, ref in clips:
                times = []
                for _ in range(RUNS):
                    t0 = time.perf_counter()
                    text = run(audio)
                    times.append(time.perf_counter() - t0)
                latencies.append(statistics.median(times))
                errors += edit_distance(words(ref), words(text))
                ref_words += len(words(ref))
                transcripts.append((label, name, ref, text))
                if stream:
                    tails.append(stream(audio)[1])

            tail = (f"{statistics.median(tails) * 1000:.0f} ms"
                    if tails else "-")
            say(f"| {label} | {load:.1f} s | {ram:.0f} MB "
                f"| {statistics.median(latencies) * 1000:.0f} ms "
                f"({max(latencies) * 1000:.0f}) | {tail} "
                f"| {errors / max(ref_words, 1):.1%} |")
        except Exception as e:
            say(f"| {label} | failed: {type(e).__name__}: {e} | | | | |")
            traceback.print_exc()

    say("\nLoad includes the download on a first run. RAM is the growth of "
        "this process while loading, so it is approximate.")
    say("\n### Transcripts\n")
    for label, name, ref, text in transcripts:
        mark = "" if words(ref) == words(text) else "  (wrong)"
        say(f"- **{label}**, {name}: {text}{mark}")
    say(f"\nReferences: " + "; ".join(f"{n}: {r}" for n, _, r in clips))


# --- speech synthesis ------------------------------------------------------

def piper_voice(name):
    from piper import PiperVoice
    from piper.download_voices import download_voice
    d = CACHE / "piper"
    d.mkdir(parents=True, exist_ok=True)
    if not (d / f"{name}.onnx").exists():
        print(f"  downloading Piper voice {name}...", flush=True)
        download_voice(name, d)
    return PiperVoice.load(d / f"{name}.onnx")


def tts_piper(name):
    voice = piper_voice(name)

    def speak(text):
        chunks = list(voice.synthesize(text))
        return (np.concatenate([c.audio_float_array for c in chunks]),
                chunks[0].sample_rate)
    return speak


def tts_kokoro(model_file, voice="af_heart"):
    from kokoro_onnx import Kokoro
    model = fetch(KOKORO_BASE + model_file, CACHE / "kokoro" / model_file)
    voices = fetch(KOKORO_BASE + "voices-v1.0.bin",
                   CACHE / "kokoro" / "voices-v1.0.bin")
    k = Kokoro(str(model), str(voices))

    def speak(text, v=voice):
        return k.create(text, voice=v, lang="en-us")
    speak.voices = ["af_heart", "am_michael", "bf_emma"]
    return speak


TTS_ENGINES = [
    ("piper lessac-medium", tts_piper, ("en_US-lessac-medium",)),
    ("piper ryan-high", tts_piper, ("en_US-ryan-high",)),
    ("kokoro v1.0 int8", tts_kokoro, ("kokoro-v1.0.int8.onnx",)),
    ("kokoro v1.0 fp32", tts_kokoro, ("kokoro-v1.0.onnx",)),
]


def time_sentences(speak):
    """Seconds per first sentence, and the overall real-time factor."""
    times, audio_s = [], 0.0
    for s in TTS_SENTENCES:
        t0 = time.perf_counter()
        audio, rate = speak(s)
        times.append(time.perf_counter() - t0)
        audio_s += len(audio) / rate
    return times, sum(times) / audio_s


def llama_generate(result):
    body = {"prompt": "User: Tell me a long story about a lighthouse keeper."
                      "\nPATCH:", "n_predict": 200, "ignore_eos": True,
            "temperature": 0.7, "cache_prompt": True}
    req = urllib.request.Request(f"{LLAMA_URL}/completion",
                                 json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=300) as r:
        result["tps"] = json.load(r)["timings"]["predicted_per_second"]


def bench_tts():
    say("\n## Speech synthesis\n")
    loaded = []
    say("| Engine | Load | RAM | First sentence, median (max) | RTF |")
    say("|---|---|---|---|---|")
    for label, factory, args in TTS_ENGINES:
        if not wanted(label):
            continue
        try:
            before = rss_mb()
            t0 = time.perf_counter()
            speak = factory(*args)
            speak("Warm up.")
            load = time.perf_counter() - t0
            ram = rss_mb() - before
            times, rtf = time_sentences(speak)
            say(f"| {label} | {load:.1f} s | {ram:.0f} MB "
                f"| {statistics.median(times) * 1000:.0f} ms "
                f"({max(times) * 1000:.0f}) | {rtf:.2f} |")
            loaded.append((label, speak))

            for v in getattr(speak, "voices", [None]):
                audio, rate = speak(TTS_SAMPLE, v) if v else speak(TTS_SAMPLE)
                slug = re.sub(r"[^a-z0-9]+", "-", label) + (f"-{v}" if v else "")
                write_wav(OUT / f"sample-{slug}.wav", audio, rate)
        except Exception as e:
            say(f"| {label} | failed: {type(e).__name__}: {e} | | | |")
            traceback.print_exc()
    say("\nRTF is synthesis time divided by audio length; under 1 is faster "
        "than real time. Listen to the sample-*.wav files in out/.")

    if not LLAMA_URL:
        say("\nLLAMA_URL is not set, so TTS was not measured under load.")
        return

    say("\n## Synthesis while llama generates\n")
    try:
        alone = {}
        llama_generate(alone)
        say(f"llama alone: {alone['tps']:.1f} tok/s\n")
    except Exception as e:
        say(f"Could not reach llama at {LLAMA_URL}: {e}")
        return

    say("| Engine | llama tok/s with TTS | First sentence under load, median (max) |")
    say("|---|---|---|")
    for label, speak in loaded:
        result = {}
        gen = threading.Thread(target=llama_generate, args=(result,))
        gen.start()
        time.sleep(1.0)  # let generation get going before TTS starts
        times = []
        while gen.is_alive():
            t, _ = time_sentences(speak)
            times += t
        gen.join()
        tps = result.get("tps", float("nan"))
        say(f"| {label} | {tps:.1f} ({tps / alone['tps'] - 1:+.0%}) "
            f"| {statistics.median(times) * 1000:.0f} ms "
            f"({max(times) * 1000:.0f}) |")
    say("\nIn PATCH, TTS runs only while a reply plays, not continuously, so "
        "this is the worst case for the slowdown.")


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    CACHE.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("HF_HOME", str(CACHE / "huggingface"))
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M")
    say(f"# Speech benchmark, {stamp}\n")
    say(f"CPU threads available: {os.cpu_count()}")

    clips, synthetic = load_clips()
    bench_stt(clips)
    bench_tts()

    path = OUT / f"speech-{stamp}{'-synthetic' if synthetic else ''}.md"
    path.write_text("\n".join(report) + "\n", encoding="utf-8")
    print(f"\nwritten to {path}", flush=True)


if __name__ == "__main__":
    main()
