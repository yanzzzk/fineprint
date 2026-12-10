terraform {
  required_version = ">= 1.5, < 2.0"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 6.0"
    }
  }

  # Remote state in Cloud Storage, so the infrastructure can be managed from any
  # machine (and by CI) and survives the loss of a laptop. The bucket name is
  # supplied at init time, which keeps this file project-agnostic:
  #
  #   terraform init -backend-config="bucket=<project>-fineprint-tfstate"
  #
  # infra/scripts/provision.sh creates the bucket and runs this for you.
  backend "gcs" {
    prefix = "fineprint"
  }
}

provider "google" {
  project = var.project_id
  region  = var.region
  # Uses Application Default Credentials (`gcloud auth application-default login`).
  # No credential file or API key appears in this configuration.
}
