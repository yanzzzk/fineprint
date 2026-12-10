#!/usr/bin/env bash
# Release the current source to the existing Cloud Run service.
#
#   PROJECT_ID=my-project ./infra/scripts/deploy.sh
#
# Builds a new image, rolls it out as a new revision, waits until it serves
# traffic, then smoke-tests the live URL. The service itself (identity, limits,
# secrets, storage) is defined in infra/terraform and created once by
# provision.sh. To roll back, redeploy an earlier tag:
#
#   VERSION=<earlier-tag> SKIP_BUILD=1 ./infra/scripts/deploy.sh
set -euo pipefail
source "$(dirname "$0")/lib.sh"

if [ -z "$(service_url)" ]; then
  echo "Service '${SERVICE}' does not exist in ${PROJECT_ID}/${REGION} yet." >&2
  echo "Create the infrastructure first: ./infra/scripts/provision.sh" >&2
  exit 1
fi

if [ -z "${SKIP_BUILD:-}" ]; then
  build_image
fi

say "Deploying ${VERSION} to Cloud Run service ${SERVICE}"
gcloud run services update "$SERVICE" \
  --project "$PROJECT_ID" --region "$REGION" \
  --image "$IMAGE" --quiet

URL="$(service_url)"
say "Live at ${URL}"

if [ -z "${SKIP_SMOKE:-}" ]; then
  sh "$ROOT/infra/scripts/smoke_test.sh" "$URL"
fi
