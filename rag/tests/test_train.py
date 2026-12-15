"""End-to-end of the version job on local files with a fake Ollama (no DB)."""

import argparse
import asyncio
import csv
import io

import numpy as np

from rag_service import artifacts
from rag_service.index import VectorIndex
from rag_service.jobs import train
from rag_service.textutil import Chunk
from fakes import FakeOllama


def test_train_creates_a_self_contained_version(tmp_path, monkeypatch):
    base = f"file://{tmp_path}"
    monkeypatch.setenv("ARTIFACTS_URI", base)
    monkeypatch.setenv("DATABASE_URL", "")
    corpus = artifacts.join(base, "corpus", "abc")
    artifacts.write_json(artifacts.join(corpus, "manifest.json"), {"corpus_hash": "abc"})
    index_uri = artifacts.join(base, "indexes", "abc__sections__bge-m3")
    chunks = [Chunk(0, "applications/sales/sales/invoicing/down_payment.html", "Anticipo", "", "",
                    "define el pago que quieres en el campo Importe del anticipo")]
    VectorIndex(chunks, np.array([[1.0, 0.0]])).save(index_uri)
    artifacts.write_json(artifacts.join(index_uri, "metadata.json"), {
        "uri": index_uri, "corpus_hash": "abc", "corpus_uri": corpus, "chunks": 1,
        "embed_model": "bge-m3", "strategy": "sections", "index_seconds": 1.0,
    })
    artifacts.write_json(artifacts.join(base, "indexes", "latest.json"), {"uri": index_uri})

    fake = FakeOllama(answer="Usá Importe del anticipo [1].")
    monkeypatch.setattr(train, "OllamaRouter", lambda s: fake.router())
    args = argparse.Namespace(name="rag-v1", runs=2, questions=None, index=None, ollama_url=None,
                              num_predict=None, activate=False, activate_if_none=False)
    metadata = asyncio.run(train.run(args))

    folder = metadata["artifact_uri"]
    for name in ("config.json", "index.npy", "chunks.jsonl", "manifest.json", "eval_runs.csv", "metadata.json"):
        assert artifacts.exists(artifacts.join(folder, name)), name
    rows = list(csv.DictReader(io.StringIO(artifacts.read_text(artifacts.join(folder, "eval_runs.csv")))))
    assert len(rows) == 2 * 25
    assert metadata["metrics"]["retrieval"]["hit_doc_at_k"].endswith("/15")
    assert metadata["metrics"]["repeatability"]["questions_identical_all_runs"] == "25/25"
    assert metadata["params"]["temperature"] == 0


def test_finalize_chain_on_local_artifacts(tmp_path, monkeypatch, capsys):
    import sys

    from rag_service.jobs import finalize, grade

    test_train_creates_a_self_contained_version(tmp_path, monkeypatch)
    base = f"file://{tmp_path}"
    versions = sorted(p.name for p in (tmp_path / "versions").iterdir())
    rag_id = versions[0]
    rows = grade.version_rows(base, rag_id)
    graded = [{"question_id": r["id"], "answer_sha256": r["answer_sha256"], "score": "2", "grader": "t",
               "ts": "2026-12-14T00:00:00+00:00", "answer": r["respuesta"]}
              for r in rows if r["tipo"] == "valida"]
    grade.save_grades(base, list({(g["question_id"], g["answer_sha256"]): g for g in graded}.values()))

    monkeypatch.setattr(sys, "argv", ["finalize", "--versions", rag_id])
    finalize.main()
    meta = artifacts.read_json(artifacts.join(base, "versions", rag_id, "metadata.json"))
    assert meta["status"] == "finalized"
    assert meta["metrics"]["rubric"]["rubric_mean"] == 2.0
    assert meta["is_winner"] is True
    assert "Versión ganadora" in capsys.readouterr().out
