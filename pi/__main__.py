"""Run the Pi client: `python3 -m pi`. On the Pi, systemd does this with the
settings from /etc/patch/pi.env.

    PATCH_URL           ws://<NAS-IP>:8765/ws
    PATCH_TOKEN         the same as in docker/compose.yml
    PATCH_MIC           ALSA capture device, from `arecord -L`
    PATCH_SPEAKER       ALSA playback device, from `aplay -L`
    PATCH_BUTTON_PIN    BCM number of the button's GPIO; the button connects
                        it to ground. "enter" uses the Enter key instead,
                        "none" means there is no button
    PATCH_HANDS_FREE    0 closes the microphone except for the button
    PATCH_FACE          0 runs without a display
"""
from __future__ import annotations

import asyncio
import logging
import multiprocessing
import os
import subprocess
import sys
import threading

from pi.audio import Mic, Speaker
from pi.client import Client

log = logging.getLogger("patch")


def connect_button(pin: str, client: Client):
    if pin == "none":
        return None
    loop = asyncio.get_running_loop()
    if pin != "enter":
        from gpiozero import Button
        button = Button(int(pin), pull_up=True, bounce_time=0.03)
        # gpiozero calls these from a thread of its own.
        button.when_pressed = lambda: loop.call_soon_threadsafe(client.press)
        button.when_released = lambda: loop.call_soon_threadsafe(client.release)
        return button  # has to stay referenced to stay alive

    def toggle():
        (client.press if client.pressed_at is None else client.release)()

    def read():
        while sys.stdin.readline():
            loop.call_soon_threadsafe(toggle)
    thread = threading.Thread(target=read, daemon=True)
    thread.start()
    return thread


def power(how: str) -> None:
    """pi/install.sh allows the service exactly these two commands."""
    subprocess.run(["sudo", "-n", "/usr/bin/systemctl",
                    {"off": "poweroff", "restart": "reboot"}[how]],
                   check=True, timeout=20)


async def drive_face(client: Client) -> None:
    """Keep the face process told, and restart it if it dies."""
    from pi import face
    context = multiprocessing.get_context("spawn")
    retry_s = 2
    while True:
        theirs, ours = context.Pipe(duplex=False)
        proc = context.Process(target=face.run, args=(theirs,), daemon=True)
        proc.start()
        theirs.close()
        last = None
        try:
            while proc.is_alive():
                now = (client.state, round(client.level, 2))
                if now != last:
                    ours.send(now)
                    last = now
                await asyncio.sleep(1 / face.FPS)
        except OSError:
            pass
        finally:
            ours.close()
            proc.terminate()
        log.warning("the display stopped; trying again in %d s", retry_s)
        await asyncio.sleep(retry_s)
        # A Pi without a display should not start a process every 2 s.
        retry_s = min(retry_s * 2, 300)


async def main() -> None:
    env = os.environ.get
    url = env("PATCH_URL")
    if not url:
        sys.exit("PATCH_URL is not set, e.g. ws://192.168.1.20:8765/ws")
    mic = Mic(env("PATCH_MIC", "default"))
    client = Client(url, env("PATCH_TOKEN", ""), mic,
                    Speaker(env("PATCH_SPEAKER", "default")),
                    hands_free=env("PATCH_HANDS_FREE", "1") != "0",
                    power=power)
    button = connect_button(env("PATCH_BUTTON_PIN", "none"), client)  # noqa: F841
    jobs = [client.run(), mic.run()]
    if env("PATCH_FACE", "1") != "0":
        jobs.append(drive_face(client))
    await asyncio.gather(*jobs)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO,
                        format="%(name)s %(levelname)s %(message)s")
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
