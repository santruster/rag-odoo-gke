"""Job `index`: chunk the latest corpus by section and embed it with bge-m3 through Ollama.

Separate from the version job on purpose: re-indexing takes minutes on CPU and only
depends on (corpus, chunking, embedding model). Changing the prompt or the LLM reuses it.

Output: <ARTIFACTS_URI>/indexes/<corpus_hash>__sections__<model>/{index.npy, chunks.jsonl, metadata.json}
        + indexes/latest.json

  python -m rag_service.jobs.build_index [--corpus <corpus_hash>]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import time
from datetime import datetime, timezone

from .. import artifacts
from ..config import load_settings
from ..index import VectorIndex
from ..ollama import OllamaRouter
from ..textutil import CHUNK_OVERLAP, MAX_SECTION_WORDS, MIN_SECTION_WORDS, chunk_sections, embed_text

log = logging.getLogger("index")


def corpus_folder(artifacts_uri: str, corpus: str | None) -> str:
    if corpus:
        return artifacts.join(artifacts_uri, "corpus", corpus)
    pointer = artifacts.read_json_or_none(artifacts.join(artifacts_uri, "corpus", "latest.json"))
    if pointer is None:
        raise SystemExit("no corpus yet: run `python -m rag_service.jobs.ingest` first")
    return pointer["uri"]


async def run(corpus: str | None) -> dict:
    settings = load_settings()
    source = corpus_folder(settings.artifacts_uri, corpus)
    manifest = artifacts.read_json(artifacts.join(source, "manifest.json"))
    pages = artifacts.read_jsonl(artifacts.join(source, "pages.jsonl"))

    router = OllamaRouter(settings)
    if not await router.reachable():
        raise SystemExit(f"Ollama is not reachable ({settings.ollama_urls or settings.ollama_service})")

    started = time.perf_counter()
    chunks = chunk_sections(pages)
    vectors = await router.embed(settings.embed_model, [embed_text(c) for c in chunks])
    seconds = round(time.perf_counter() - started, 1)
    await router.close()

    model_slug = settings.embed_model.replace(":", "-").replace("/", "-")
    folder = artifacts.join(settings.artifacts_uri, "indexes", f"{manifest['corpus_hash']}__sections__{model_slug}")
    VectorIndex(chunks, vectors).save(folder)
    words = [len(c.text.split()) for c in chunks]
    metadata = {
        "corpus_hash": manifest["corpus_hash"],
        "corpus_uri": source,
        "docs_repo_commit": manifest.get("docs_repo_commit"),
        "strategy": "sections",
        "params": {"max_section_words": MAX_SECTION_WORDS, "min_section_words": MIN_SECTION_WORDS,
                   "overlap": CHUNK_OVERLAP},
        "embed_model": settings.embed_model,
        "dims": int(vectors.shape[1]),
        "pages": len(pages),
        "chunks": len(chunks),
        "avg_words": round(sum(words) / len(words), 1),
        "index_seconds": seconds,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "uri": folder,
    }
    artifacts.write_json(artifacts.join(folder, "metadata.json"), metadata)
    artifacts.write_json(artifacts.join(settings.artifacts_uri, "indexes", "latest.json"),
                         {"uri": folder, "corpus_hash": manifest["corpus_hash"], "updated_at": metadata["created_at"]})
    return metadata


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--corpus", help="corpus hash (default: corpus/latest.json)")
    args = parser.parse_args()
    print(json.dumps(asyncio.run(run(args.corpus)), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
