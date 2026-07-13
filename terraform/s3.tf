# s3.tf
# S3 buckets used by the pipeline.
# For a POC we create the buckets Terraform manages. If a bucket already exists
# and is managed elsewhere, remove the matching resource and use a data source.

# Raw files bucket: where source report files land.
resource "aws_s3_bucket" "raw_files" {
  bucket = var.raw_files_bucket_name
}

# Glue scripts bucket: where we upload the Python job code.
resource "aws_s3_bucket" "glue_scripts" {
  bucket = var.glue_scripts_bucket_name
}

# Block public access on both buckets (safe default).
resource "aws_s3_bucket_public_access_block" "raw_files" {
  bucket                  = aws_s3_bucket.raw_files.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_public_access_block" "glue_scripts" {
  bucket                  = aws_s3_bucket.glue_scripts.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# NOTE: The metadata output location (metadata_output_s3_path) and the Glue temp
# location (glue_temp_s3_path) are S3 URIs. For the POC they can live inside a
# bucket you already own. If you want Terraform to create dedicated buckets for
# them, add aws_s3_bucket resources here using the bucket names parsed from
# those paths.
