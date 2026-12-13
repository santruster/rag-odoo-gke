"""Test doubles: a fake Ollama (httpx.MockTransport) and an in-memory store."""

from __future__ import annotations

import dataclasses
import json

import httpx
import numpy as np

from rag_service.config import load_settings
from rag_service.index import VectorIndex
from rag_service.ollama import OllamaRouter
from rag_service.pipeline import LoadedVersion
from rag_service.textutil import Chunk
from rag_service.versions import build_config

REPLICAS = ["http://r1:8080", "http://r2:8080"]


def settings(**overrides):
    base = dataclasses.replace(load_settings(), ollama_urls=list(REPLICAS), database_url="")
    return dataclasses.replace(base, **overrides)


class FakeOllama:
    """busy: replicas whose gate answers 503 to /api/chat. Embeddings: one-hot on dim 0."""

    def __init__(self, busy=(), answer="Respuesta [1]", embedding=(1.0, 0.0)):
        self.busy = set(busy)
        self.answer = answer
        self.embedding = list(embedding)
        self.chat_calls: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        replica = f"{request.url.scheme}://{request.url.host}:{request.url.port}"
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": []})
        if request.url.path == "/api/embed":
            n = len(json.loads(request.content)["input"])
            return httpx.Response(200, json={"embeddings": [self.embedding] * n})
        self.chat_calls.append(replica)
        if replica in self.busy:
            return httpx.Response(503, json={"error": "ollama replica busy"}, headers={"Retry-After": "30"})
        return httpx.Response(200, json={
            "message": {"content": self.answer}, "prompt_eval_count": 100, "eval_count": 20,
            "eval_duration": int(1e9), "load_duration": 0,
        })

    def router(self, **overrides) -> OllamaRouter:
        client = httpx.AsyncClient(transport=httpx.MockTransport(self.handler))
        return OllamaRouter(settings(**overrides), client=client)


def rag_version(version_id="v20261213_100000", name="rag-v1") -> LoadedVersion:
    chunks = [
        Chunk(0, "applications/sales/a.html", "Anticipos", "Crear factura", "crear", "texto anticipo"),
        Chunk(1, "applications/sales/b.html", "Proforma", "", "", "texto proforma"),
    ]
    vectors = np.array([[1.0, 0.0], [0.0, 1.0]], dtype=np.float32)
    return LoadedVersion(version_id, name, build_config(name, "qwen2.5:3b", "bge-m3"), VectorIndex(chunks, vectors))


class FakeStore:
    def __init__(self, versions: dict[str, LoadedVersion] | None = None, active: str | None = None):
        self.versions = versions or {}
        self.active = active
        self.logged: list[tuple] = []

    def _row(self, version_id: str) -> dict:
        v = self.versions[version_id]
        return {"id": v.id, "name": v.name, "artifact_uri": f"mem://{v.id}", "is_active": v.id == self.active,
                "created_at": None, "metrics": {}, "decision": {}}

    async def active_version(self):
        return None if self.active is None else self._row(self.active)

    async def get_version(self, id_or_name):
        for vid, v in self.versions.items():
            if id_or_name in (vid, v.name):
                return self._row(vid)
        return None

    async def list_versions(self):
        return [self._row(vid) for vid in self.versions]

    async def set_active(self, version_id):
        self.active = version_id
        return True

    async def log_request(self, *args):
        self.logged.append(args)
