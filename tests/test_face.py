"""The eye's shapes, without a display."""
import tempfile
import unittest
from pathlib import Path

from pi.face import FPS, GRID, POSES, Face, Framebuffer


def settle(state, level=0.0, seconds=1.0):
    face = Face(seed=1)
    for n in range(int(seconds * FPS)):
        face.step(state, level, n / FPS, 1 / FPS)
    return face


def rows(face, state):
    out = {}
    for col, row, _ in face.cells(state, 0.5):
        out.setdefault(row, []).append(col)
    return [out[r] for r in sorted(out)]


class EyeTests(unittest.TestCase):
    def test_awake_is_a_chevron_and_error_turns_it_over(self):
        def width(cols):
            return max(cols) - min(cols)
        awake = rows(settle("idle"), "idle")
        self.assertLess(width(awake[0]), width(awake[-1]))
        self.assertGreater(width(awake[-1]) + 1, len(awake[-1]))  # no base
        error = rows(settle("error"), "error")
        self.assertGreater(width(error[0]), width(error[-1]))

    def test_listening_closes_the_triangle(self):
        base = rows(settle("listening"), "listening")[-1]
        self.assertEqual(len(base), max(base) - min(base) + 1)

    def test_speaking_follows_the_voice(self):
        quiet = len(rows(settle("speaking", 0.0), "speaking"))
        loud = len(rows(settle("speaking", 1.0), "speaking"))
        self.assertGreater(loud, quiet + 6)

    def test_asleep_is_a_dim_line(self):
        self.assertLessEqual(
            len(rows(settle("disconnected"), "disconnected")), 3)

    def test_stays_inside_the_round_panel(self):
        for state in POSES:
            for col, row, _ in settle(state, 1.0).cells(state, 0.5):
                self.assertLess(((col - GRID / 2) ** 2
                                 + (row - GRID / 2) ** 2) ** 0.5,
                                0.8 * GRID / 2, state)


class FramebufferTests(unittest.TestCase):
    def check(self, bits, stride, pixel):
        """A red dot at (3, 2) has to land on the right bytes."""
        with tempfile.TemporaryDirectory() as d:
            Path(d, "virtual_size").write_text("480,480\n")
            Path(d, "bits_per_pixel").write_text(f"{bits}\n")
            Path(d, "stride").write_text(f"{stride}\n")
            Path(d, "fb0").write_bytes(b"\xff" * stride * 480)
            screen = Framebuffer(str(Path(d, "fb0")), d)
            screen.canvas.fill((0, 0, 0))
            screen.canvas.set_at((3, 2), (255, 0, 0))
            screen.show()
            screen.file.close()
            data = Path(d, "fb0").read_bytes()
        self.assertEqual(len(data), stride * 480)
        at = 2 * stride + 3 * len(pixel)
        self.assertEqual(data[at:at + len(pixel)][:3], pixel[:3])
        self.assertEqual(sum(data[:at]), 0)

    def test_16_bit(self):
        self.check(16, 960, b"\x00\xf8")

    def test_32_bit_with_padding(self):
        self.check(32, 2048, b"\x00\x00\xff\x00")
