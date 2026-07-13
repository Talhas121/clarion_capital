# outputs.tf
# Handy values printed after `terraform apply`. Useful for running the Glue job
# and for debugging.

output "raw_files_bucket" {
  description = "Bucket holding raw report files."
  value       = aws_s3_bucket.raw_files.bucket
}

output "glue_scripts_bucket" {
  description = "Bucket holding the uploaded Glue script."
  value       = aws_s3_bucket.glue_scripts.bucket
}

output "glue_job_name" {
  description = "Name of the Glue ingest/extract/load job."
  value       = aws_glue_job.ingest_extract_load.name
}

output "glue_role_arn" {
  description = "IAM role ARN Glue uses."
  value       = aws_iam_role.glue.arn
}

output "active_db_host" {
  description = "Database host the Glue job will connect to (existing or new)."
  value       = local.active_db_host
}

output "active_db_name" {
  description = "Database name the Glue job will connect to."
  value       = local.active_db_name
}

output "active_db_secret_arn" {
  description = "Secrets Manager ARN used for DB credentials."
  value       = local.active_db_secret_arn
  sensitive   = true
}

output "metadata_output_s3_path" {
  description = "Where Glue writes run metadata Parquet files."
  value       = var.metadata_output_s3_path
}

output "created_new_database" {
  description = "True if Terraform created a new Aurora cluster this run."
  value       = local.make_new_db == 1
}
