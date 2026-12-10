variable "project_id" {
  description = "Google Cloud project to deploy into. Billing must be enabled."
  type        = string
}

variable "region" {
  description = "Region for Cloud Run, Artifact Registry and the reports bucket."
  type        = string
  default     = "us-central1"
}

variable "name" {
  description = "Base name for every resource this module creates."
  type        = string
  default     = "fineprint"

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{2,20}$", var.name))
    error_message = "name must be 3-21 lowercase letters, digits or hyphens, starting with a letter."
  }
}

variable "deploy_service" {
  description = <<-EOT
    Two-phase switch. false: create only the foundation (APIs, image repository,
    identities, bucket) so an image can be built and pushed. true: also create
    the Cloud Run service from var.image.
  EOT
  type        = bool
  default     = false
}

variable "image" {
  description = "Full image reference for the first deployment. Later releases are rolled out by infra/scripts/deploy.sh."
  type        = string
  default     = ""
}

variable "llm_provider" {
  description = "Which model backend the service uses: claude, openai, vertex or demo."
  type        = string
  default     = "demo"

  validation {
    condition     = contains(["claude", "openai", "vertex", "demo"], var.llm_provider)
    error_message = "llm_provider must be claude, openai, vertex or demo."
  }
}

variable "llm_secret_id" {
  description = <<-EOT
    Name of an existing Secret Manager secret that holds the provider API key
    (ANTHROPIC_API_KEY for claude, OPENAI_API_KEY for openai). Terraform never
    reads or stores the key itself: it only lets the service read that one secret.
    Leave empty for vertex and demo.
  EOT
  type        = string
  default     = ""
}

variable "model" {
  description = "Model id override. Empty uses the provider default (claude-opus-5-5 or gpt-4o-mini)."
  type        = string
  default     = ""
}

variable "max_instances" {
  description = "Upper bound on containers. Caps both cost and total model spend (rate limits are per container)."
  type        = number
  default     = 2
}

variable "daily_analysis_cap" {
  description = "Maximum analyses per container per day, as a budget backstop."
  type        = number
  default     = 200
}

variable "report_retention_days" {
  description = "Stored reports (which include the document text) are deleted after this many days."
  type        = number
  default     = 30
}

variable "enable_ci_deployer" {
  description = "Create a least-privilege service account that GitLab CI can use to release new versions."
  type        = bool
  default     = false
}
