"""Record test clips for the speech benchmark, on the PC.

Shows one sentence at a time. Press Enter to start speaking, Enter again to
stop, like push-to-talk. Each clip is saved as clips/NN.wav (16 kHz mono)
with its sentence in clips/NN.txt. Copy the clips folder to
/volume1/docker/patch/speech/clips/ on the NAS afterwards.

    py -m pip install sounddevice numpy
    py docker/speech/record_clips.py

Speak the way you would talk to PATCH: normal speed, normal distance from the
mic. If you have the USB mic meant for the Pi, use that one.
"""

import sys
import wave
from pathlib import Path

import numpy as np
import sounddevice as sd

RATE = 16000
OUT = Path(__file__).parent / "clips"

# Short, like real push-to-talk turns, with the names and terms PATCH must
# get right. A few are deliberately hard.
SENTENCES = [
    "Hey PATCH, what's the time?",
    "Remind me to take a break in an hour.",
    "Okay, that makes sense.",
    "What did we talk about yesterday?",
    "Can you explain how Raft picks a leader?",
    "I just made a coffee, don't judge me.",
    "The benchmark on the NAS is finally running.",
    "I've been practising the Tommy Emmanuel piece all week.",
    "My sister starts her apprenticeship in September.",
    "Should I go hiking above Lake Brienz this weekend?",
    "No, stop, that's wrong.",
    "Set a timer for twenty-five minutes.",
]


def record():
    frames = []
    with sd.InputStream(samplerate=RATE, channels=1, dtype="int16",
                        callback=lambda d, *_: frames.append(d.copy())):
        input("  recording... press Enter to stop ")
    return np.concatenate(frames) if frames else np.zeros((0, 1), np.int16)


def main():
    OUT.mkdir(exist_ok=True)
    print(f"Input device: {sd.query_devices(kind='input')['name']}")
    print(f"Saving to {OUT}\n")
    for i, sentence in enumerate(SENTENCES, 1):
        while True:
            print(f'{i}/{len(SENTENCES)}  "{sentence}"')
            choice = input("  Enter to record, s to skip, q to quit: ").strip()
            if choice == "q":
                sys.exit(0)
            if choice == "s":
                break
            audio = record()
            seconds = len(audio) / RATE
            peak = int(np.abs(audio).max()) if len(audio) else 0
            print(f"  {seconds:.1f} s, peak {peak / 327.67:.0f}%")
            if peak < 1000:
                print("  That is very quiet. Check the mic and try again.")
            if input("  Keep it? [Y/n] ").strip().lower() != "n":
                with wave.open(str(OUT / f"{i:02d}.wav"), "wb") as w:
                    w.setnchannels(1)
                    w.setsampwidth(2)
                    w.setframerate(RATE)
                    w.writeframes(audio.tobytes())
                (OUT / f"{i:02d}.txt").write_text(sentence + "\n",
                                                 encoding="utf-8")
                break
        print()
    print(f"Done. Copy {OUT} to /volume1/docker/patch/speech/clips/")


if __name__ == "__main__":
    main()
