# Shared settings for the infra scripts. Sourced, not executed.
#
# Everything is configurable through the environment:
#   PROJECT_ID  Google Cloud project             (default: gcloud's current project)
#   REGION      Cloud Run / registry region      (default: us-central1)
#   SERVICE     base name of every resource      (default: fineprint)
#   VERSION     image tag for this release       (default: short git commit)

PROJECT_ID="${PROJECT_ID:-$(gcloud config get-value project 2>/dev/null || true)}"
REGION="${REGION:-us-central1}"
SERVICE="${SERVICE:-fineprint}"

if [ -z "$PROJECT_ID" ]; then
  echo "Set PROJECT_ID (or run: gcloud config set project <id>)." >&2
  exit 2
fi

if [ -z "${VERSION:-}" ]; then
  VERSION="$(git rev-parse --short HEAD 2>/dev/null || date +%Y%m%d%H%M%S)"
  # Uncommitted changes get their own tag so a tag always names one exact build.
  if ! git diff --quiet HEAD 2>/dev/null; then
    VERSION="${VERSION}-$(date +%H%M%S)"
  fi
fi

IMAGE="${REGION}-docker.pkg.dev/${PROJECT_ID}/${SERVICE}/${SERVICE}:${VERSION}"
BUILD_ACCOUNT="projects/${PROJECT_ID}/serviceAccounts/${SERVICE}-build@${PROJECT_ID}.iam.gserviceaccount.com"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

say() { printf '\n==> %s\n' "$*"; }

# Build the image on Cloud Build (no local Docker needed) and push it to
# Artifact Registry. Retries once or twice: right after the build identity is
# created, its permissions can take a minute to become effective.
build_image() {
  say "Building ${IMAGE}"
  local attempt
  for attempt in 1 2 3; do
    if gcloud builds submit "$ROOT" \
      --project "$PROJECT_ID" \
      --config "$ROOT/cloudbuild.yaml" \
      --service-account "$BUILD_ACCOUNT" \
      --gcs-source-staging-dir "gs://${PROJECT_ID}-${SERVICE}-build/source" \
      --substitutions "_IMAGE=${IMAGE},_VERSION=${VERSION}"; then
      return 0
    fi
    [ "$attempt" = 3 ] && break
    echo "Build did not start or failed (attempt ${attempt}/3); retrying in 45s..." >&2
    sleep 45
  done
  echo "Image build failed." >&2
  return 1
}

service_url() {
  gcloud run services describe "$SERVICE" --project "$PROJECT_ID" --region "$REGION" \
    --format 'value(status.url)' 2>/dev/null
}
