#!/usr/bin/env python3
"""Run-to-run analysis of evaluated versions (reads eval_runs.csv through `gcloud storage cat`).

  python3 scripts/analyze_runs.py v20261216_195654 v20261216_195659 v20261216_195702

Per run: mean latency and mean PROMPT tokens of valid + nearby answers (Ollama reports only the
tokens it actually evaluated, so a cached prompt shows up as a much smaller prompt_eval_count).
Per pair of runs: how many of the 25 answers are byte-identical.
"""

import csv
import io
import statistics
import subprocess
import sys
from itertools import combinations

BUCKET = "gs://unlu-ia-castillo-elias-rag-artifacts"

for version in sys.argv[1:]:
    proc = subprocess.run(["gcloud", "storage", "cat", f"{BUCKET}/versions/{version}/eval_runs.csv"],
                          capture_output=True, text=True)
    if proc.returncode != 0:
        print(f"{version}: {proc.stderr.strip()}")
        continue
    rows = list(csv.DictReader(io.StringIO(proc.stdout)))
    runs = sorted({int(r["run"]) for r in rows})
    print(f"\n== {version}")
    for run in runs:
        sub = [r for r in rows if int(r["run"]) == run and r["tipo"] != "fuera"]
        prompt = [int(r["prompt_tokens"] or 0) for r in sub if r["abstain_reason"] != "threshold"]
        print(f"  run {run}: latency mean {statistics.mean(float(r['latency_s']) for r in sub):6.1f} s | "
              f"prompt tokens mean {statistics.mean(prompt) if prompt else 0:7.1f} | "
              f"completion mean {statistics.mean(int(r['completion_tokens'] or 0) for r in sub):6.1f}")
    answers = {run: {r["id"]: r["answer_sha256"] for r in rows if int(r["run"]) == run} for run in runs}
    for a, b in combinations(runs, 2):
        same = sum(answers[a][q] == answers[b].get(q) for q in answers[a])
        print(f"  identical run {a} vs run {b}: {same}/{len(answers[a])}")
