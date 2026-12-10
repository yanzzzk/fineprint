output "service_url" {
  description = "Public HTTPS address of the app (empty until deploy_service is true)."
  value       = var.deploy_service ? google_cloud_run_v2_service.app[0].uri : ""
}

output "image_repo" {
  description = "Artifact Registry path to push images to."
  value       = local.image_repo
}

output "build_service_account" {
  description = "Identity Cloud Build runs as."
  value       = google_service_account.build.id
}

output "runtime_service_account" {
  description = "Identity the Cloud Run service runs as."
  value       = google_service_account.runtime.email
}

output "build_source_bucket" {
  description = "Bucket where source is staged for Cloud Build."
  value       = google_storage_bucket.build_source.name
}

output "reports_bucket" {
  description = "Private bucket holding stored reports."
  value       = google_storage_bucket.reports.name
}

output "deployer_email" {
  description = "CI deployer identity (empty unless enable_ci_deployer is true)."
  value       = var.enable_ci_deployer ? google_service_account.deployer[0].email : ""
}
