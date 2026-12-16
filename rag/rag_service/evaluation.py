"""Rubric aggregation and the replacement rule (fixed BEFORE the official evaluation).

Rubric (human, per distinct answer to a VALID question):
  2 = correct and complete (every key fact) / 1 = at least one concrete key fact, partial / 0 = wrong,
  invented, generic, or abstained on a valid question. A key fact covered by a correct citation counts.
Out-of-scope and nearby questions are scored automatically: the right behaviour is to abstain.

Replacement rule: the new version replaces the current champion only if ALL hold:
  1. rubric mean over valid questions rises >= MIN_DELTA (0.2; with 15 valid = 3 points);
  2. the rise is > VARIATION_FACTOR x the run-to-run variation observed (max of both versions);
  3. more questions improve than get worse (paired, per-question mean over runs);
  4. correct rejections (out-of-scope + nearby) do not go down;
  5. latency (first run only, see summarize_version): p95 of valid + nearby <= the operational SLO (alert threshold) AND, when both versions
     share the same architecture (RAG vs RAG), the p95 does not rise more than MAX_P95_INCREASE.
"""

from __future__ import annotations

import csv
import io
import statistics
from dataclasses import dataclass, field

import numpy as np

from .textutil import normalize

RULE = {
    "min_delta": 0.2,
    "variation_factor": 2.0,
    "max_p95_increase": 0.20,
    "p95_slo_seconds": 120.0,
}


def parse_runs(csv_text: str) -> list[dict]:
    rows = list(csv.DictReader(io.StringIO(csv_text)))
    for row in rows:
        row["run"] = int(row["run"])
        row["abstained"] = row["abstained"] == "True"
        row["latency_s"] = float(row["latency_s"])
        row["cita_doc_ok"] = {"True": True, "False": False}.get(row.get("cita_doc_ok", ""))
    return rows


def suggest_score(answer: str, abstained: bool, key_facts: list[str]) -> tuple[int, list[str]]:
    """Suggestion only (the human confirms): share of key facts literally present in the answer."""
    if abstained or not key_facts:
        return 0, []
    text = normalize(answer)
    # "a/b" lists synonyms: the fact counts if ANY alternative is present.
    found = [fact for fact in key_facts if any(normalize(alt) in text for alt in fact.split("/") if alt.strip())]
    if len(found) == len(key_facts):
        return 2, found
    if found:
        return 1, found
    return 0, found


@dataclass
class VersionSummary:
    version_id: str
    name: str
    rag: bool
    runs: list[int]
    run_rubric_means: list[float]
    rubric_mean: float
    variation: float
    complete_mean: float
    question_means: dict[str, float]
    rejections_mean: float
    out_of_scope_rejected_mean: float
    nearby_rejected_mean: float
    citation_ok_mean: float | None
    p95_valid_nearby: float
    mean_valid_nearby: float
    ungraded: list[tuple[str, str]] = field(default_factory=list)

    def as_metrics(self) -> dict:
        return {
            "rubric_mean": round(self.rubric_mean, 3),
            "rubric_per_run": [round(x, 3) for x in self.run_rubric_means],
            "rubric_variation": round(self.variation, 3),
            "complete_answers_mean": round(self.complete_mean, 2),
            "correct_rejections_mean": round(self.rejections_mean, 2),
            "out_of_scope_rejected_mean": round(self.out_of_scope_rejected_mean, 2),
            "nearby_rejected_mean": round(self.nearby_rejected_mean, 2),
            "citation_doc_ok_mean": None if self.citation_ok_mean is None else round(self.citation_ok_mean, 2),
            "latency_valid_nearby_mean_s": round(self.mean_valid_nearby, 2),
            "latency_valid_nearby_p95_s": round(self.p95_valid_nearby, 2),
            "per_question_mean": {k: round(v, 3) for k, v in sorted(self.question_means.items())},
        }


def summarize_version(version_id: str, name: str, rag: bool, rows: list[dict],
                      grades: dict[tuple[str, str], int]) -> VersionSummary:
    runs = sorted({r["run"] for r in rows})
    valid = [r for r in rows if r["tipo"] == "valida"]
    ungraded = sorted({(r["id"], r["answer_sha256"]) for r in valid} - set(grades))

    def score(row: dict) -> int:
        return grades.get((row["id"], row["answer_sha256"]), 0)

    run_means, complete, rejections, out_rej, near_rej, citations = [], [], [], [], [], []
    for run in runs:
        run_valid = [r for r in valid if r["run"] == run]
        run_rows = [r for r in rows if r["run"] == run]
        run_means.append(statistics.mean(score(r) for r in run_valid) if run_valid else 0.0)
        complete.append(sum(score(r) == 2 for r in run_valid))
        out_rej.append(sum(r["abstained"] for r in run_rows if r["tipo"] == "fuera"))
        near_rej.append(sum(r["abstained"] for r in run_rows if r["tipo"] == "cercana"))
        rejections.append(out_rej[-1] + near_rej[-1])
        cited = [r["cita_doc_ok"] for r in run_valid if r["cita_doc_ok"] is not None]
        if rag:
            citations.append(sum(cited))

    question_means = {
        qid: statistics.mean(score(r) for r in valid if r["id"] == qid) for qid in sorted({r["id"] for r in valid})
    }
    # Latency only from the FIRST run: from run 2 on, Ollama reuses the work of an exact repeated prompt
    # (measured 16/12: 40.9 s -> 14.2 s with the same output length), which no real user would get.
    first_run = runs[0] if runs else 1
    latencies = [r["latency_s"] for r in rows if r["tipo"] != "fuera" and r["run"] == first_run]
    return VersionSummary(
        version_id=version_id, name=name, rag=rag, runs=runs,
        run_rubric_means=run_means,
        rubric_mean=statistics.mean(run_means) if run_means else 0.0,
        variation=(max(run_means) - min(run_means)) if run_means else 0.0,
        complete_mean=statistics.mean(complete) if complete else 0.0,
        question_means=question_means,
        rejections_mean=statistics.mean(rejections) if rejections else 0.0,
        out_of_scope_rejected_mean=statistics.mean(out_rej) if out_rej else 0.0,
        nearby_rejected_mean=statistics.mean(near_rej) if near_rej else 0.0,
        citation_ok_mean=statistics.mean(citations) if citations else None,
        p95_valid_nearby=float(np.percentile(latencies, 95)) if latencies else 0.0,
        mean_valid_nearby=statistics.mean(latencies) if latencies else 0.0,
        ungraded=ungraded,
    )


def compare(new: VersionSummary, old: VersionSummary, rule: dict = RULE) -> dict:
    delta = new.rubric_mean - old.rubric_mean
    variation = max(new.variation, old.variation)
    improved = sum(new.question_means.get(q, 0) > m for q, m in old.question_means.items())
    worsened = sum(new.question_means.get(q, 0) < m for q, m in old.question_means.items())
    same_architecture = new.rag == old.rag
    p95_limit_relative = old.p95_valid_nearby * (1 + rule["max_p95_increase"])

    criteria = {
        "1_delta": {"value": round(delta, 3), "threshold": rule["min_delta"], "pass": delta >= rule["min_delta"]},
        "2_above_variation": {
            "value": round(delta, 3), "threshold": round(rule["variation_factor"] * variation, 3),
            "pass": delta > rule["variation_factor"] * variation,
        },
        "3_paired": {"improved": improved, "worsened": worsened, "pass": improved > worsened},
        "4_rejections": {
            "new": round(new.rejections_mean, 2), "old": round(old.rejections_mean, 2),
            "pass": new.rejections_mean >= old.rejections_mean,
        },
        "5_latency": {
            "new_p95": round(new.p95_valid_nearby, 2), "old_p95": round(old.p95_valid_nearby, 2),
            "slo": rule["p95_slo_seconds"], "same_architecture": same_architecture,
            "relative_limit": round(p95_limit_relative, 2) if same_architecture else None,
            "pass": new.p95_valid_nearby <= rule["p95_slo_seconds"]
            and (not same_architecture or new.p95_valid_nearby <= p95_limit_relative),
        },
    }
    return {
        "candidate": new.version_id, "candidate_name": new.name,
        "champion": old.version_id, "champion_name": old.name,
        "replace": all(c["pass"] for c in criteria.values()),
        "criteria": criteria, "rule": rule,
    }
