"""Finalize: apply the human grades and the replacement rule to a chain of versions.

The versions are compared in the given order against the current CHAMPION (the first one starts as
champion): baseline -> rag-v1 -> rag-v2. The final champion is the version to serve.

Writes, for every version: metrics.rubric + decision into its metadata.json (status "finalized");
a report in <ARTIFACTS_URI>/reports/finalize_<ts>.{json,md}; and, when DATABASE_URL is set, the
same into PostgreSQL (versions.metrics/decision, evaluations.score, grades) plus --activate.

  python -m rag_service.jobs.finalize --versions <baseline_id> <rag-v1_id> <rag-v2_id> [--activate]
"""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import datetime, timezone

from .. import artifacts
from ..config import load_settings
from ..evaluation import RULE, VersionSummary, compare, summarize_version
from .grade import grades_index, load_grades, version_rows


def load_summary(artifacts_uri: str, version_id: str, grades: dict) -> tuple[VersionSummary, dict]:
    folder = artifacts.join(artifacts_uri, "versions", version_id)
    metadata = artifacts.read_json(artifacts.join(folder, "metadata.json"))
    config = artifacts.read_json(artifacts.join(folder, "config.json"))
    rows = version_rows(artifacts_uri, version_id)
    return summarize_version(version_id, metadata["name"], bool(config.get("rag")), rows, grades), metadata


def markdown(summaries: list[VersionSummary], decisions: list[dict], champion: VersionSummary) -> str:
    lines = [
        "| Versión | Rúbrica media (por corrida) | Variación | Completas | Rechazos fuera / cercanas | Cita OK | Latencia media / p95 |",
        "|---|---|---|---|---|---|---|",
    ]
    for s in summaries:
        cite = "–" if s.citation_ok_mean is None else f"{s.citation_ok_mean:.1f}"
        lines.append(
            f"| {s.name} `{s.version_id}` | {s.rubric_mean:.2f} ({', '.join(f'{x:.2f}' for x in s.run_rubric_means)}) "
            f"| {s.variation:.2f} | {s.complete_mean:.1f} | {s.out_of_scope_rejected_mean:.1f} / {s.nearby_rejected_mean:.1f} "
            f"| {cite} | {s.mean_valid_nearby:.1f} / {s.p95_valid_nearby:.1f} s |"
        )
    lines.append("")
    for d in decisions:
        verdict = "REEMPLAZA" if d["replace"] else "NO reemplaza"
        lines.append(f"**{d['candidate_name']} vs {d['champion_name']}: {verdict}**")
        for name, c in d["criteria"].items():
            detail = ", ".join(f"{k}={v}" for k, v in c.items() if k != "pass")
            lines.append(f"- {name}: {'✓' if c['pass'] else '✗'} ({detail})")
        lines.append("")
    lines.append(f"**Versión ganadora: {champion.name} `{champion.version_id}`**")
    return "\n".join(lines)


async def sync_database(dsn: str, summaries: list[VersionSummary], decisions: dict[str, dict],
                        grade_rows: list[dict], champion_id: str, activate: bool) -> None:
    from ..store import Store

    store = Store(dsn, max_size=2)
    await store.open()
    await store.upsert_grades(grade_rows)
    for s in summaries:
        row = await store.get_version(s.version_id)
        if row is None:
            print(f"  ! {s.version_id} is not registered in this database: skipped")
            continue
        metrics = {**(row.get("metrics") or {}), "rubric": s.as_metrics()}
        await store.update_version_results(s.version_id, metrics, decisions.get(s.version_id) or {})
        await store.apply_grades_to_evaluations(s.version_id)
    if activate:
        await store.set_active(champion_id)
        print(f"Activa: {champion_id}")
    await store.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--versions", nargs="+", required=True, help="version ids, oldest champion first")
    parser.add_argument("--activate", action="store_true", help="activate the winner (needs DATABASE_URL)")
    parser.add_argument("--allow-ungraded", action="store_true", help="count ungraded answers as 0 (draft only)")
    args = parser.parse_args()

    settings = load_settings()
    grade_rows = load_grades(settings.artifacts_uri)
    grades = grades_index(grade_rows)
    loaded = [load_summary(settings.artifacts_uri, v, grades) for v in args.versions]
    summaries = [s for s, _ in loaded]

    ungraded = sorted({key for s in summaries for key in s.ungraded})
    if ungraded and not args.allow_ungraded:
        raise SystemExit(f"{len(ungraded)} distinct answers are not graded yet: run "
                         f"`python -m rag_service.jobs.grade --versions {' '.join(args.versions)}` first")

    champion = summaries[0]
    decisions: dict[str, dict] = {}
    for candidate in summaries[1:]:
        decision = compare(candidate, champion)
        decisions[candidate.version_id] = decision
        if decision["replace"]:
            champion = candidate
    decisions[summaries[0].version_id] = {"first_champion": True, "rule": RULE}

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    for summary, metadata in loaded:
        metadata["status"] = "finalized" if not ungraded else "draft_with_ungraded"
        metadata["metrics"]["rubric"] = summary.as_metrics()
        metadata["decision"] = decisions[summary.version_id]
        metadata["is_winner"] = summary.version_id == champion.version_id
        folder = artifacts.join(settings.artifacts_uri, "versions", summary.version_id)
        artifacts.write_json(artifacts.join(folder, "metadata.json"), metadata)

    chain = [d for v, d in decisions.items() if "criteria" in d]
    report_md = markdown(summaries, chain, champion)
    report = {
        "created_at": stamp, "versions": args.versions, "winner": champion.version_id,
        "summaries": {s.version_id: s.as_metrics() for s in summaries}, "decisions": decisions,
        "ungraded": len(ungraded),
    }
    reports = artifacts.join(settings.artifacts_uri, "reports")
    artifacts.write_json(artifacts.join(reports, f"finalize_{stamp}.json"), report)
    artifacts.write_text(artifacts.join(reports, f"finalize_{stamp}.md"), report_md + "\n")
    print(report_md)
    print(f"\nReporte: {artifacts.join(reports, f'finalize_{stamp}.md')}")

    if not settings.database_url:
        print("DATABASE_URL vacío: metadata.json actualizado; la base se sincroniza al correrlo en el clúster.")
        return
    asyncio.run(sync_database(settings.database_url, summaries, decisions, grade_rows,
                              champion.version_id, args.activate))


if __name__ == "__main__":
    main()
