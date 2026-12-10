#!/usr/bin/env bash
# Store a model API key in Secret Manager without it touching disk, shell
# history, Terraform state or the repository.
#
#   PROJECT_ID=my-project ./infra/scripts/set_api_key.sh [secret-name]
#   PROJECT_ID=my-project ./infra/scripts/set_api_key.sh --from-env [secret-name]
#
# You are prompted for the key (input is hidden). With --from-env the key is
# taken from OPENAI_API_KEY or ANTHROPIC_API_KEY in the local .env instead.
# Then deploy with it:
#   LLM_PROVIDER=openai LLM_SECRET_ID=fineprint-llm-key ./infra/scripts/provision.sh
set -euo pipefail
source "$(dirname "$0")/lib.sh"

SECRET="${SERVICE}-llm-key"
FROM_ENV=""
for arg in "$@"; do
  case "$arg" in
    --from-env) FROM_ENV=1 ;;
    *) SECRET="$arg" ;;
  esac
done

if [ -n "$FROM_ENV" ]; then
  # Reuse the key already saved in the local .env instead of prompting.
  KEY="$(sed -n -E 's/^(OPENAI_API_KEY|ANTHROPIC_API_KEY)=//p' "$ROOT/.env" 2>/dev/null |
    tr -d '\r' | sed -E "s/^[\"' ]+//; s/[\"' ]+\$//" | grep -v '^$' | head -1 || true)"
  [ -n "$KEY" ] || { echo "No OPENAI_API_KEY or ANTHROPIC_API_KEY value found in .env." >&2; exit 1; }
else
  printf 'Paste the API key for %s, then press Enter (input stays hidden): ' "$SECRET" >&2
  IFS= read -rs KEY
  echo >&2
  [ -n "$KEY" ] || { echo "No key entered." >&2; exit 1; }
fi
case "$KEY" in
  *[[:space:]]*) echo "The key contains whitespace; it was probably pasted twice or with extra text." >&2; exit 1 ;;
esac

if gcloud secrets describe "$SECRET" --project "$PROJECT_ID" >/dev/null 2>&1; then
  printf '%s' "$KEY" | gcloud secrets versions add "$SECRET" --project "$PROJECT_ID" --data-file=-
else
  printf '%s' "$KEY" | gcloud secrets create "$SECRET" --project "$PROJECT_ID" \
    --replication-policy automatic --data-file=-
fi
unset KEY
echo "Stored as secret '${SECRET}' in ${PROJECT_ID}."
