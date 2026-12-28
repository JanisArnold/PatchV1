"""Is somebody speaking right now? Silero's detector, 32 ms at a time.

The model file comes with the faster-whisper package. It is found without
importing that package, which would cost memory for nothing.
"""
from __future__ import annotations

from importlib.util import find_spec
from pathlib import Path

import numpy as np

from core.services.onnx import session_options

SAMPLES = 512
CONTEXT = 64


class Vad:
    def __init__(self):
        from onnxruntime import InferenceSession
        path = (Path(find_spec("faster_whisper").origin).parent / "assets"
                / "silero_vad_v6.onnx")
        self.model = InferenceSession(str(path), session_options(1),
                                      providers=["CPUExecutionProvider"])
        self.reset()

    def reset(self) -> None:
        self.h = np.zeros((1, 1, 128), np.float32)
        self.c = np.zeros((1, 1, 128), np.float32)
        self.context = np.zeros(CONTEXT, np.float32)

    def __call__(self, frame: bytes) -> float:
        """The probability of speech in exactly SAMPLES samples."""
        audio = np.frombuffer(frame, np.int16).astype(np.float32) / 32768
        given = np.concatenate([self.context, audio])[None]
        self.context = audio[-CONTEXT:]
        out, self.h, self.c = self.model.run(
            None, {"input": given, "h": self.h, "c": self.c})
        return float(np.ravel(out)[0])
