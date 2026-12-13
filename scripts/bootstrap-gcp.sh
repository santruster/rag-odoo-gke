#!/usr/bin/env bash
# One-time bootstrap of everything that must SURVIVE `terraform destroy`:
# state bucket, artifacts bucket (model versions), Artifact Registry,
# Workload Identity Federation for GitHub Actions, CI service accounts,
# the runtime service account, and the GitHub repository variables.
#
#   PROJECT_ID=unlu-ia-castillo-elias REPO=santruster/rag-odoo-gke ./scripts/bootstrap-gcp.sh
#
# Idempotent: whatever already exists is left as is. Run it again safely.
# The budget alert is created by hand (see docs/despliegue.md).
set -euo pipefail

: "${PROJECT_ID:?set PROJECT_ID}"
: "${REPO:?set REPO, e.g. santruster/rag-odoo-gke}"
REGION="${REGION:-us-central1}"
ZONE="${ZONE:-us-central1-a}"
POOL_ID="${POOL_ID:-github-pool}"
PROVIDER_ID="${PROVIDER_ID:-github-provider}"
AR_REPO="${AR_REPO:-infra-cloud-template}"
TFSTATE_BUCKET="gs://${PROJECT_ID}-tfstate"
ARTIFACTS_BUCKET="gs://${PROJECT_ID}-rag-artifacts"

PROJECT_NUMBER=$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')
[ -n "$PROJECT_NUMBER" ] || { echo "cannot read project $PROJECT_ID" >&2; exit 1; }
PRINCIPAL="principalSet://iam.googleapis.com/projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${POOL_ID}/attribute.repository/${REPO}"

CI_SA="ci-artifact-writer@${PROJECT_ID}.iam.gserviceaccount.com"
DEPLOY_SA="ci-deployer@${PROJECT_ID}.iam.gserviceaccount.com"
RUNTIME_SA="rag-runtime@${PROJECT_ID}.iam.gserviceaccount.com"
NODE_SA="${PROJECT_NUMBER}-compute@developer.gserviceaccount.com"

ensure_sa() {
  local name="$1" display="$2"
  gcloud iam service-accounts describe "${name}@${PROJECT_ID}.iam.gserviceaccount.com" \
    --project="$PROJECT_ID" >/dev/null 2>&1 && return 0
  gcloud iam service-accounts create "$name" --project="$PROJECT_ID" --display-name="$display"
}

ensure_bucket() {
  local bucket="$1"
  gcloud storage buckets describe "$bucket" >/dev/null 2>&1 && return 0
  gcloud storage buckets create "$bucket" --project="$PROJECT_ID" \
    --location="$REGION" --uniform-bucket-level-access
}

echo "== APIs (1-2 min the first time)"
gcloud services enable --project="$PROJECT_ID" \
  iam.googleapis.com iamcredentials.googleapis.com sts.googleapis.com \
  cloudresourcemanager.googleapis.com storage.googleapis.com compute.googleapis.com \
  artifactregistry.googleapis.com container.googleapis.com billingbudgets.googleapis.com

echo "== Buckets"
ensure_bucket "$TFSTATE_BUCKET"
gcloud storage buckets update "$TFSTATE_BUCKET" --versioning --format=none
ensure_bucket "$ARTIFACTS_BUCKET"

echo "== Artifact Registry ${AR_REPO}"
gcloud artifacts repositories describe "$AR_REPO" --project="$PROJECT_ID" --location="$REGION" >/dev/null 2>&1 \
  || gcloud artifacts repositories create "$AR_REPO" --project="$PROJECT_ID" \
       --location="$REGION" --repository-format=docker

echo "== Workload Identity Federation (GitHub OIDC, only ${REPO})"
gcloud iam workload-identity-pools describe "$POOL_ID" --project="$PROJECT_ID" --location=global >/dev/null 2>&1 \
  || gcloud iam workload-identity-pools create "$POOL_ID" --project="$PROJECT_ID" \
       --location=global --display-name="GitHub Actions"
gcloud iam workload-identity-pools providers describe "$PROVIDER_ID" --project="$PROJECT_ID" \
  --location=global --workload-identity-pool="$POOL_ID" >/dev/null 2>&1 \
  || gcloud iam workload-identity-pools providers create-oidc "$PROVIDER_ID" --project="$PROJECT_ID" \
       --location=global --workload-identity-pool="$POOL_ID" \
       --issuer-uri="https://token.actions.githubusercontent.com" \
       --attribute-mapping="google.subject=assertion.sub,attribute.repository=assertion.repository" \
       --attribute-condition="assertion.repository=='${REPO}'"
WIP=$(gcloud iam workload-identity-pools providers describe "$PROVIDER_ID" --project="$PROJECT_ID" \
  --location=global --workload-identity-pool="$POOL_ID" --format='value(name)')

# A provider left over from an earlier class may only admit ANOTHER repo: GitHub
# then gets "rejected by the attribute condition" and the CI auth step fails.
# Never rewrite it silently (it could lock out that other repo): stop and explain.
CONDITION=$(gcloud iam workload-identity-pools providers describe "$PROVIDER_ID" --project="$PROJECT_ID" \
  --location=global --workload-identity-pool="$POOL_ID" --format='value(attributeCondition)')
if [[ "$CONDITION" != *"'${REPO}'"* ]]; then
  echo "ERROR: provider ${PROVIDER_ID} does not admit ${REPO}. Current condition:" >&2
  echo "  ${CONDITION}" >&2
  echo "Fix it (list every repo that still needs it), then run this script again:" >&2
  echo "  gcloud iam workload-identity-pools providers update-oidc ${PROVIDER_ID} --location=global \\" >&2
  echo "    --workload-identity-pool=${POOL_ID} --project=${PROJECT_ID} \\" >&2
  echo "    --attribute-condition=\"assertion.repository in ['${REPO}']\"" >&2
  exit 1
fi

echo "== Service accounts"
ensure_sa ci-artifact-writer "CI image publisher"
ensure_sa ci-deployer "CI terraform + helm deployer"
ensure_sa rag-runtime "rag-api and jobs (GCS artifacts)"

echo "== CI publisher: push images only"
gcloud artifacts repositories add-iam-policy-binding "$AR_REPO" --project="$PROJECT_ID" \
  --location="$REGION" --member="serviceAccount:${CI_SA}" \
  --role=roles/artifactregistry.writer --format=none

echo "== Deployer: terraform (network, GKE, WI binding) + helm"
for role in roles/compute.admin roles/container.admin roles/iam.serviceAccountUser roles/iam.serviceAccountAdmin; do
  gcloud projects add-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:${DEPLOY_SA}" \
    --role="$role" --condition=None --format=none
done
gcloud storage buckets add-iam-policy-binding "$TFSTATE_BUCKET" \
  --member="serviceAccount:${DEPLOY_SA}" --role=roles/storage.objectAdmin --format=none
# PostgreSQL backups (destroy.yml dumps, deploy.yml restores) live in the artifacts bucket.
gcloud storage buckets add-iam-policy-binding "$ARTIFACTS_BUCKET" \
  --member="serviceAccount:${DEPLOY_SA}" --role=roles/storage.objectAdmin --format=none

echo "== GitHub OIDC may impersonate both CI accounts"
for sa in "$CI_SA" "$DEPLOY_SA"; do
  gcloud iam service-accounts add-iam-policy-binding "$sa" --project="$PROJECT_ID" \
    --role=roles/iam.workloadIdentityUser --member="$PRINCIPAL" --format=none
done

echo "== Runtime: read/write only the artifacts bucket"
gcloud storage buckets add-iam-policy-binding "$ARTIFACTS_BUCKET" \
  --member="serviceAccount:${RUNTIME_SA}" --role=roles/storage.objectAdmin --format=none
# gcsfs reads the bucket metadata (storage.buckets.get), which objectAdmin does not include.
gcloud storage buckets add-iam-policy-binding "$ARTIFACTS_BUCKET" \
  --member="serviceAccount:${RUNTIME_SA}" --role=roles/storage.legacyBucketReader --format=none

echo "== GKE nodes (default compute SA): pull images, write logs and metrics"
gcloud artifacts repositories add-iam-policy-binding "$AR_REPO" --project="$PROJECT_ID" \
  --location="$REGION" --member="serviceAccount:${NODE_SA}" \
  --role=roles/artifactregistry.reader --format=none
for role in roles/logging.logWriter roles/monitoring.metricWriter; do
  gcloud projects add-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:${NODE_SA}" \
    --role="$role" --condition=None --format=none
done

echo "== GitHub repository variables (${REPO})"
gh variable set GCP_PROJECT_ID --repo "$REPO" --body "$PROJECT_ID"
gh variable set GCP_REGION --repo "$REPO" --body "$REGION"
gh variable set GCP_ZONE --repo "$REPO" --body "$ZONE"
gh variable set AR_REPOSITORY --repo "$REPO" --body "$AR_REPO"
gh variable set GCP_WORKLOAD_IDENTITY_PROVIDER --repo "$REPO" --body "$WIP"
gh variable set GCP_SERVICE_ACCOUNT --repo "$REPO" --body "$CI_SA"
gh variable set GCP_DEPLOY_SERVICE_ACCOUNT --repo "$REPO" --body "$DEPLOY_SA"
gh variable set ARTIFACTS_BUCKET --repo "$REPO" --body "$ARTIFACTS_BUCKET"

echo
echo "OK. Provider: $WIP"
gh variable list --repo "$REPO"
