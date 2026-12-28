"""The web page: see what PATCH knows, correct it, and type to it.

It is served on the same port as the WebSocket and needs the same token. A
message typed here is answered in text and does not make the device speak. The
device has priority: talking to it interrupts an answer to the page.
"""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

from aiohttp import web

from core.turn import run_turn

PAGE = Path(__file__).parent / "index.html"
HEADERS = {
    # Everything is inline, and nothing may be loaded from or sent elsewhere.
    "Content-Security-Policy":
        "default-src 'none'; style-src 'unsafe-inline'; "
        "script-src 'unsafe-inline'; connect-src 'self'; img-src data:; "
        "frame-ancestors 'none'",
    "Cache-Control": "no-store",
}


class WebPage:
    def __init__(self, server):
        self.server = server
        self._turn: asyncio.Task | None = None

    def add_routes(self, app: web.Application) -> None:
        r = app.router
        r.add_get("/", self.page)
        r.add_get("/api/state", self.guard(self.state))
        r.add_post("/api/say", self.guard(self.say))
        r.add_post("/api/facts", self.guard(self.add_fact))
        r.add_delete(r"/api/facts/{id:\d+}", self.guard(self.delete_fact))
        r.add_delete(r"/api/reminders/{id:\d+}", self.guard(self.cancel))

    def interrupt(self) -> None:
        if self._turn:
            self._turn.cancel()

    def guard(self, handler):
        async def checked(request: web.Request) -> web.StreamResponse:
            given = request.headers.get("Authorization", "")
            if not self.server.token_ok(given.removeprefix("Bearer ")):
                raise web.HTTPUnauthorized(text="wrong token")
            # Browsers send a form or plain text across sites without asking,
            # but not JSON. This matters when no token is set.
            if request.method == "POST" \
                    and request.content_type != "application/json":
                raise web.HTTPUnsupportedMediaType()
            return await handler(request)
        return checked

    async def page(self, _request) -> web.Response:
        return web.Response(text=PAGE.read_text(encoding="utf-8"),
                            content_type="text/html", headers=HEADERS)

    async def state(self, _request) -> web.Response:
        s = self.server
        store = s.conv.store
        if s.session is None:
            device = "disconnected"
        else:
            device = s.session.state or "idle"
        return web.json_response({
            "device": device,
            "llama": await s.svc.llama.healthy(),
            "background": s.background.status,
            "summary": store.summary(),
            "facts": [{"id": f.id, "text": f.line(), "pinned": f.pinned}
                      for f in store.facts()],
            "reminders": [{"id": r.id, "kind": r.kind, "text": r.text,
                           "due": r.due_at} for r in store.reminders()],
            "now": time.time(),
            "turns": [{"ts": r.ts, "user": r.user, "reply": r.reply,
                       "outcome": r.outcome, "first_audio_ms": r.first_audio_ms,
                       "stt_ms": r.stt_ms, "prompt_n": r.prompt_n}
                      for r in reversed(s.svc.recent)],
        }, headers={"Cache-Control": "no-store"})

    async def say(self, request: web.Request) -> web.StreamResponse:
        """Answer in text, one sentence per line as they are ready."""
        text = await _text(request, 2000)
        s = self.server
        if (s.session and s.session.busy) or (
                self._turn and not self._turn.done()):
            raise web.HTTPConflict(text="PATCH is talking right now.")
        s.reminders.acknowledge()
        s.background.busy()
        response = web.StreamResponse(
            headers={"Content-Type": "text/plain; charset=utf-8"})

        async def send(data) -> None:
            m = json.loads(data)
            if m["t"] == "say":
                await response.write((m["text"] + "\n").encode())

        async def no_state(_state) -> None:
            pass

        async def turn() -> None:
            await run_turn(0, text, s.conv, s.svc, send, no_state, silent=True)

        # Set before the first await, so that two requests cannot both pass.
        self._turn = asyncio.create_task(turn())
        try:
            await response.prepare(request)
            await asyncio.wait({self._turn})
            if self._turn.cancelled():
                await response.write(b"(interrupted)\n")
            elif self._turn.exception():
                await response.write(b"(something went wrong; is llama up?)\n")
            await response.write_eof()
        finally:
            self._turn.cancel()
            if not (s.session and s.session.busy):
                s.background.idle()
        return response

    async def add_fact(self, request: web.Request) -> web.Response:
        self.server.conv.store.pin_fact("user", "note", await _text(request, 200))
        return self._facts_changed()

    async def delete_fact(self, request: web.Request) -> web.Response:
        self.server.conv.store.delete_fact(int(request.match_info["id"]))
        return self._facts_changed()

    def _facts_changed(self) -> web.Response:
        self.server.conv.refresh_system()
        self.server.schedule_warm()
        return web.json_response({})

    async def cancel(self, request: web.Request) -> web.Response:
        self.server.reminders.cancel(int(request.match_info["id"]))
        return web.json_response({})


async def _text(request: web.Request, limit: int) -> str:
    try:
        text = (await request.json())["text"]
    except (ValueError, KeyError, TypeError):
        raise web.HTTPBadRequest(text="expected {\"text\": ...}")
    text = " ".join(str(text).split())[:limit]
    if not text:
        raise web.HTTPBadRequest(text="empty")
    return text
