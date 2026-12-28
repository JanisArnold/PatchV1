"""PATCH's eye on the round display: one glowing pixel chevron, "^".

Runs as its own process, so a slow frame can never delay audio. It is told the
state and a loudness and works out everything else, including blinking, itself.

    python -m pi.face --preview eye.png       every state, five moments each
    python -m pi.face --demo                  cycle through them in a window

The eye is one triangle whose measures change: flat is shut, "^" is awake,
with its base drawn it is wide open, upside down it is unhappy. It is drawn on
a coarse grid of GRID x GRID cells across the display, so any resolution
works, and stays near the middle: the panel's corners do not exist.
"""
from __future__ import annotations

import argparse
import math
import os
import random
import sys
import time
from dataclasses import dataclass, replace
from pathlib import Path

FPS = 30
GRID = 48
BACKGROUND = (9, 8, 7)
AMBER = (255, 158, 36)
EMBER = (200, 70, 6)       # what dim cells fade towards, like a cooling wire
HOT = (255, 238, 150)      # the middle of the stroke
RED = (255, 74, 28)


@dataclass
class Pose:
    """Everything a state decides, in cells. Poses are blended, never
    switched, which is what makes the eye open and shut."""
    width: float = 9.0     # from the middle to a lower corner
    height: float = 9.0    # negative: upside down
    stroke: float = 1.7    # half the thickness of the line
    base: float = 0.0      # 0 to 1: how much of the triangle's base is there
    light: float = 1.0
    red: float = 0.0
    chase: float = 0.0     # a light running round the triangle
    look_x: float = 0.0
    look_y: float = 0.0


POSES = {
    "idle": Pose(),
    "listening": Pose(width=11.0, height=17.0, base=1.0),
    "thinking": Pose(width=9.0, height=14.0, base=1.0, chase=1.0),
    "speaking": Pose(width=10.0, height=8.0),
    "error": Pose(width=8.0, height=-10.0, red=1.0, light=0.9),
    # Asleep: the NAS is not there.
    "disconnected": Pose(width=7.0, height=0.0, stroke=1.0, light=0.3),
}


def _mix(a, b, k: float):
    if isinstance(a, tuple):
        return tuple(x + (y - x) * k for x, y in zip(a, b))
    return a + (b - a) * k


def _along(px, py, ax, ay, bx, by) -> tuple[float, float]:
    """Distance from a point to the line a-b, and where on it (0 to 1)."""
    dx, dy = bx - ax, by - ay
    length = dx * dx + dy * dy
    k = ((px - ax) * dx + (py - ay) * dy) / length if length else 0.0
    k = max(0.0, min(1.0, k))
    return math.hypot(px - ax - k * dx, py - ay - k * dy), k


class Face:
    def __init__(self, seed: int | None = None):
        self.random = random.Random(seed)
        self.pose = replace(POSES["disconnected"])
        self.level = 0.0
        self.blink_at = 2.0
        self.glance_at = 4.0
        self.glance = (0.0, 0.0)
        self.drawn: list | None = None

    def step(self, state: str, level: float, t: float, dt: float) -> None:
        self.level = _mix(self.level, level, 1 - math.exp(-dt / 0.04))
        target = replace(POSES.get(state, POSES["error"]))
        if state == "idle":
            if t > self.glance_at:
                self.glance = self.random.choice(
                    [(0, 0), (0, 0), (-5, 0), (5, 0), (-4, -3), (4, -3)])
                self.glance_at = t + self.random.uniform(1.5, 5)
            target.look_x, target.look_y = self.glance
            target.light = 0.92 + 0.08 * math.sin(t * 1.5)
        elif state == "listening":
            target.width += 2.5 * self.level
            target.height += 3.5 * self.level
            target.light = 0.8 + 0.2 * self.level
        elif state == "speaking":
            target.height += 12 * self.level
            target.stroke += 0.7 * self.level
        elif state == "error":
            target.light = 0.65 + 0.25 * math.sin(t * 3)
        elif state == "disconnected":
            target.light = 0.28 + 0.10 * math.sin(t * 1.1)
        # Settles in about 100 ms: quick, but visibly a movement. Loudness
        # must keep up with syllables, so it is quicker.
        k = 1 - math.exp(-dt / (0.03 if state == "speaking" else 0.06))
        self.pose = Pose(**{name: _mix(getattr(self.pose, name),
                                       getattr(target, name), k)
                            for name in vars(target)})

    def _open(self, state: str, t: float) -> float:
        """1 with the eye open, towards 0 while it blinks."""
        if state in ("disconnected", "error"):
            return 1.0
        if t > self.blink_at + 0.18:
            self.blink_at = t + self.random.uniform(2.5, 6.5)
        phase = (t - self.blink_at) / 0.18
        return 1 - 0.95 * math.sin(math.pi * phase) if 0 < phase < 1 else 1.0

    def cells(self, state: str, t: float) -> list:
        """The lit cells as (column, row, colour)."""
        p, wide = self.pose, self._open(state, t)
        height = p.height * wide
        # Whole cells only: a shape gliding between cells would shimmer.
        x0, y0 = GRID // 2 + round(p.look_x), GRID // 2 + round(p.look_y)
        top, bottom = y0 - height / 2, y0 + height / 2
        left, right = x0 - p.width, x0 + p.width
        sides = [(left, bottom, x0, top), (x0, top, right, bottom)]
        if p.base > 0.05:
            half = p.width * p.base
            sides.append((right, bottom, right - half, bottom))
            sides.append((left + half, bottom, left, bottom))
        starts = (0.0, 1.0, 2.0, 2.5)       # of each side, on the way round
        lengths = (1.0, 1.0, 0.5, 0.5)
        head = t * 2.6 % 3
        reach = p.stroke + 1
        lit = []
        rows = range(max(0, int(min(top, bottom) - reach)),
                     min(GRID, int(max(top, bottom) + reach) + 2))
        for row in rows:
            for col in range(max(0, int(left - reach)),
                             min(GRID, int(right + reach) + 2)):
                (d, k), n = min((_along(col, row, *side), n)
                                for n, side in enumerate(sides))
                if d > p.stroke:
                    continue
                light = p.light
                if p.chase > 0.02:
                    behind = (head - starts[n] - k * lengths[n]) % 3
                    light *= 1 - p.chase * (1 - max(0.16, 1 - behind / 1.6))
                colour = _mix(_mix(HOT, AMBER, (d / p.stroke) ** 2 * 0.75),
                              RED, p.red * 0.85)
                light = max(0.0, min(1.0, light))
                colour = _mix(EMBER, colour, light ** 0.7)
                # In steps, so that slow breathing does not mean a new
                # picture every frame.
                light = round(light * 48) / 48
                lit.append((col, row, tuple(
                    round(c) for c in _mix(BACKGROUND, colour, light))))
        return lit

    def draw(self, surface, state: str, t: float) -> bool:
        """False if the picture is still the one drawn last time."""
        import pygame
        cells = self.cells(state, t)
        if cells == self.drawn:
            return False
        self.drawn = cells
        w, h = surface.get_size()
        cell = max(1, min(w, h) // GRID)
        size = cell * GRID
        corner = (w - size) // 2, (h - size) // 2
        lit = pygame.Surface((GRID, GRID), 0, 24)
        for col, row, colour in cells:
            lit.set_at((col, row), colour)
        glow = pygame.Surface((GRID, GRID), 0, 24)
        surface.fill(BACKGROUND)
        # The glow: the same picture, blurred by shrinking it, added below.
        for small, strength in ((GRID // 3, 105), (GRID // 8, 75)):
            blur = pygame.transform.smoothscale(lit, (small, small))
            blur.fill((strength, strength * 7 // 10, strength // 3),
                      special_flags=pygame.BLEND_RGB_MULT)
            blur = pygame.transform.smoothscale(blur, (GRID, GRID))
            glow.blit(blur, (0, 0), special_flags=pygame.BLEND_RGB_ADD)
        surface.blit(pygame.transform.smoothscale(glow, (size, size)), corner,
                     special_flags=pygame.BLEND_RGB_ADD)
        eye = pygame.transform.scale(lit, (size, size))
        eye.set_colorkey((0, 0, 0))
        surface.blit(eye, corner)
        return True


class Framebuffer:
    """The screen memory the Pi's text console uses. If boot messages can be
    seen on the display, this works: no desktop, OpenGL or DRM needed."""

    def __init__(self, device: str = "/dev/fb0",
                 info: str = "/sys/class/graphics/fb0"):
        import pygame

        def read(name):
            return Path(info, name).read_text().strip()
        width, height = map(int, read("virtual_size").split(","))
        bits, self.stride = int(read("bits_per_pixel")), int(read("stride"))
        masks = {16: (0xF800, 0x07E0, 0x001F, 0),
                 32: (0xFF0000, 0x00FF00, 0x0000FF, 0)}
        if bits not in masks:
            raise OSError(f"{device} has {bits} bits per pixel")
        self.native = pygame.Surface((width, height), 0, bits, masks[bits])
        self.canvas = pygame.Surface((width, height), 0, 32)
        self.row = width * bits // 8
        self.file = open(device, "r+b", buffering=0)

    def show(self) -> None:
        self.native.blit(self.canvas, (0, 0))
        data, pitch = self.native.get_buffer().raw, self.native.get_pitch()
        if pitch != self.stride:
            data = b"".join(
                data[y:y + self.row].ljust(self.stride, b"\0")
                for y in range(0, len(data), pitch))
        self.file.seek(0)
        self.file.write(data)


class Window:
    """A window on the PC; on a Pi without a framebuffer, the full screen."""

    def __init__(self, size: int | None):
        import pygame
        if size is None:
            os.environ.setdefault("SDL_VIDEODRIVER", "kmsdrm")
        # Only the display: initialising pygame's sound would grab the speaker.
        pygame.display.init()
        self.canvas = (pygame.display.set_mode((size, size)) if size else
                       pygame.display.set_mode((0, 0), pygame.FULLSCREEN))
        if size is None:
            pygame.mouse.set_visible(False)

    def show(self) -> None:
        import pygame
        pygame.display.flip()


def open_screen(window: int | None):
    if window is None:
        try:
            screen = Framebuffer()
            print("display: framebuffer", screen.canvas.get_size(),
                  file=sys.stderr, flush=True)
            return screen
        except OSError as e:
            print(f"display: no framebuffer ({e}); trying DRM",
                  file=sys.stderr, flush=True)
    return Window(window)


def run(pipe, fps: int = FPS, window: int | None = None) -> None:
    """The display process. `pipe` delivers (state, level); its other end
    closing means the client is gone."""
    import pygame
    screen = open_screen(window)
    clock, face = pygame.time.Clock(), Face()
    state, level = "disconnected", 0.0
    start = shown = time.monotonic()
    while True:
        dt = clock.tick(fps) / 1000
        try:
            while pipe.poll():
                state, level = pipe.recv()
        except (EOFError, OSError):
            return
        if window and any(e.type == pygame.QUIT for e in pygame.event.get()):
            return
        now = time.monotonic()
        face.step(state, level, now - start, dt)
        # Once a second in any case, to wipe away stray console text.
        if now - shown > 1:
            face.drawn = None
        if face.draw(screen.canvas, state, now - start):
            screen.show()
            shown = now


def preview(path: str, size: int = 240) -> None:
    import pygame
    pygame.font.init()
    font, moments, margin = pygame.font.Font(None, 28), 5, 150
    sheet = pygame.Surface((margin + size * moments, size * len(POSES)))
    sheet.fill((40, 42, 48))
    # Show what the round panel shows.
    mask = pygame.Surface((size, size), pygame.SRCALPHA)
    mask.fill((40, 42, 48, 255))
    pygame.draw.circle(mask, (0, 0, 0, 0), (size // 2, size // 2),
                       size // 2 - 4)
    for y, state in enumerate(POSES):
        label = font.render(state, True, (220, 220, 220))
        sheet.blit(label, (12, y * size + size // 2 - 10))
        face, canvas, x = Face(seed=4), pygame.Surface((size, size)), 0
        for n in range(1, 12 * moments + 1):
            t = 1.2 + n / FPS
            level = (abs(math.sin(t * 7))
                     if state in ("listening", "speaking") else 0.0)
            face.step(state, level, t, 1 / FPS)
            if n % 12 == 0:
                face.drawn = None  # every moment needs its picture
                face.draw(canvas, state, t)
                canvas.blit(mask, (0, 0))
                sheet.blit(canvas, (margin + x * size, y * size))
                x += 1
    pygame.image.save(sheet, path)


class _Demo:
    """Stands in for the pipe: every state for three seconds."""

    def __init__(self):
        self.start, self.fresh = time.monotonic(), True

    def poll(self) -> bool:
        self.fresh = not self.fresh
        return not self.fresh

    def recv(self):
        t = time.monotonic() - self.start
        state = list(POSES)[int(t / 3) % len(POSES)]
        level = abs(math.sin(t * 7) * math.sin(t * 2.3))
        return state, level if state in ("listening", "speaking") else 0.0


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--preview", metavar="PNG")
    p.add_argument("--demo", action="store_true")
    a = p.parse_args()
    if a.preview:
        preview(a.preview)
    elif a.demo:
        run(_Demo(), window=480)
    else:
        p.print_help()
