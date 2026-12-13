"""rag-api: question answering over the Odoo 18 docs (es_419) with a versioned RAG configuration.

Endpoints
  POST /ask              {"question": "...", "version": optional id or name} -> answer + citations
  GET  /healthz          readiness: 200 only with an active version loaded AND one Ollama replica reachable
  GET  /livez            liveness: 200 while the process is up (CI smoke test, k8s liveness probe)
  GET  /metrics          Prometheus
  GET  /versions         registered versions with their metrics
  PUT  /versions/active  {"version": "<id or name>"} -> switch the active version
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Response
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, Field

from .config import Settings, load_settings
from .metrics import (
    ACTIVE_VERSION, ASK_ABSTENTIONS, ASK_INFLIGHT, ASK_LATENCY, ASK_REQUESTS, DB_WRITE_ERRORS,
    RETRIEVAL_TOP_SCORE,
)
from .ollama import BackendError, BackendsUnavailable, OllamaRouter
from .pipeline import Answer, LoadedVersion, answer_question

log = logging.getLogger("rag_api")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")


# --- schemas -------------------------------------------------------------------------
class AskRequest(BaseModel):
    question: str = Field(min_length=3, max_length=1000)
    version: str | None = Field(default=None, description="Version id (vYYYYMMDD_HHMMSS) or name; default: active")


class Source(BaseModel):
    n: int
    title: str
    url: str
    score: float
    cited: bool


class AskResponse(BaseModel):
    answer: str
    abstained: bool
    abstain_reason: str
    sources: list[Source]
    top_score: float | None
    version: dict
    latency_ms: int
    tokens: dict
    replica: str


class ActivateRequest(BaseModel):
    version: str = Field(min_length=1)


# --- active version handling -----------------------------------------------------------
class VersionManager:
    """Keeps the active version in memory; every API replica polls the database,
    so a PUT /versions/active on one replica reaches the others within the poll period."""

    def __init__(self, store, poll_seconds: float):
        self.store = store
        self.poll_seconds = poll_seconds
        self.active: LoadedVersion | None = None
        self.cache: dict[str, LoadedVersion] = {}

    async def load(self, row: dict) -> LoadedVersion:
        cached = self.cache.get(row["id"])
        if cached is not None:
            return cached
        loaded = await asyncio.to_thread(LoadedVersion.load, row["id"], row["name"], row["artifact_uri"])
        self.cache[row["id"]] = loaded
        log.info("loaded version %s (%s) from %s", row["id"], row["name"], row["artifact_uri"])
        return loaded

    async def refresh(self) -> None:
        row = await self.store.active_version()
        if row is None:
            return
        if self.active is not None and self.active.id == row["id"]:
            return
        previous = self.active
        self.active = await self.load(row)
        if previous is not None:
            ACTIVE_VERSION.labels(version=previous.id, name=previous.name).set(0)
        ACTIVE_VERSION.labels(version=self.active.id, name=self.active.name).set(1)

    async def resolve(self, id_or_name: str | None) -> LoadedVersion | None:
        if id_or_name is None:
            return self.active
        row = await self.store.get_version(id_or_name)
        if row is None:
            return None
        return await self.load(row)

    async def poll_forever(self) -> None:
        while True:
            await asyncio.sleep(self.poll_seconds)
            try:
                await self.refresh()
            except Exception:  # keep serving the version already loaded
                log.exception("active version refresh failed")


# --- helpers ---------------------------------------------------------------------------
def source_url(docs_base: str, rel: str, anchor: str) -> str:
    url = f"{docs_base.rstrip('/')}/{rel}"
    if not anchor:
        return url
    return f"{url}#{anchor}"


def to_response(answer: Answer, docs_base: str) -> AskResponse:
    sources = [
        Source(n=h.rank, title=h.chunk.header, url=source_url(docs_base, h.chunk.rel, h.chunk.anchor),
               score=round(h.score, 4), cited=h.rank in answer.citations)
        for h in answer.hits
    ]
    return AskResponse(
        answer=answer.answer,
        abstained=answer.abstained,
        abstain_reason=answer.abstain_reason,
        sources=sources,
        top_score=None if answer.top_score is None else round(answer.top_score, 4),
        version={"id": answer.version_id, "name": answer.version_name},
        latency_ms=int(answer.latency_s * 1000),
        tokens={"prompt": answer.prompt_tokens, "completion": answer.completion_tokens},
        replica=answer.replica,
    )


def unavailable(detail: str, retry_after: int) -> JSONResponse:
    return JSONResponse(status_code=503, content={"detail": detail}, headers={"Retry-After": str(retry_after)})


def version_summary(row: dict) -> dict:
    return {
        "id": row["id"],
        "name": row["name"],
        "created_at": row["created_at"].isoformat() if row.get("created_at") else None,
        "is_active": row["is_active"],
        "artifact_uri": row["artifact_uri"],
        "metrics": row.get("metrics") or {},
        "decision": row.get("decision") or {},
    }


# --- app factory -------------------------------------------------------------------------
def create_app(settings: Settings | None = None, store=None, router: OllamaRouter | None = None) -> FastAPI:
    settings = settings or load_settings()
    background: set[asyncio.Task] = set()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        nonlocal store, router
        if store is None:
            if not settings.database_url:
                raise RuntimeError("DATABASE_URL is required")
            from .store import Store

            store = Store(settings.database_url)
            await store.open()
        router = router or OllamaRouter(settings)
        app.state.store, app.state.router = store, router
        app.state.versions = VersionManager(store, settings.active_version_poll_seconds)
        try:
            await app.state.versions.refresh()
        except Exception:
            log.exception("initial version load failed: /healthz stays 503 until it works")
        poller = asyncio.create_task(app.state.versions.poll_forever())
        yield
        poller.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await poller
        await router.close()
        if hasattr(store, "close"):
            await store.close()

    app = FastAPI(title="rag-api", version="1.0.0", lifespan=lifespan)

    def log_in_background(answer: Answer | None, question: str, status: str, latency_s: float,
                          version_id: str | None) -> None:
        async def write() -> None:
            try:
                await app.state.store.log_request(answer, question, status, latency_s, version_id)
            except Exception:
                DB_WRITE_ERRORS.inc()
                log.exception("could not log request")

        task = asyncio.create_task(write())
        background.add(task)
        task.add_done_callback(background.discard)

    @app.get("/livez")
    async def livez() -> dict:
        return {"status": "alive"}

    @app.get("/healthz")
    async def healthz() -> JSONResponse:
        active = app.state.versions.active
        if active is None:
            return JSONResponse(status_code=503, content={"status": "no active version loaded"})
        if not await app.state.router.reachable():
            return JSONResponse(status_code=503, content={"status": "no Ollama replica reachable"})
        return JSONResponse(content={"status": "ok", "version": active.id, "name": active.name})

    @app.get("/metrics")
    async def metrics() -> Response:
        return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @app.get("/versions")
    async def list_versions() -> list[dict]:
        return [version_summary(row) for row in await app.state.store.list_versions()]

    @app.put("/versions/active")
    async def activate(req: ActivateRequest) -> dict:
        row = await app.state.store.get_version(req.version)
        if row is None:
            raise HTTPException(status_code=404, detail=f"version '{req.version}' not found")
        await app.state.store.set_active(row["id"])
        await app.state.versions.refresh()
        return {"active": row["id"], "name": row["name"]}

    @app.post("/ask", response_model=AskResponse)
    async def ask(req: AskRequest):
        started = time.perf_counter()
        version = await app.state.versions.resolve(req.version)
        if version is None and req.version is not None:
            raise HTTPException(status_code=404, detail=f"version '{req.version}' not found")
        if version is None:
            ASK_REQUESTS.labels(version="none", status="unavailable").inc()
            return unavailable("no active version loaded yet", settings.retry_after_seconds)

        ASK_INFLIGHT.inc()
        try:
            answer = await answer_question(app.state.router, version, req.question)
        except BackendsUnavailable as exc:
            status = "busy" if exc.all_busy else "unavailable"
            ASK_REQUESTS.labels(version=version.id, status=status).inc()
            log_in_background(None, req.question, status, time.perf_counter() - started, version.id)
            return unavailable(str(exc), settings.retry_after_seconds)
        except BackendError as exc:
            ASK_REQUESTS.labels(version=version.id, status="error").inc()
            log_in_background(None, req.question, "error", time.perf_counter() - started, version.id)
            return JSONResponse(status_code=502, content={"detail": str(exc)})
        finally:
            ASK_INFLIGHT.dec()

        ASK_REQUESTS.labels(version=version.id, status="ok").inc()
        ASK_LATENCY.labels(version=version.id).observe(answer.latency_s)
        if answer.top_score is not None:
            RETRIEVAL_TOP_SCORE.labels(version=version.id).observe(answer.top_score)
        if answer.abstained:
            ASK_ABSTENTIONS.labels(version=version.id, reason=answer.abstain_reason).inc()
        log_in_background(answer, req.question, "ok", answer.latency_s, version.id)
        return to_response(answer, settings.docs_base)

    return app


app = create_app()
