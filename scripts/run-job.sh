#!/usr/bin/env bash
# Launch one rag Job in GKE (image already pushed by ci.yml) and follow its logs.
#
#   PROJECT_ID=unlu-ia-castillo-elias IMAGE_TAG=<sha> ./scripts/run-job.sh ingest
#   ... ./scripts/run-job.sh build_index
#   ... ./scripts/run-job.sh train --name baseline --runs 3 --activate-if-none
#   ... ./scripts/run-job.sh train --name rag-v1 --runs 3 --ollama-url http://ollama-1.ollama:8080
#
# NO_FOLLOW=1 only creates it (to launch several in parallel).
set -euo pipefail

: "${PROJECT_ID:?set PROJECT_ID}"
: "${IMAGE_TAG:?set IMAGE_TAG (git sha or vX.Y.Z pushed by ci.yml)}"
[ "$#" -ge 1 ] || { echo "usage: $0 <ingest|build_index|train|finalize> [args...]" >&2; exit 2; }
REGION="${REGION:-us-central1}"
AR_REPO="${AR_REPO:-infra-cloud-template}"
NAMESPACE="${NAMESPACE:-rag}"
module="$1"; shift

case "$module" in
  ingest|build_index|train|finalize) ;;
  *) echo "unknown job '$module'" >&2; exit 2 ;;
esac

kubectl get configmap rag-config -n "$NAMESPACE" >/dev/null \
  || { echo "rag-config not found in namespace $NAMESPACE: deploy rag-api first" >&2; exit 1; }

# Name: module + preset (if any) + timestamp, DNS-safe.
label="$module"
for ((i = 1; i <= $#; i++)); do
  [ "${!i}" = "--name" ] && { j=$((i + 1)); label="$module-${!j}"; }
done
name=$(echo "$label-$(date +%m%d-%H%M%S)" | tr '_.' '--' | tr '[:upper:]' '[:lower:]')

args_set=()
idx=0
for a in "$@"; do args_set+=(--set-string "args[$idx]=$a"); idx=$((idx + 1)); done

helm template "$name" "$(dirname "$0")/../helm/charts/rag-job" \
  --set name="$name" --set module="$module" \
  --set image.repository="$REGION-docker.pkg.dev/$PROJECT_ID/$AR_REPO/rag" \
  --set image.tag="$IMAGE_TAG" \
  "${args_set[@]}" | kubectl apply -n "$NAMESPACE" -f -

echo "job/$name created"
[ "${NO_FOLLOW:-0}" = "1" ] && exit 0
kubectl wait -n "$NAMESPACE" --for=condition=Ready pod -l job-name="$name" --timeout=5m >/dev/null 2>&1 || true
kubectl logs -n "$NAMESPACE" -f "job/$name"
