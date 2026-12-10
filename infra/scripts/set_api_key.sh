#!/usr/bin/env bash
# Store a model API key in Secret Manager without it touching disk, shell
# history, Terraform state or the repository.
#
#   PROJECT_ID=my-project ./infra/scripts/set_api_key.sh [secret-name]
#
# You are prompted for the key (input is hidden). Then deploy with it:
#   LLM_PROVIDER=openai LLM_SECRET_ID=fineprint-llm-key ./infra/scripts/provision.sh
set -euo pipefail
source "$(dirname "$0")/lib.sh"

SECRET="${1:-${SERVICE}-llm-key}"

printf 'API key for %s (input hidden): ' "$SECRET" >&2
IFS= read -rs KEY
echo >&2
[ -n "$KEY" ] || { echo "No key entered." >&2; exit 1; }

if gcloud secrets describe "$SECRET" --project "$PROJECT_ID" >/dev/null 2>&1; then
  printf '%s' "$KEY" | gcloud secrets versions add "$SECRET" --project "$PROJECT_ID" --data-file=-
else
  printf '%s' "$KEY" | gcloud secrets create "$SECRET" --project "$PROJECT_ID" \
    --replication-policy automatic --data-file=-
fi
unset KEY
echo "Stored as secret '${SECRET}' in ${PROJECT_ID}."
