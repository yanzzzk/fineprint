#!/usr/bin/env bash
# First-time setup: create the infrastructure and deploy the first version.
#
#   PROJECT_ID=my-project ./infra/scripts/provision.sh
#
# Optional, to turn on real AI analysis (otherwise the app runs in demo mode):
#   LLM_PROVIDER=openai|claude   which model backend to use
#   LLM_SECRET_ID=<name>         existing Secret Manager secret holding its API
#                                key (create it with set_api_key.sh)
#
# Terraform state is kept in a versioned Cloud Storage bucket
# (<project>-<service>-tfstate), created here on first run.
#
# Runs in two phases because the image repository must exist before an image
# can be pushed, and the image must exist before the service can start:
#   1. terraform apply   APIs, image repository, identities, reports bucket
#   2. cloud build       build and push the image
#   3. terraform apply   the Cloud Run service, made public
# Safe to re-run: Terraform only changes what differs.
set -euo pipefail
source "$(dirname "$0")/lib.sh"

TERRAFORM="${TERRAFORM:-terraform}"
command -v "$TERRAFORM" >/dev/null || {
  echo "Terraform not found. Install it or set TERRAFORM=/path/to/terraform." >&2
  exit 2
}

cd "$ROOT/infra/terraform"
VARS=(
  -var "project_id=${PROJECT_ID}"
  -var "region=${REGION}"
  -var "name=${SERVICE}"
  -var "llm_provider=${LLM_PROVIDER:-demo}"
  -var "llm_secret_id=${LLM_SECRET_ID:-}"
)

STATE_BUCKET="${PROJECT_ID}-${SERVICE}-tfstate"
if ! gcloud storage buckets describe "gs://${STATE_BUCKET}" --project "$PROJECT_ID" >/dev/null 2>&1; then
  say "Creating Terraform state bucket gs://${STATE_BUCKET}"
  gcloud storage buckets create "gs://${STATE_BUCKET}" --project "$PROJECT_ID" \
    --location "$REGION" --uniform-bucket-level-access --public-access-prevention
  gcloud storage buckets update "gs://${STATE_BUCKET}" --versioning
fi

say "Phase 1/3: foundation (APIs, registry, identities, bucket)"
"$TERRAFORM" init -input=false -reconfigure -backend-config="bucket=${STATE_BUCKET}"
"$TERRAFORM" apply -input=false -auto-approve "${VARS[@]}" -var "deploy_service=false"

say "Phase 2/3: image"
build_image

say "Phase 3/3: Cloud Run service"
"$TERRAFORM" apply -input=false -auto-approve "${VARS[@]}" \
  -var "deploy_service=true" -var "image=${IMAGE}"

URL="$("$TERRAFORM" output -raw service_url)"
say "Live at ${URL}"
sh "$ROOT/infra/scripts/smoke_test.sh" "$URL"
