"""Ollama client that routes across replicas.

Admission control does NOT live here: each Ollama pod has an nginx sidecar with
`limit_conn 2` on /api/chat (1 running + 1 waiting) that answers 503 at once when
full. This router only:
  - discovers replicas (static OLLAMA_URLS, or the headless Service A records);
  - tries them in order of fewest chats in flight from THIS process;
  - on 503 (busy) or a refused connection, moves to the next replica;
  - raises BackendsUnavailable(all_busy=True) when every replica said 503,
    so the API can answer 503 + Retry-After.
A read timeout is NOT retried on another replica: the first one was already
generating, and a retry would double the load exactly when the system is saturated.
"""

from __future__ import annotations

import asyncio
import logging
import random
import socket
import time
from dataclasses import dataclass

import httpx
import numpy as np

from .config import Settings
from .metrics import OLLAMA_BUSY, OLLAMA_ERRORS, OLLAMA_INFLIGHT, OLLAMA_REPLICAS

log = logging.getLogger(__name__)
NS = 1e9


class BackendBusy(Exception):
    """One replica's gate answered 503."""


class BackendError(Exception):
    """Ollama answered with an unexpected error (or timed out)."""


class BackendsUnavailable(Exception):
    def __init__(self, message: str, all_busy: bool):
        super().__init__(message)
        self.all_busy = all_busy


@dataclass
class ChatReply:
    text: str
    replica: str
    wall_s: float
    load_s: float
    prompt_tokens: int
    completion_tokens: int
    completion_s: float


class OllamaRouter:
    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None):
        self.settings = settings
        self.client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(settings.chat_timeout_seconds, connect=5.0),
            limits=httpx.Limits(max_connections=100, max_keepalive_connections=20),
        )
        self.inflight: dict[str, int] = {}
        self._replicas: list[str] = list(settings.ollama_urls)
        self._resolved_at = 0.0

    async def close(self) -> None:
        await self.client.aclose()

    # --- discovery --------------------------------------------------------------
    async def replicas(self) -> list[str]:
        if self.settings.ollama_urls:
            return list(self.settings.ollama_urls)
        if time.monotonic() - self._resolved_at < self.settings.dns_refresh_seconds and self._replicas:
            return list(self._replicas)
        resolved = await self._resolve()
        self._resolved_at = time.monotonic()
        if resolved:
            self._replicas = resolved
        OLLAMA_REPLICAS.set(len(self._replicas))
        return list(self._replicas)

    async def _resolve(self) -> list[str]:
        host, port = self.settings.ollama_service, self.settings.ollama_port
        try:
            infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            log.warning("cannot resolve %s: %s (keeping %d known replicas)", host, exc, len(self._replicas))
            return []
        ips = sorted({info[4][0] for info in infos})
        return [f"http://{ip}:{port}" for ip in ips]

    def ordered(self, replicas: list[str]) -> list[str]:
        shuffled = random.sample(replicas, len(replicas))  # random tie-break between equally loaded replicas
        return sorted(shuffled, key=lambda url: self.inflight.get(url, 0))

    # --- calls --------------------------------------------------------------------
    async def chat(self, model: str, messages: list[dict], options: dict) -> ChatReply:
        replicas = await self.replicas()
        if not replicas:
            raise BackendsUnavailable("no Ollama replica is known", all_busy=False)
        payload = {"model": model, "messages": messages, "stream": False, "options": options, "keep_alive": -1}
        busy = 0
        for url in self.ordered(replicas):
            try:
                return await self._chat_one(url, payload)
            except BackendBusy:
                busy += 1
                OLLAMA_BUSY.labels(replica=url).inc()
            except httpx.ConnectError as exc:
                OLLAMA_ERRORS.labels(replica=url).inc()
                log.warning("replica %s unreachable: %s", url, exc)
        raise BackendsUnavailable(
            f"{busy}/{len(replicas)} replicas busy, the rest unreachable", all_busy=busy == len(replicas)
        )

    async def _chat_one(self, url: str, payload: dict) -> ChatReply:
        self.inflight[url] = self.inflight.get(url, 0) + 1
        OLLAMA_INFLIGHT.labels(replica=url).set(self.inflight[url])
        started = time.perf_counter()
        try:
            resp = await self.client.post(f"{url}/api/chat", json=payload)
        except httpx.ConnectError:
            raise
        except httpx.HTTPError as exc:
            OLLAMA_ERRORS.labels(replica=url).inc()
            raise BackendError(f"{url}: {type(exc).__name__}: {exc}") from exc
        finally:
            self.inflight[url] -= 1
            OLLAMA_INFLIGHT.labels(replica=url).set(self.inflight[url])
        if resp.status_code == 503:
            raise BackendBusy(url)
        if resp.status_code != 200:
            OLLAMA_ERRORS.labels(replica=url).inc()
            raise BackendError(f"{url}: HTTP {resp.status_code}: {resp.text[:200]}")
        body = resp.json()
        return ChatReply(
            text=body.get("message", {}).get("content", "").strip(),
            replica=url,
            wall_s=time.perf_counter() - started,
            load_s=body.get("load_duration", 0) / NS,
            prompt_tokens=body.get("prompt_eval_count", 0),
            completion_tokens=body.get("eval_count", 0),
            completion_s=body.get("eval_duration", 0) / NS,
        )

    async def embed(self, model: str, texts: list[str], batch_size: int = 16) -> np.ndarray:
        replicas = await self.replicas()
        if not replicas:
            raise BackendsUnavailable("no Ollama replica is known", all_busy=False)
        vectors: list[list[float]] = []
        for start in range(0, len(texts), batch_size):
            batch = texts[start : start + batch_size]
            vectors.extend(await self._embed_batch(replicas, model, batch))
        return np.asarray(vectors, dtype=np.float32)

    async def _embed_batch(self, replicas: list[str], model: str, batch: list[str]) -> list[list[float]]:
        payload = {"model": model, "input": batch, "keep_alive": -1}
        last_error: Exception | None = None
        for url in self.ordered(replicas):
            try:
                resp = await self.client.post(
                    f"{url}/api/embed", json=payload, timeout=self.settings.embed_timeout_seconds
                )
            except httpx.ConnectError as exc:
                OLLAMA_ERRORS.labels(replica=url).inc()
                last_error = exc
                continue
            except httpx.HTTPError as exc:
                OLLAMA_ERRORS.labels(replica=url).inc()
                raise BackendError(f"{url}: {type(exc).__name__}: {exc}") from exc
            if resp.status_code != 200:
                OLLAMA_ERRORS.labels(replica=url).inc()
                raise BackendError(f"{url}: HTTP {resp.status_code}: {resp.text[:200]}")
            return resp.json()["embeddings"]
        raise BackendsUnavailable(f"no replica answered /api/embed ({last_error})", all_busy=False)

    async def reachable(self) -> bool:
        """True if at least one replica answers /api/tags (cheap, not gated by nginx)."""
        for url in await self.replicas():
            try:
                resp = await self.client.get(f"{url}/api/tags", timeout=3.0)
            except httpx.HTTPError:
                continue
            if resp.status_code == 200:
                return True
        return False
