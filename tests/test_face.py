"""The eye's shapes, without a display."""
import unittest

from pi.face import FPS, GRID, POSES, Face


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
