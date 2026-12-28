"""onnxruntime settings for sharing four cores with the language model.

By default onnxruntime's threads keep spinning while they wait for work.
llama-server's threads wait for each other at every step, so one spinning
neighbour on the same core stalls all of them. Measured on four cores: with
the default, the model wrote 0.1 tok/s while Piper spoke; with one thread and
no spinning, 14 tok/s.
"""
from __future__ import annotations


def session_options(threads: int):
    import onnxruntime
    o = onnxruntime.SessionOptions()
    o.intra_op_num_threads = threads
    o.inter_op_num_threads = 1
    o.add_session_config_entry("session.intra_op.allow_spinning", "0")
    return o
