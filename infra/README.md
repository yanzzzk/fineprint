# Infrastructure

FinePrint runs on Google Cloud. Everything here is reproducible from an empty
project with one command.

```
                 HTTPS
   Browser ───────────────▶  Cloud Run service "fineprint"
                              container · 0–2 instances · non-root
                                │            │              │
                 reads API key  │            │ reports      │ model calls
                                ▼            ▼              ▼
                        Secret Manager   Cloud Storage   Claude / OpenAI API
                                         (private,
                                          30-day expiry)

   Source ──▶ Cloud Build ──▶ Artifact Registry ──▶ Cloud Run pulls the image
```

| Path | What it is |
| --- | --- |
| `terraform/` | All cloud resources: APIs, image repository, identities and their permissions, reports bucket, the Cloud Run service |
| `scripts/provision.sh` | First-time setup: Terraform → image build → Terraform |
| `scripts/deploy.sh` | Release a new version to the existing service, then smoke-test it |
| `scripts/smoke_test.sh` | End-to-end check of a running instance (used locally and in CI) |
| `scripts/set_api_key.sh` | Put a model API key into Secret Manager (hidden prompt) |
| `scripts/destroy.sh` | Remove everything |
| `../cloudbuild.yaml` | The image build that runs on Cloud Build |
| `../Dockerfile` | Multi-stage, non-root production image |

## Deploy from scratch

Prerequisites: the `gcloud` CLI (signed in, with Application Default
Credentials), Terraform ≥ 1.5, and a Google Cloud project with billing enabled.
No local Docker is needed: images are built by Cloud Build.

```bash
gcloud auth login
gcloud auth application-default login

# 1. (optional) store the model API key; skip this to run in demo mode.
#    You are prompted for it; add --from-env to take it from your local .env.
PROJECT_ID=my-project ./infra/scripts/set_api_key.sh fineprint-llm-key

# 2. create everything and deploy
PROJECT_ID=my-project LLM_PROVIDER=openai LLM_SECRET_ID=fineprint-llm-key \
  ./infra/scripts/provision.sh
```

`provision.sh` prints the public URL and runs the smoke test against it. It is
safe to re-run. `LLM_PROVIDER` can be `claude` (secret holds an Anthropic API
key), `openai` (secret holds an OpenAI API key), `vertex` (Claude through
Vertex AI, no key), or `demo` (no model, keyword heuristic).

## Release a new version

```bash
PROJECT_ID=my-project ./infra/scripts/deploy.sh      # or: make deploy
```

This builds an image tagged with the git commit, rolls it out as a new Cloud
Run revision and smoke-tests the live URL. Cloud Run only shifts traffic once
the new revision passes its startup probe, so a broken build never serves
users. The GitLab pipeline runs the same script from its manual `deploy-production` job.

**Roll back** by redeploying an earlier tag without rebuilding:

```bash
VERSION=<earlier-tag> SKIP_BUILD=1 PROJECT_ID=my-project ./infra/scripts/deploy.sh
```

## Design decisions

- **Scale to zero.** `min_instance_count = 0` and CPU billed only during
  requests: an idle deployment costs nothing except a few cents of storage.
- **Bounded spend.** `max_instances` (default 2) caps compute. The app enforces
  a per-visitor hourly limit and a per-container daily cap on analyses, so the
  worst-case daily model bill is `max_instances × daily_analysis_cap` analyses.
- **No long-lived keys.** The service runs as its own service account. The
  model API key lives only in Secret Manager; Terraform references the secret
  by name and never reads its value, so the key is absent from the repository,
  the Terraform state and the build logs.
- **Least privilege.** The runtime identity can read that one secret and
  read/write objects in the one reports bucket. The build identity can push to
  the one image repository. Neither has project-wide roles beyond log writing
  and reading build sources.
- **Private, expiring data.** Reports include the uploaded text, so the bucket
  blocks public access and deletes objects after `report_retention_days`
  (default 30).
- **Terraform owns shape, the pipeline owns versions.** The service ignores
  image changes in Terraform, so `terraform apply` never rolls back a release.
- **Remote state.** Terraform state is stored in a versioned bucket
  (`<project>-fineprint-tfstate`), not on a laptop.

## Operations

```bash
# recent logs (structured JSON, one line per request, with a request id)
gcloud run services logs read fineprint --region us-central1 --limit 50

# errors only
gcloud logging read 'resource.labels.service_name="fineprint" AND severity>=ERROR' --limit 20

# switch model backend or raise limits: change the variables, re-run provision.sh
LLM_PROVIDER=demo PROJECT_ID=my-project ./infra/scripts/provision.sh
```

Every response carries an `X-Request-ID` header; the same id is in the log line
for that request, which makes a user report traceable.

## Tear down

```bash
PROJECT_ID=my-project ./infra/scripts/destroy.sh
```

Removes the service, images, reports bucket and identities. The API key secret
and the Terraform state bucket are left in place on purpose; delete them by
hand if you no longer need them.
