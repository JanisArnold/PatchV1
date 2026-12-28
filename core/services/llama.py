"""llama-server client.

The prompt is rendered once by the server's own chat template
(/apply-template) and then sent as raw text to /completion. That gives
byte-exact control of the prefix, which is what the prompt cache keys on, and
lets the same text be sent with n_predict 0 to warm the cache.
"""
from __future__ import annotations

import json
from contextlib import aclosing
from dataclasses import dataclass
from typing import AsyncIterator

import aiohttp


class LlamaError(RuntimeError):
    pass


@dataclass
class Timings:
    """From the final streamed chunk. prompt_n is the number of prompt tokens
    actually evaluated, not served from cache: the early warning that the
    prefix broke."""
    prompt_n: int | None = None
    prompt_ms: float | None = None
    predicted_n: int | None = None
    predicted_ms: float | None = None
    # Prompt tokens served from the cache; with prompt_n, the true context size.
    cache_n: int | None = None
    # The reply hit n_predict, so it probably ends mid-sentence.
    truncated: bool = False


class Llama:
    def __init__(self, url: str, slot: int = 0, temperature: float = 0.7):
        self.url = url.rstrip("/")
        self.slot = slot
        self.temperature = temperature
        self._session: aiohttp.ClientSession | None = None
        self._slots: int | None = None

    async def _http(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            # A new connection per request. llama-server closes idle ones after
            # a few seconds, and reusing one at that moment fails the turn
            # with "Server disconnected". On a LAN a connection costs nothing.
            self._session = aiohttp.ClientSession(
                connector=aiohttp.TCPConnector(force_close=True),
                timeout=aiohttp.ClientTimeout(total=None, sock_connect=5))
        return self._session

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()

    async def _post(self, path: str, body: dict) -> dict:
        http = await self._http()
        try:
            async with http.post(self.url + path, json=body) as r:
                if r.status != 200:
                    raise LlamaError(f"{path}: HTTP {r.status}: "
                                     f"{(await r.text())[:200]}")
                return await r.json()
        except aiohttp.ClientError as e:
            raise LlamaError(f"{path}: {type(e).__name__}: {e}") from e

    async def healthy(self) -> bool:
        http = await self._http()
        try:
            async with http.get(self.url + "/health") as r:
                return r.status == 200
        except aiohttp.ClientError:
            return False

    async def render(self, messages: list[dict]) -> str:
        r = await self._post("/apply-template", {
            "messages": messages,
            # Gemma 4 and Qwen3.5 can think before answering; PATCH cannot
            # afford it. Templates without the switch ignore it.
            "chat_template_kwargs": {"enable_thinking": False},
        })
        return r["prompt"]

    async def render_prefix(self, messages: list[dict]) -> str:
        """The text every next turn's prompt will start with: render one with
        a placeholder message and cut there. Rendering `messages` alone is not
        the same, because templates treat a trailing assistant message as
        unfinished and format it differently."""
        mark = "PATCH-NEXT-MESSAGE"
        text = await self.render([*messages, {"role": "user", "content": mark}])
        return text[:text.rindex(mark)]

    async def render_partial(self, messages: list[dict]) -> str:
        """Render an unfinished user message, cut where more will follow."""
        said = messages[-1]["content"]
        text = await self.render(messages)
        return text[:text.rindex(said) + len(said)]

    async def background_slot(self) -> int:
        """The slot for background jobs: the one after the conversation's.
        A server started with --parallel 1 (the Phase 0 compose file) has no
        such slot, and would queue a request for it forever. There the job
        has to share slot 0; the cache is warmed again afterwards."""
        if self._slots is None:
            http = await self._http()
            try:
                async with http.get(self.url + "/props") as r:
                    self._slots = int((await r.json()).get("total_slots", 1))
            except (aiohttp.ClientError, ValueError) as e:
                raise LlamaError(f"/props: {type(e).__name__}: {e}") from e
        return self.slot + 1 if self._slots > self.slot + 1 else self.slot

    async def complete(self, prompt: str, n_predict: int) -> str:
        """A whole completion on the background slot, at low temperature.
        Streamed even though nobody reads it live, because cancelling a
        stream is what makes the server stop."""
        slot = await self.background_slot()
        out = []
        async with aclosing(self.stream(prompt, n_predict, Timings(),
                                        slot=slot, temperature=0.2)) as s:
            async for piece in s:
                out.append(piece)
        return "".join(out).strip()

    async def warm(self, prompt: str) -> Timings:
        """Evaluate a prompt into the slot without generating anything."""
        r = await self._post("/completion", self._body(prompt, 0, False))
        return _timings(r.get("timings", {}))

    async def stream(self, prompt: str, n_predict: int,
                     timings: Timings, slot: int | None = None,
                     temperature: float | None = None) -> AsyncIterator[str]:
        """Yield generated text pieces. Fills `timings` at the end. Closing
        the generator early (cancel, time cap) closes the connection, which
        stops generation on the server."""
        http = await self._http()
        body = self._body(prompt, n_predict, True)
        if slot is not None:
            body["id_slot"] = slot
        if temperature is not None:
            body["temperature"] = temperature
        try:
            async with http.post(self.url + "/completion", json=body) as r:
                if r.status != 200:
                    raise LlamaError(f"/completion: HTTP {r.status}: "
                                     f"{(await r.text())[:200]}")
                async for line in r.content:
                    line = line.strip()
                    if not line.startswith(b"data:"):
                        continue
                    chunk = json.loads(line[5:])
                    if chunk.get("content"):
                        yield chunk["content"]
                    if chunk.get("stop"):
                        t = _timings(chunk.get("timings", {}))
                        t.truncated = chunk.get("stop_type") == "limit"
                        timings.__dict__.update(t.__dict__)
                        return
                    if "error" in chunk:
                        raise LlamaError(f"/completion: {chunk['error']}")
                # Without its final chunk the reply was cut off, for example
                # because the container was stopped.
                raise LlamaError("/completion: stream ended early")
        except aiohttp.ClientError as e:
            raise LlamaError(f"/completion: {type(e).__name__}: {e}") from e

    def _body(self, prompt: str, n_predict: int, stream: bool) -> dict:
        return {
            "prompt": prompt,
            "n_predict": n_predict,
            "stream": stream,
            "cache_prompt": True,
            "id_slot": self.slot,
            "temperature": self.temperature,
            "top_p": 0.9,
        }


def _timings(t: dict) -> Timings:
    return Timings(t.get("prompt_n"), t.get("prompt_ms"),
                   t.get("predicted_n"), t.get("predicted_ms"),
                   t.get("cache_n"))
