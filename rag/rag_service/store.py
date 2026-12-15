"""PostgreSQL access (psycopg 3, async pool, plain SQL)."""

from __future__ import annotations

import logging
import os
from importlib.resources import files

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from .pipeline import Answer

log = logging.getLogger(__name__)
VERSION_COLUMNS = "id, name, created_at, config, metrics, decision, artifact_uri, is_active, activated_at"


class Store:
    def __init__(self, dsn: str, min_size: int = 1, max_size: int = 5):
        self.pool = AsyncConnectionPool(
            dsn, min_size=min_size, max_size=max_size, open=False, kwargs={"row_factory": dict_row}
        )
        self.pod = os.environ.get("HOSTNAME", "")

    async def open(self) -> None:
        await self.pool.open(wait=True, timeout=30)
        await self.ensure_schema()

    async def close(self) -> None:
        await self.pool.close()

    async def ensure_schema(self) -> None:
        ddl = files("rag_service").joinpath("schema.sql").read_text(encoding="utf-8")
        async with self.pool.connection() as conn:
            await conn.execute(ddl)

    # --- versions -----------------------------------------------------------------
    async def active_version(self) -> dict | None:
        async with self.pool.connection() as conn:
            cur = await conn.execute(f"SELECT {VERSION_COLUMNS} FROM versions WHERE is_active")
            return await cur.fetchone()

    async def get_version(self, id_or_name: str) -> dict | None:
        """Exact id, or the newest version with that name (e.g. 'rag-v2')."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                f"SELECT {VERSION_COLUMNS} FROM versions WHERE id = %s OR name = %s "
                "ORDER BY (id = %s) DESC, created_at DESC LIMIT 1",
                (id_or_name, id_or_name, id_or_name),
            )
            return await cur.fetchone()

    async def list_versions(self) -> list[dict]:
        async with self.pool.connection() as conn:
            cur = await conn.execute(f"SELECT {VERSION_COLUMNS} FROM versions ORDER BY created_at")
            return await cur.fetchall()

    async def set_active(self, version_id: str) -> bool:
        async with self.pool.connection() as conn, conn.transaction():
            cur = await conn.execute("SELECT 1 FROM versions WHERE id = %s", (version_id,))
            if await cur.fetchone() is None:
                return False
            await conn.execute("UPDATE versions SET is_active = false WHERE is_active AND id <> %s", (version_id,))
            await conn.execute(
                "UPDATE versions SET is_active = true, activated_at = now() WHERE id = %s", (version_id,)
            )
            return True

    async def register_version(self, version_id: str, name: str, config: dict, metrics: dict, artifact_uri: str) -> None:
        async with self.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO versions (id, name, config, metrics, artifact_uri) VALUES (%s, %s, %s, %s, %s) "
                "ON CONFLICT (id) DO UPDATE SET config = EXCLUDED.config, metrics = EXCLUDED.metrics, "
                "artifact_uri = EXCLUDED.artifact_uri",
                (version_id, name, Jsonb(config), Jsonb(metrics), artifact_uri),
            )

    async def update_version_results(self, version_id: str, metrics: dict, decision: dict) -> None:
        async with self.pool.connection() as conn:
            await conn.execute(
                "UPDATE versions SET metrics = %s, decision = %s WHERE id = %s",
                (Jsonb(metrics), Jsonb(decision), version_id),
            )

    async def add_evaluations(self, version_id: str, rows: list[dict]) -> None:
        async with self.pool.connection() as conn, conn.cursor() as cur:
            await cur.executemany(
                "INSERT INTO evaluations (version_id, run, question_id, question_type, answer, answer_sha256, "
                "abstained, abstain_reason, top_score, latency_ms) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
                [
                    (version_id, r["run"], r["id"], r["tipo"], r["respuesta"], r["answer_sha256"],
                     r["abstained"], r["abstain_reason"], r["top_score"], int(r["latency_s"] * 1000))
                    for r in rows
                ],
            )

    async def upsert_grades(self, rows: list[dict]) -> None:
        if not rows:
            return
        async with self.pool.connection() as conn, conn.cursor() as cur:
            await cur.executemany(
                "INSERT INTO grades (question_id, answer_sha256, score, grader, ts) VALUES (%s, %s, %s, %s, %s) "
                "ON CONFLICT (question_id, answer_sha256) DO UPDATE SET score = EXCLUDED.score, "
                "grader = EXCLUDED.grader, ts = EXCLUDED.ts",
                [(r["question_id"], r["answer_sha256"], int(r["score"]), r["grader"], r["ts"]) for r in rows],
            )

    async def apply_grades_to_evaluations(self, version_id: str) -> None:
        async with self.pool.connection() as conn:
            await conn.execute(
                "UPDATE evaluations e SET score = g.score FROM grades g "
                "WHERE e.version_id = %s AND g.question_id = e.question_id AND g.answer_sha256 = e.answer_sha256",
                (version_id,),
            )

    # --- request log ----------------------------------------------------------------
    async def log_request(self, answer: Answer | None, question: str, status: str, latency_s: float,
                          version_id: str | None) -> None:
        async with self.pool.connection() as conn, conn.transaction():
            cur = await conn.execute(
                "INSERT INTO requests (version_id, question, answer, abstained, abstain_reason, top_score, "
                "latency_ms, prompt_tokens, completion_tokens, status, ollama_replica, api_pod) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
                (
                    version_id, question,
                    answer.answer if answer else None,
                    answer.abstained if answer else None,
                    answer.abstain_reason if answer else None,
                    answer.top_score if answer else None,
                    int(latency_s * 1000),
                    answer.prompt_tokens if answer else None,
                    answer.completion_tokens if answer else None,
                    status,
                    answer.replica if answer else None,
                    self.pod,
                ),
            )
            request_id = (await cur.fetchone())["id"]
            if answer is None or not answer.hits:
                return
            async with conn.cursor() as rcur:
                await rcur.executemany(
                    "INSERT INTO retrievals (request_id, rank, chunk_id, rel, anchor, score) "
                    "VALUES (%s, %s, %s, %s, %s, %s)",
                    [(request_id, h.rank, h.chunk.chunk_id, h.chunk.rel, h.chunk.anchor, h.score) for h in answer.hits],
                )
