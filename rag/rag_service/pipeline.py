"""Answering pipeline, shared by the API and by the evaluation job, so the version
that gets evaluated is exactly the code path that serves traffic.

Abstention has two layers:
  1) threshold: if the best chunk has similarity < tau, abstain WITHOUT calling the LLM
     (catches far out-of-scope questions in ~0.1 s instead of ~20-30 s);
  2) prompt: for nearby questions, the model is told to answer the abstention text.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

from . import artifacts
from .index import Hit, VectorIndex
from .ollama import OllamaRouter
from .textutil import normalize

CITATION = re.compile(r"\[(\d+)\]")


@dataclass
class LoadedVersion:
    id: str
    name: str
    config: dict
    index: VectorIndex | None = None

    @classmethod
    def load(cls, version_id: str, name: str, artifact_uri: str) -> LoadedVersion:
        config = artifacts.read_json(artifacts.join(artifact_uri, "config.json"))
        if not config.get("rag"):
            return cls(version_id, name, config)
        return cls(version_id, name, config, VectorIndex.load(artifact_uri))


@dataclass
class Answer:
    version_id: str
    version_name: str
    question: str
    answer: str
    abstained: bool
    abstain_reason: str  # "", "threshold" or "model"
    top_score: float | None
    hits: list[Hit] = field(default_factory=list)
    citations: list[int] = field(default_factory=list)
    latency_s: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    replica: str = ""


def is_abstention(text: str, abstain_text: str) -> bool:
    # Prefix match tolerates a missing final period or extra words after the sentence.
    return normalize(abstain_text).rstrip(".") in normalize(text)


def build_context(hits: list[Hit]) -> str:
    return "\n\n".join(f"[{pos}] ({hit.chunk.header})\n{hit.chunk.text}" for pos, hit in enumerate(hits, start=1))


def build_messages(config: dict, question: str, hits: list[Hit]) -> list[dict]:
    user = config["user_template"].format(question=question, context=build_context(hits))
    return [{"role": "system", "content": config["system_prompt"]}, {"role": "user", "content": user}]


async def answer_question(router: OllamaRouter, version: LoadedVersion, question: str) -> Answer:
    started = time.perf_counter()
    config = version.config
    result = Answer(version.id, version.name, question, "", False, "", None)

    hits: list[Hit] = []
    if config.get("rag"):
        query_vector = (await router.embed(config["embed_model"], [question]))[0]
        hits = version.index.search(query_vector, config["top_k"])
        result.hits = hits
        result.top_score = hits[0].score if hits else 0.0

    if config.get("rag") and result.top_score < config["tau"]:
        result.answer = config["abstain_text"]
        result.abstained, result.abstain_reason = True, "threshold"
        result.latency_s = time.perf_counter() - started
        return result

    reply = await router.chat(config["llm_model"], build_messages(config, question, hits), config["options"])
    result.answer = reply.text
    result.replica = reply.replica
    result.prompt_tokens, result.completion_tokens = reply.prompt_tokens, reply.completion_tokens
    result.citations = sorted({int(n) for n in CITATION.findall(reply.text)})
    if is_abstention(reply.text, config["abstain_text"]):
        result.abstained, result.abstain_reason = True, "model"
    result.latency_s = time.perf_counter() - started
    return result
