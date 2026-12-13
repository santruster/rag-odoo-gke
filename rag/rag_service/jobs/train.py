"""Job `train`: the "training service" of a generative model is
configure -> evaluate -> version -> store -> register.

  1. configure: build the config of a preset (baseline | rag-v1 | rag-v2) + common options;
  2. version:   id vYYYYMMDD_HHMMSS; copy the index and the corpus manifest INTO the version
                (a version is immutable and self-contained);
  3. evaluate:  the fixed question set, N runs (temperature 0 + fixed seed), through the SAME
                pipeline the API uses; automatic metrics (retrieval, abstention, citations,
                latency, run-to-run variation);
  4. store:     config.json, eval_runs.csv and metadata.json in <ARTIFACTS_URI>/versions/<id>/;
  5. register:  row in `versions` + one row per answer in `evaluations` (PostgreSQL).

The rubric (0/1/2) is human: `grade` fills it later and `finalize` applies the replacement rule.

  python -m rag_service.jobs.train --name rag-v1 --runs 3 [--ollama-url http://ollama-1.ollama:8080]
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import dataclasses
import io
import json
import logging
import time
from datetime import datetime, timezone
from importlib.resources import files
from pathlib import Path

import numpy as np

from .. import artifacts
from ..config import load_settings
from ..index import VectorIndex
from ..ollama import OllamaRouter
from ..pipeline import LoadedVersion, answer_question
from ..textutil import normalize, sha256
from ..versions import PRESETS, build_config, new_version_id

log = logging.getLogger("train")
QUESTION_TYPES = {"valida", "fuera", "cercana"}
RETRIEVAL_DEPTH = 10
CSV_FIELDS = [
    "run", "id", "tipo", "pregunta", "respuesta", "answer_sha256", "abstained", "abstain_reason",
    "top_score", "top_sources", "citations", "cita_doc_ok", "latency_s", "prompt_tokens",
    "completion_tokens", "replica",
]


# --- questions -------------------------------------------------------------------------
def default_questions_path() -> Path:
    return Path(str(files("rag_service").joinpath("eval", "preguntas.csv")))


def load_questions(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as fh:
        rows = [r for r in csv.DictReader(fh) if (r.get("pregunta") or "").strip()]
    if not rows:
        raise SystemExit(f"{path} has no questions")
    for row in rows:
        if row["tipo"] not in QUESTION_TYPES:
            raise SystemExit(f"question {row['id']}: invalid type '{row['tipo']}' (valida|fuera|cercana)")
        row["fuentes"] = [s.strip() for s in (row.get("url_fuente") or "").split("|") if s.strip()]
        row["datos_clave"] = [s.strip() for s in (row.get("datos_clave") or "").split("|") if s.strip()]
    return rows


def matches_source(rel: str, sources: list[str]) -> bool:
    return any(rel == src or rel.endswith(src) for src in sources)


# --- retrieval metrics (deterministic: computed once per version) -----------------------
async def retrieval_rows(router: OllamaRouter, version: LoadedVersion, questions: list[dict]) -> dict[str, dict]:
    if version.index is None:
        return {}
    vectors = await router.embed(version.config["embed_model"], [q["pregunta"] for q in questions])
    top_k = version.config["top_k"]
    out = {}
    for question, vector in zip(questions, vectors):
        ranked = version.index.search(vector, RETRIEVAL_DEPTH)
        out[question["id"]] = retrieval_metrics(question, ranked, top_k)
    return out


def retrieval_metrics(question: dict, ranked, top_k: int) -> dict:
    top = ranked[:top_k]
    row = {"top1_score": round(ranked[0].score, 4) if ranked else None}
    if question["tipo"] != "valida" or not question["fuentes"]:
        return row
    row["hit_doc"] = any(matches_source(h.chunk.rel, question["fuentes"]) for h in top)
    evidence = normalize(question.get("evidencia", ""))
    if evidence:
        row["hit_chunk"] = any(evidence in normalize(h.chunk.text) for h in top)
    row["rr"] = next((1.0 / h.rank for h in ranked if matches_source(h.chunk.rel, question["fuentes"])), 0.0)
    return row


# --- evaluation ------------------------------------------------------------------------
def cita_doc_ok(answer, sources: list[str]) -> bool | None:
    if not sources or not answer.hits or answer.abstained:
        return None
    cited = [answer.hits[n - 1].chunk.rel for n in answer.citations if 1 <= n <= len(answer.hits)]
    return any(matches_source(rel, sources) for rel in cited)


async def evaluate(router: OllamaRouter, version: LoadedVersion, questions: list[dict], runs: int) -> tuple[list[dict], list[float]]:
    rows: list[dict] = []
    run_seconds: list[float] = []
    for run in range(1, runs + 1):
        started = time.perf_counter()
        for question in questions:
            answer = await answer_question(router, version, question["pregunta"])
            rows.append({
                "run": run, "id": question["id"], "tipo": question["tipo"], "pregunta": question["pregunta"],
                "respuesta": answer.answer, "answer_sha256": sha256(answer.answer),
                "abstained": answer.abstained, "abstain_reason": answer.abstain_reason,
                "top_score": None if answer.top_score is None else round(answer.top_score, 4),
                "top_sources": " | ".join(f"{h.chunk.rel}#{h.chunk.anchor}" for h in answer.hits),
                "citations": " ".join(str(n) for n in answer.citations),
                "cita_doc_ok": cita_doc_ok(answer, question["fuentes"]),
                "latency_s": round(answer.latency_s, 3),
                "prompt_tokens": answer.prompt_tokens, "completion_tokens": answer.completion_tokens,
                "replica": answer.replica,
            })
            log.info("run %d %s %s %.1fs%s", run, question["id"], question["tipo"], answer.latency_s,
                     " (abstained)" if answer.abstained else "")
        run_seconds.append(round(time.perf_counter() - started, 1))
    return rows, run_seconds


def pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    return round(float(np.percentile(values, q)), 2)


def summarize(rows: list[dict], retrieval: dict[str, dict], questions: list[dict], runs: int) -> dict:
    by_type = {t: [q["id"] for q in questions if q["tipo"] == t] for t in QUESTION_TYPES}
    metrics: dict = {"questions": {t: len(ids) for t, ids in by_type.items()}, "runs": runs}

    valid_ret = [retrieval[qid] for qid in by_type["valida"] if qid in retrieval and "hit_doc" in retrieval[qid]]
    if valid_ret:
        chunk_rows = [r for r in valid_ret if "hit_chunk" in r]
        metrics["retrieval"] = {
            "hit_doc_at_k": f"{sum(r['hit_doc'] for r in valid_ret)}/{len(valid_ret)}",
            "hit_chunk_at_k": f"{sum(r['hit_chunk'] for r in chunk_rows)}/{len(chunk_rows)}",
            "mrr": round(sum(r["rr"] for r in valid_ret) / len(valid_ret), 3),
        }

    per_run = []
    for run in range(1, runs + 1):
        run_rows = [r for r in rows if r["run"] == run]
        abstained = {t: sum(r["abstained"] for r in run_rows if r["tipo"] == t) for t in QUESTION_TYPES}
        cited = [r["cita_doc_ok"] for r in run_rows if r["tipo"] == "valida" and r["cita_doc_ok"] is not None]
        per_run.append({
            "run": run,
            "valid_abstained": abstained["valida"],
            "out_of_scope_rejected": abstained["fuera"],
            "nearby_rejected": abstained["cercana"],
            "citation_doc_ok": f"{sum(cited)}/{len(cited)}",
        })
    metrics["per_run"] = per_run

    latencies = [r["latency_s"] for r in rows]
    valid_latencies = [r["latency_s"] for r in rows if r["tipo"] != "fuera"]
    metrics["latency_s"] = {
        "mean": round(float(np.mean(latencies)), 2), "p95": pct(latencies, 95),
        "mean_valid_and_nearby": round(float(np.mean(valid_latencies)), 2) if valid_latencies else None,
        "p95_valid_and_nearby": pct(valid_latencies, 95),
    }

    distinct = {q["id"]: len({r["answer_sha256"] for r in rows if r["id"] == q["id"]}) for q in questions}
    metrics["repeatability"] = {
        "questions_identical_all_runs": f"{sum(n == 1 for n in distinct.values())}/{len(distinct)}",
        "distinct_answers_to_grade": sum(distinct.values()),
    }
    metrics["rubric"] = None  # filled by `finalize` after human grading
    return metrics


def to_csv(rows: list[dict]) -> str:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=CSV_FIELDS)
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue()


# --- main --------------------------------------------------------------------------------
def resolve_index_uri(artifacts_uri: str, explicit: str | None) -> str:
    if explicit:
        return explicit
    pointer = artifacts.read_json_or_none(artifacts.join(artifacts_uri, "indexes", "latest.json"))
    if pointer is None:
        raise SystemExit("no index yet: run `python -m rag_service.jobs.build_index` first")
    return pointer["uri"]


async def run(args: argparse.Namespace) -> dict:
    settings = load_settings()
    if args.ollama_url:
        settings = dataclasses.replace(settings, ollama_urls=[args.ollama_url.rstrip("/")])
    questions = load_questions(Path(args.questions) if args.questions else default_questions_path())
    overrides = {"num_predict": args.num_predict} if args.num_predict else {}

    # 1. configure
    config = build_config(args.name, settings.llm_model, settings.embed_model, overrides)
    version_id = new_version_id()
    folder = artifacts.join(settings.artifacts_uri, "versions", version_id)
    timings: dict = {}

    # 2. version: copy the index + manifest inside the version folder
    index_meta = None
    if config["rag"]:
        started = time.perf_counter()
        index_uri = resolve_index_uri(settings.artifacts_uri, args.index)
        index_meta = artifacts.read_json(artifacts.join(index_uri, "metadata.json"))
        for name in ("index.npy", "chunks.jsonl"):
            artifacts.copy(artifacts.join(index_uri, name), artifacts.join(folder, name))
        artifacts.copy(artifacts.join(index_meta["corpus_uri"], "manifest.json"), artifacts.join(folder, "manifest.json"))
        config["index"] = {k: index_meta[k] for k in ("uri", "corpus_hash", "chunks", "embed_model", "strategy")}
        timings["copy_index_seconds"] = round(time.perf_counter() - started, 2)
    artifacts.write_json(artifacts.join(folder, "config.json"), config)

    # 3. evaluate
    router = OllamaRouter(settings)
    if not await router.reachable():
        raise SystemExit(f"Ollama is not reachable ({settings.ollama_urls or settings.ollama_service})")
    version = LoadedVersion(version_id, args.name, config,
                            VectorIndex.load(folder) if config["rag"] else None)
    started = time.perf_counter()
    await router.chat(config["llm_model"], [{"role": "user", "content": "Hola"}], {**config["options"], "num_predict": 5})
    timings["warmup_seconds"] = round(time.perf_counter() - started, 1)
    retrieval = await retrieval_rows(router, version, questions)
    started = time.perf_counter()
    rows, run_seconds = await evaluate(router, version, questions, args.runs)
    timings["evaluation_seconds"] = round(time.perf_counter() - started, 1)
    timings["run_seconds"] = run_seconds
    await router.close()

    # 4. store
    metrics = summarize(rows, retrieval, questions, args.runs)
    metadata = {
        "version_id": version_id,
        "name": args.name,
        "status": "evaluated_pending_grading",
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "llm_model": config["llm_model"],
        "embed_model": config["embed_model"],
        "prompt_sha256": config["prompt_sha256"],
        "params": {**config["options"], "top_k": config.get("top_k"), "tau": config.get("tau")},
        "corpus_hash": index_meta["corpus_hash"] if index_meta else None,
        "docs_repo_commit": index_meta.get("docs_repo_commit") if index_meta else None,
        "index_seconds": index_meta.get("index_seconds") if index_meta else None,
        "timings": timings,
        "metrics": metrics,
        "retrieval_per_question": retrieval,
        "decision": None,
        "artifact_uri": folder,
    }
    artifacts.write_text(artifacts.join(folder, "eval_runs.csv"), to_csv(rows))
    artifacts.write_json(artifacts.join(folder, "metadata.json"), metadata)

    # 5. register
    if not settings.database_url:
        log.warning("DATABASE_URL is empty: version stored in %s but NOT registered", folder)
        return metadata
    from ..store import Store

    store = Store(settings.database_url, max_size=2)
    await store.open()
    await store.register_version(version_id, args.name, config, metrics, folder)
    await store.add_evaluations(version_id, rows)
    if args.activate or (args.activate_if_none and await store.active_version() is None):
        await store.set_active(version_id)
        metadata["activated"] = True
    await store.close()
    return metadata


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--name", required=True, choices=sorted(PRESETS))
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--questions", help="CSV path (default: the set bundled in the image)")
    parser.add_argument("--index", help="index folder URI (default: indexes/latest.json)")
    parser.add_argument("--ollama-url", help="pin ONE replica, e.g. http://ollama-1.ollama:8080")
    parser.add_argument("--num-predict", type=int, help="override num_predict (protocol default 384)")
    parser.add_argument("--activate", action="store_true", help="make it the active version")
    parser.add_argument("--activate-if-none", action="store_true", help="activate only if no version is active")
    args = parser.parse_args()
    metadata = asyncio.run(run(args))
    print(json.dumps({k: metadata[k] for k in ("version_id", "name", "timings", "metrics", "artifact_uri")},
                     indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
