"""Work PATCH does when nobody is talking to it.

A job starts only after a quiet spell and is aborted the moment the user
speaks: cancelling it closes the HTTP stream, which stops llama-server. It is
retried at the next quiet spell, and because its slot keeps what was already
evaluated, a retry does not start from zero.
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import date
from pathlib import Path
from typing import Callable

from core.memory.distill import Distilled, build_messages, parse
from core.prompt import Conversation
from core.services.llama import Llama

log = logging.getLogger("patch.background")

RETRY_S = 60
MAX_ATTEMPTS = 3
KEEP_BACKUPS = 14


class Background:
    def __init__(self, conv: Conversation, llama: Llama,
                 on_prefix_change: Callable[[], None],
                 idle_s: float = 20.0, backup_dir: Path | None = None):
        self.conv, self.llama = conv, llama
        self.on_prefix_change = on_prefix_change
        self.idle_s, self.backup_dir = idle_s, backup_dir
        self.status = "idle"
        self._quiet = asyncio.Event()
        self._quiet.set()
        self._spoke = asyncio.Event()
        self._job: asyncio.Task | None = None
        self._attempts = 0

    # --- called by the session --------------------------------------------

    def busy(self) -> None:
        self._quiet.clear()
        self._spoke.set()
        if self._job:
            self._job.cancel()

    def idle(self) -> None:
        self._quiet.set()

    # --- the loop ---------------------------------------------------------

    async def run(self) -> None:
        try:
            while True:
                await self._quiet.wait()
                self._spoke.clear()
                if await self._interrupted(self.idle_s):
                    continue
                self._job = asyncio.create_task(self._work())
                # wait() neither raises the job's exception nor confuses the
                # job being cancelled with this loop being cancelled.
                await asyncio.wait({self._job})
                job, self._job = self._job, None
                self.status = "idle"
                if job.cancelled():
                    log.info("background job interrupted; will retry")
                elif job.exception():
                    log.warning("background job failed: %r", job.exception())
                    await self._interrupted(RETRY_S)
                elif not job.result():
                    # Nothing to do until someone talks, except to notice
                    # that a new day needs a backup.
                    await self._interrupted(3600)
        finally:
            if self._job:
                self._job.cancel()

    async def _interrupted(self, seconds: float) -> bool:
        """Sleep, but return True at once if the user speaks."""
        try:
            await asyncio.wait_for(self._spoke.wait(), seconds)
            return True
        except asyncio.TimeoutError:
            return False

    async def _work(self) -> bool:
        """Do one job. False if there was none."""
        self._backup()
        batch = self.conv.pending()
        if not batch:
            return False
        self.status = "distilling"
        started = time.perf_counter()
        store = self.conv.store
        known = store.facts(40)
        prompt = await self.llama.render(
            build_messages(batch, store.summary(), known))
        text = await self.llama.complete(prompt, 400)
        result = parse(text)
        if not result.summary:
            self._attempts += 1
            if self._attempts < MAX_ATTEMPTS:
                raise ValueError(f"no summary in the answer: {text[:200]!r}")
            # Do not let one odd passage block memory for good. The old
            # summary stands and the exchanges stay searchable.
            log.warning("giving up on summarising exchanges %d-%d",
                        batch[0].id, batch[-1].id)
            result = Distilled()
        self._attempts = 0
        self.conv.apply(batch[-1].id, result)
        log.info("distilled %d exchanges in %.1f s: %d facts",
                 len(batch), time.perf_counter() - started,
                 len(result.facts))
        self.on_prefix_change()
        return True

    def _backup(self) -> None:
        """One copy of the database per day. It is the only thing in the
        project that cannot be downloaded or rebuilt."""
        if self.backup_dir is None:
            return
        dest = self.backup_dir / f"memory-{date.today():%Y-%m-%d}.db"
        if dest.exists():
            return
        try:
            self.conv.store.backup(dest)
            for old in sorted(self.backup_dir.glob("memory-*.db"))[:-KEEP_BACKUPS]:
                old.unlink()
            log.info("memory backed up to %s", dest)
        except Exception as e:
            log.warning("backup failed: %s", e)
