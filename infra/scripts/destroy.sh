#!/usr/bin/env bash
# Tear everything down: the service, images, stored reports and identities.
#
#   PROJECT_ID=my-project ./infra/scripts/destroy.sh
#
# The API key secret is not managed by Terraform and is left alone, as is the
# Terraform state bucket (delete it by hand once you no longer need the history).
set -euo pipefail
source "$(dirname "$0")/lib.sh"

TERRAFORM="${TERRAFORM:-terraform}"
cd "$ROOT/infra/terraform"

printf "Destroy every '%s' resource in project %s? Type the project id to confirm: " "$SERVICE" "$PROJECT_ID"
read -r ANSWER
[ "$ANSWER" = "$PROJECT_ID" ] || { echo "Cancelled."; exit 1; }

"$TERRAFORM" init -input=false -reconfigure -backend-config="bucket=${PROJECT_ID}-${SERVICE}-tfstate"
"$TERRAFORM" destroy -input=false \
  -var "project_id=${PROJECT_ID}" -var "region=${REGION}" -var "name=${SERVICE}"
