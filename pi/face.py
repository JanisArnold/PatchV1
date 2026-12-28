"""The face on the round display.

Runs as its own process, so a slow frame can never delay audio. It is told the
state and a loudness and works out everything else, including blinking, itself.

    python -m pi.face --preview faces.png     all states side by side
    python -m pi.face --demo                  cycle through them in a window

Everything is measured in units of the display's radius from its centre, so
any resolution works, and nothing important is drawn outside a circle of
0.8: the panel's corners do not exist.
"""
from __future__ import annotations

import argparse
import math
import os
import random
import time
from dataclasses import dataclass, replace

FPS = 30
BACKGROUND = (6, 8, 14)
CALM, WARM, GREY = (150, 225, 255), (255, 176, 84), (92, 102, 122)
MINT, VIOLET = (140, 255, 205), (190, 170, 255)


@dataclass
class Pose:
    """Everything a state decides. Poses are blended, never switched."""
    colour: tuple = CALM
    eye_w: float = 0.24
    eye_h: float = 0.42
    eye_y: float = -0.10
    look_x: float = 0.0
    look_y: float = 0.0
    mouth_w: float = 0.22
    mouth_h: float = 0.045
    ring: float = 0.0      # brightness of the rim
    dots: float = 0.0      # brightness of the three thinking dots


POSES = {
    "idle": Pose(),
    "listening": Pose(colour=MINT, eye_w=0.27, eye_h=0.50, mouth_w=0.12,
                      ring=1.0),
    "thinking": Pose(colour=VIOLET, eye_h=0.34, look_y=-0.08, mouth_w=0.0,
                     mouth_h=0.0, dots=1.0),
    "speaking": Pose(eye_h=0.38, mouth_w=0.30, mouth_h=0.06),
    "error": Pose(colour=WARM, eye_w=0.26, eye_h=0.14, mouth_w=0.30,
                  ring=0.5),
    # Asleep: the NAS is not there.
    "disconnected": Pose(colour=GREY, eye_w=0.28, eye_h=0.045, eye_y=0.0,
                         mouth_w=0.10, mouth_h=0.035),
}


def _mix(a, b, k: float):
    if isinstance(a, tuple):
        return tuple(x + (y - x) * k for x, y in zip(a, b))
    return a + (b - a) * k


class Face:
    def __init__(self, seed: int | None = None):
        self.random = random.Random(seed)
        self.pose = replace(POSES["disconnected"])
        self.level = 0.0
        self.blink_at = 2.0
        self.glance_at = 4.0
        self.glance = 0.0

    def step(self, state: str, level: float, t: float, dt: float) -> None:
        target = replace(POSES.get(state, POSES["error"]))
        if state == "idle":
            if t > self.glance_at:
                self.glance = self.random.choice([-0.09, 0.0, 0.0, 0.09])
                self.glance_at = t + self.random.uniform(2, 6)
            target.look_x = self.glance
            target.look_y = 0.012 * math.sin(t * 1.3)
        elif state == "thinking":
            target.look_x = 0.10 * math.sin(t * 1.6)
        # Settles in about 100 ms: quick, but visibly a movement.
        k = 1 - math.exp(-dt / 0.06)
        self.pose = Pose(**{name: _mix(getattr(self.pose, name),
                                       getattr(target, name), k)
                            for name in vars(target)})
        self.level = _mix(self.level, level, 1 - math.exp(-dt / 0.04))

    def _blink(self, state: str, t: float) -> float:
        """1 with eyes open, towards 0 while they are shut."""
        if state in ("disconnected", "error"):
            return 1.0
        if t > self.blink_at + 0.16:
            self.blink_at = t + self.random.uniform(2.5, 6.5)
        phase = (t - self.blink_at) / 0.16
        return 1 - 0.92 * math.sin(math.pi * phase) if 0 < phase < 1 else 1.0

    def draw(self, surface, state: str, t: float) -> None:
        import pygame
        p, w, h = self.pose, *surface.get_size()
        r, cx, cy = min(w, h) / 2, w / 2, h / 2
        surface.fill(BACKGROUND)

        def pill(x, y, width, height, colour):
            rect = pygame.Rect(0, 0, max(1, round(width * r)),
                               max(1, round(height * r)))
            rect.center = round(cx + x * r), round(cy + y * r)
            pygame.draw.rect(surface, colour, rect,
                             border_radius=min(rect.size) // 2)

        def dim(amount):
            return _mix(BACKGROUND, p.colour, max(0.0, min(1.0, amount)))

        if p.ring > 0.02:
            thickness = 0.02 + 0.07 * self.level
            pygame.draw.circle(surface, dim(p.ring * (0.35 + 0.65 * self.level)),
                               (cx, cy), round(0.94 * r),
                               max(1, round(thickness * r)))
        eye_h = max(0.03, p.eye_h * self._blink(state, t))
        for side in (-1, 1):
            pill(side * 0.31 + p.look_x, p.eye_y + p.look_y, p.eye_w, eye_h,
                 p.colour)
        if p.mouth_w > 0.02:
            talk = self.level if state == "speaking" else 0.0
            pill(p.look_x * 0.5, 0.40, p.mouth_w * (1 - 0.25 * talk),
                 p.mouth_h + 0.22 * talk, p.colour)
        if p.dots > 0.02:
            for i in (-1, 0, 1):
                pulse = 0.5 + 0.5 * math.sin(t * 5 - i * 1.1)
                pill(i * 0.14, 0.42, 0.07, 0.07,
                     dim(p.dots * (0.25 + 0.75 * pulse)))


def run(pipe, fps: int = FPS, window: int | None = None) -> None:
    """The display process. `pipe` delivers (state, level); its other end
    closing means the client is gone."""
    import pygame
    if window is None:
        os.environ.setdefault("SDL_VIDEODRIVER", "kmsdrm")
    # Only the display: initialising pygame's sound would grab the speaker.
    pygame.display.init()
    if window:
        screen = pygame.display.set_mode((window, window))
    else:
        screen = pygame.display.set_mode((0, 0), pygame.FULLSCREEN)
        pygame.mouse.set_visible(False)
    # Drawn at twice the size and scaled down, which smooths the edges.
    w, h = screen.get_size()
    canvas = pygame.Surface((w * 2, h * 2)).convert()
    clock, face = pygame.time.Clock(), Face()
    state, level = "disconnected", 0.0
    start = time.monotonic()
    while True:
        dt = clock.tick(fps) / 1000
        try:
            while pipe.poll():
                state, level = pipe.recv()
        except (EOFError, OSError):
            return
        if any(e.type == pygame.QUIT for e in pygame.event.get()):
            return
        t = time.monotonic() - start
        face.step(state, level, t, dt)
        face.draw(canvas, state, t)
        pygame.transform.smoothscale(canvas, (w, h), screen)
        pygame.display.flip()


def preview(path: str, size: int = 300) -> None:
    import pygame
    pygame.font.init()
    font = pygame.font.Font(None, 28)
    sheet = pygame.Surface((size * 3, (size + 34) * 2))
    sheet.fill((40, 42, 48))
    for i, state in enumerate(POSES):
        face, canvas = Face(seed=1), pygame.Surface((size * 2, size * 2))
        level = 0.7 if state in ("listening", "speaking") else 0.0
        for n in range(40):
            face.step(state, level, n / FPS, 1 / FPS)
        face.draw(canvas, state, 1.3)
        small = pygame.transform.smoothscale(canvas, (size, size))
        # Show what the round panel shows.
        mask = pygame.Surface((size, size), pygame.SRCALPHA)
        mask.fill((40, 42, 48, 255))
        pygame.draw.circle(mask, (0, 0, 0, 0), (size // 2, size // 2),
                           size // 2)
        small.blit(mask, (0, 0))
        x, y = i % 3 * size, i // 3 * (size + 34)
        sheet.blit(small, (x, y))
        label = font.render(state, True, (220, 220, 220))
        sheet.blit(label, (x + (size - label.get_width()) // 2, y + size + 6))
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
