# FinePrint on Google Cloud
#
#   Browser --HTTPS--> Cloud Run service (container, scales 0..N)
#                         |-- reads the model API key from Secret Manager
#                         |-- stores reports in a private Cloud Storage bucket
#                         '-- calls the model provider (Claude or OpenAI)
#
#   Cloud Build builds the image from the Dockerfile and pushes it to
#   Artifact Registry; Cloud Run pulls it from there.
#
# Each workload has its own identity with only the access it needs. No
# service-account key files are created anywhere.

locals {
  apis = [
    "run.googleapis.com",
    "artifactregistry.googleapis.com",
    "cloudbuild.googleapis.com",
    "secretmanager.googleapis.com",
    "storage.googleapis.com",
    "iam.googleapis.com",
    "cloudresourcemanager.googleapis.com",
  ]

  secret_env_name = {
    claude = "ANTHROPIC_API_KEY"
    openai = "OPENAI_API_KEY"
  }
  uses_secret = var.llm_secret_id != "" && contains(keys(local.secret_env_name), var.llm_provider)

  image_repo = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.images.repository_id}"

  # Plain configuration for the container. Empty values are left out so the
  # app falls back to its own defaults.
  env = { for name, value in {
    LLM_PROVIDER       = var.llm_provider
    FINEPRINT_MODEL    = var.model
    STORE_BACKEND      = "gcs"
    GCS_BUCKET         = google_storage_bucket.reports.name
    TRUSTED_PROXY_HOPS = "1" # Cloud Run appends the real client address
    DAILY_ANALYSIS_CAP = tostring(var.daily_analysis_cap)
    VERTEX_PROJECT_ID  = var.llm_provider == "vertex" ? var.project_id : ""
  } : name => value if value != "" }
}

# ------------------------------------------------------------------ APIs

resource "google_project_service" "apis" {
  for_each = toset(local.apis)

  project = var.project_id
  service = each.value

  # Other workloads in the project may rely on these; never switch them off.
  disable_on_destroy = false
}

# ------------------------------------------------------------------ images

resource "google_artifact_registry_repository" "images" {
  project       = var.project_id
  location      = var.region
  repository_id = var.name
  format        = "DOCKER"
  description   = "Container images for ${var.name}"

  # Keep storage costs flat: only the most recent images are retained.
  cleanup_policies {
    id     = "keep-recent"
    action = "KEEP"
    most_recent_versions {
      keep_count = 5
    }
  }
  cleanup_policies {
    id     = "delete-older"
    action = "DELETE"
    condition {
      older_than = "604800s" # 7 days
    }
  }

  depends_on = [google_project_service.apis]
}

# ------------------------------------------------------------------ identities

resource "google_service_account" "runtime" {
  project      = var.project_id
  account_id   = "${var.name}-run"
  display_name = "${var.name} Cloud Run runtime"

  depends_on = [google_project_service.apis]
}

resource "google_service_account" "build" {
  project      = var.project_id
  account_id   = "${var.name}-build"
  display_name = "${var.name} Cloud Build"

  depends_on = [google_project_service.apis]
}

# The build identity may push to this one repository and write its own logs.
resource "google_artifact_registry_repository_iam_member" "build_push" {
  project    = var.project_id
  location   = var.region
  repository = google_artifact_registry_repository.images.name
  role       = "roles/artifactregistry.writer"
  member     = google_service_account.build.member
}

resource "google_project_iam_member" "build_logs" {
  project = var.project_id
  role    = "roles/logging.logWriter"
  member  = google_service_account.build.member
}

# Source uploaded for a build is staged in a dedicated bucket, so the build
# identity never needs to read any other bucket in the project.
resource "google_storage_bucket" "build_source" {
  project  = var.project_id
  name     = "${var.project_id}-${var.name}-build"
  location = var.region

  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = true

  lifecycle_rule {
    action {
      type = "Delete"
    }
    condition {
      age = 7
    }
  }

  depends_on = [google_project_service.apis]
}

resource "google_storage_bucket_iam_member" "build_reads_source" {
  bucket = google_storage_bucket.build_source.name
  role   = "roles/storage.objectViewer"
  member = google_service_account.build.member
}

# ------------------------------------------------------------------ report storage

resource "google_storage_bucket" "reports" {
  project  = var.project_id
  name     = "${var.project_id}-${var.name}-reports"
  location = var.region

  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = true # reports are disposable by design

  # Reports contain the uploaded document text; do not keep them forever.
  lifecycle_rule {
    action {
      type = "Delete"
    }
    condition {
      age = var.report_retention_days
    }
  }

  depends_on = [google_project_service.apis]
}

resource "google_storage_bucket_iam_member" "runtime_reports" {
  bucket = google_storage_bucket.reports.name
  role   = "roles/storage.objectUser"
  member = google_service_account.runtime.member
}

# ------------------------------------------------------------------ model API key

# The secret already exists and its value is managed outside Terraform, so the
# key never appears in configuration, plan output or state.
data "google_secret_manager_secret" "llm_key" {
  count = local.uses_secret ? 1 : 0

  project   = var.project_id
  secret_id = var.llm_secret_id
}

resource "google_secret_manager_secret_iam_member" "runtime_reads_key" {
  count = local.uses_secret ? 1 : 0

  project   = var.project_id
  secret_id = data.google_secret_manager_secret.llm_key[0].secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = google_service_account.runtime.member
}

# Only when Claude is reached through Vertex AI: no key, just permission.
resource "google_project_iam_member" "runtime_vertex" {
  count = var.llm_provider == "vertex" ? 1 : 0

  project = var.project_id
  role    = "roles/aiplatform.user"
  member  = google_service_account.runtime.member
}

# ------------------------------------------------------------------ the service

resource "google_cloud_run_v2_service" "app" {
  count = var.deploy_service ? 1 : 0

  project  = var.project_id
  location = var.region
  name     = var.name
  ingress  = "INGRESS_TRAFFIC_ALL"

  deletion_protection = false

  template {
    service_account                  = google_service_account.runtime.email
    timeout                          = "300s" # a long report can stream for minutes
    max_instance_request_concurrency = 40

    scaling {
      min_instance_count = 0 # scale to zero: no traffic, no cost
      max_instance_count = var.max_instances
    }

    containers {
      image = var.image

      ports {
        container_port = 8080
      }

      resources {
        limits = {
          cpu    = "1"
          memory = "512Mi"
        }
        cpu_idle          = true # CPU is billed only while handling requests
        startup_cpu_boost = true
      }

      dynamic "env" {
        for_each = local.env
        content {
          name  = env.key
          value = env.value
        }
      }

      # The API key is injected from Secret Manager at start-up, never stored
      # in the service definition.
      dynamic "env" {
        for_each = local.uses_secret ? [local.secret_env_name[var.llm_provider]] : []
        content {
          name = env.value
          value_source {
            secret_key_ref {
              secret  = data.google_secret_manager_secret.llm_key[0].secret_id
              version = "latest"
            }
          }
        }
      }

      # A cold start has to import the model SDK and the storage client before
      # the port opens, so allow up to two minutes before giving up on a revision.
      startup_probe {
        http_get {
          path = "/health"
        }
        initial_delay_seconds = 1
        period_seconds        = 5
        failure_threshold     = 24
      }

      liveness_probe {
        http_get {
          path = "/health"
        }
        period_seconds = 30
      }
    }
  }

  lifecycle {
    # Terraform owns the service's shape; releases (new image tags) are rolled
    # out by infra/scripts/deploy.sh and must not be reverted by `terraform apply`.
    # `scaling` is a service-level block the API fills in with zeros; instance
    # limits are set on the template, so leaving it alone keeps plans clean.
    ignore_changes = [
      template[0].containers[0].image,
      client,
      client_version,
      scaling,
    ]

    precondition {
      condition     = var.image != ""
      error_message = "Set var.image when deploy_service is true (infra/scripts/provision.sh does this)."
    }
  }

  depends_on = [
    google_storage_bucket_iam_member.runtime_reports,
    google_secret_manager_secret_iam_member.runtime_reads_key,
  ]
}

# FinePrint is a public website: anyone may call the service.
resource "google_cloud_run_v2_service_iam_member" "public" {
  count = var.deploy_service ? 1 : 0

  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.app[0].name
  role     = "roles/run.invoker"
  member   = "allUsers"
}

# ------------------------------------------------------------------ CI deployer (optional)

# Identity for GitLab CI to release new versions: it can start builds, push
# images and update this service, and nothing else.
resource "google_service_account" "deployer" {
  count = var.enable_ci_deployer ? 1 : 0

  project      = var.project_id
  account_id   = "${var.name}-deploy"
  display_name = "${var.name} CI deployer"
}

resource "google_project_iam_member" "deployer" {
  for_each = var.enable_ci_deployer ? toset([
    "roles/run.developer",
    "roles/cloudbuild.builds.editor",
    "roles/serviceusage.serviceUsageConsumer",
  ]) : toset([])

  project = var.project_id
  role    = each.value
  member  = google_service_account.deployer[0].member
}

resource "google_service_account_iam_member" "deployer_acts_as" {
  for_each = var.enable_ci_deployer ? {
    runtime = google_service_account.runtime.name
    build   = google_service_account.build.name
  } : {}

  service_account_id = each.value
  role               = "roles/iam.serviceAccountUser"
  member             = google_service_account.deployer[0].member
}

resource "google_storage_bucket_iam_member" "deployer_uploads_source" {
  for_each = var.enable_ci_deployer ? toset([
    "roles/storage.objectAdmin",
    "roles/storage.legacyBucketReader",
  ]) : toset([])

  bucket = google_storage_bucket.build_source.name
  role   = each.value
  member = google_service_account.deployer[0].member
}
