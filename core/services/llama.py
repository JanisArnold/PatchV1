"""llama-server client.

The prompt is rendered once by the server's own chat template
(/apply-template) and then sent as raw text to /completion. That gives
byte-exact control of the prefix, which is what the prompt cache keys on, and
lets the same text be sent with n_predict 0 to warm the cache.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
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
    raw: dict = field(default_factory=dict)


class Llama:
    def __init__(self, url: str, slot: int = 0, temperature: float = 0.7):
        self.url = url.rstrip("/")
        self.slot = slot
        self.temperature = temperature
        self._session: aiohttp.ClientSession | None = None

    async def _http(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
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

    async def render(self, messages: list[dict],
                     add_generation_prompt: bool = True) -> str:
        r = await self._post("/apply-template", {
            "messages": messages,
            "add_generation_prompt": add_generation_prompt,
            # Gemma 4 and Qwen3.5 can think before answering; PATCH cannot
            # afford it. Templates without the switch ignore it.
            "chat_template_kwargs": {"enable_thinking": False},
        })
        return r["prompt"]

    async def warm(self, prompt: str) -> Timings:
        """Evaluate a prompt into the slot without generating anything."""
        r = await self._post("/completion", self._body(prompt, 0, False))
        return _timings(r.get("timings", {}))

    async def stream(self, prompt: str, n_predict: int,
                     timings: Timings) -> AsyncIterator[str]:
        """Yield generated text pieces. Fills `timings` at the end. Closing
        the generator early (cancel, time cap) closes the connection, which
        stops generation on the server."""
        http = await self._http()
        try:
            async with http.post(self.url + "/completion",
                                 json=self._body(prompt, n_predict, True)) as r:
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
                        timings.__dict__.update(t.__dict__)
                        return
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
                   t.get("predicted_n"), t.get("predicted_ms"), t)
