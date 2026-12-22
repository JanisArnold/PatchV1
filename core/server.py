"""WebSocket server, connection lifecycle, auth, and cache warming.

One client at a time: a new connection replaces the old one, so a Pi that
reconnects after a network drop never finds itself locked out by its own
half-dead socket. The conversation outlives connections.
"""
from __future__ import annotations

import asyncio
import hmac
import json
import logging

from aiohttp import WSMsgType, web

from core.config import Config
from core.prompt import Conversation
from core.protocol import IDLE, msg
from core.session import Session
from core.turn import Services

log = logging.getLogger("patch.server")

HELLO_TIMEOUT_S = 5
# ping/pong lets the client notice a vanished server within seconds; the
# server uses the same heartbeat to drop a vanished client.
HEARTBEAT_S = 5


class Server:
    def __init__(self, cfg: Config, conv: Conversation, svc: Services):
        self.cfg, self.conv, self.svc = cfg, conv, svc
        self.session: Session | None = None
        self._warm_task: asyncio.Task | None = None
        svc.on_prefix_change = self.schedule_warm

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/ws", self.handle_ws)
        app.router.add_get("/health", self.handle_health)
        app.on_startup.append(self._on_startup)
        app.on_cleanup.append(self._on_cleanup)
        return app

    async def handle_health(self, _request) -> web.Response:
        ok = await self.svc.llama.healthy()
        return web.json_response({"ok": ok, "llama": ok},
                                 status=200 if ok else 503)

    async def handle_ws(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=HEARTBEAT_S, max_msg_size=1 << 20)
        await ws.prepare(request)
        peer = request.remote

        if not await self._hello(ws):
            await ws.close(code=4001, message=b"hello required")
            return ws

        if self.session is not None:
            log.info("new client %s replaces the previous one", peer)
            old = self.session
            await old.abort()
            await old.ws.close(code=4000, message=b"replaced")
        session = self.session = Session(ws, self.conv, self.svc)
        log.info("client %s connected", peer)
        await session.set_state(IDLE)

        try:
            async for m in ws:
                if m.type == WSMsgType.TEXT:
                    await session.on_text(m.data)
                elif m.type == WSMsgType.BINARY:
                    session.on_audio(m.data)
                elif m.type == WSMsgType.ERROR:
                    log.warning("socket error: %s", ws.exception())
        finally:
            await session.abort()
            if self.session is session:
                self.session = None
            log.info("client %s disconnected", peer)
        return ws

    async def _hello(self, ws: web.WebSocketResponse) -> bool:
        try:
            m = await ws.receive(timeout=HELLO_TIMEOUT_S)
            hello = json.loads(m.data) if m.type == WSMsgType.TEXT else {}
        except (asyncio.TimeoutError, ValueError):
            return False
        if hello.get("t") != "hello":
            return False
        if self.cfg.token and not hmac.compare_digest(
                str(hello.get("token", "")), self.cfg.token):
            log.warning("client rejected: wrong token")
            return False
        await ws.send_str(msg("welcome", version=1))
        return True

    # --- cache warming ----------------------------------------------------

    def schedule_warm(self) -> None:
        if self._warm_task is None or self._warm_task.done():
            self._warm_task = asyncio.create_task(self._warm())

    async def _warm(self) -> None:
        """Put the stable prefix into slot 0 before anyone needs it, so a
        user turn only ever pays for the user's own message."""
        for attempt in range(60):
            if await self.svc.llama.healthy():
                break
            if attempt == 0:
                log.info("waiting for llama at %s", self.cfg.llama_url)
            await asyncio.sleep(5)
        else:
            log.warning("llama never became healthy; skipping cache warm")
            return
        try:
            prompt = await self.svc.llama.render(
                self.conv.messages(), add_generation_prompt=False)
            t = await self.svc.llama.warm(prompt)
            log.info("cache warmed: %s prompt tokens evaluated in %s ms",
                     t.prompt_n, round(t.prompt_ms or 0))
        except Exception as e:
            log.warning("cache warm failed: %s", e)

    async def _on_startup(self, _app) -> None:
        # The first call into each speech engine is several times slower
        # than the rest (measured on the PC: Piper 215 ms vs 85 ms), so pay
        # it now rather than on the first turn.
        try:
            await self.svc.tts.synthesize("Hello there.")
            await self.svc.stt.transcribe(b"\0\0" * 16000)
        except Exception as e:
            log.warning("speech warm-up failed: %s", e)
        self.schedule_warm()

    async def _on_cleanup(self, _app) -> None:
        if self._warm_task:
            self._warm_task.cancel()
        await self.svc.llama.close()
