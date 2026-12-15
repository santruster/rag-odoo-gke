#!/usr/bin/env bash
# Official evaluation: the 3 versions x RUNS runs IN PARALLEL, each pinned to its own Ollama
# replica (one replica per node), so they do not compete for CPU and the latencies stay comparable.
#
#   PROJECT_ID=unlu-ia-castillo-elias IMAGE_TAG=<sha> bash scripts/eval_parallel.sh [RUNS=3]
#
# Needs 3 Ready Ollama replicas (deploy with ollama_replicas=3, or scale the StatefulSet).
# Prints the version ids at the end: they are the input of `make rag-grade` / `rag-finalize`.
set -euo pipefail

: "${PROJECT_ID:?set PROJECT_ID}"
: "${IMAGE_TAG:?set IMAGE_TAG}"
RUNS="${RUNS:-3}"
NAMESPACE="${NAMESPACE:-rag}"
here="$(dirname "$0")"

ready=$(kubectl -n "$NAMESPACE" get sts/ollama -o jsonpath='{.status.readyReplicas}')
[ "${ready:-0}" -ge 3 ] || { echo "need 3 Ready Ollama replicas, have ${ready:-0}" >&2; exit 1; }

declare -A replica=([baseline]=0 [rag-v1]=1 [rag-v2]=2)
jobs=()
for name in baseline rag-v1 rag-v2; do
  url="http://ollama-${replica[$name]}.ollama:8080"
  out=$(NO_FOLLOW=1 bash "$here/run-job.sh" train --name "$name" --runs "$RUNS" --ollama-url "$url")
  job=$(echo "$out" | sed -n 's/^job\/\(.*\) created$/\1/p')
  echo "$name -> $url -> job/$job"
  jobs+=("$job")
done

echo "waiting (baseline ~10 min, RAG ~50-60 min) ..."
for job in "${jobs[@]}"; do
  kubectl -n "$NAMESPACE" wait --for=condition=complete "job/$job" --timeout=3h \
    || { echo "job/$job did not complete: kubectl -n $NAMESPACE logs job/$job" >&2; exit 1; }
done

echo
for job in "${jobs[@]}"; do
  kubectl -n "$NAMESPACE" logs "job/$job" | python3 -c '
import json, sys
text = sys.stdin.read()
start = text.rfind("\n{")
data = json.loads(text[start:]) if start >= 0 else json.loads(text[text.find("{"):])
t, m = data["timings"], data["metrics"]
print(f"{data[\"name\"]:<9} {data[\"version_id\"]}  eval {t[\"evaluation_seconds\"]} s  runs {t[\"run_seconds\"]}  "
      f"latency {m[\"latency_s\"]}  repeatable {m[\"repeatability\"][\"questions_identical_all_runs\"]}")
'
done
