# glue.tf
# The Glue job that does the real work. It is a Python shell / Spark job whose
# script we upload to the Glue scripts bucket. All runtime settings are passed
# as "default arguments" so the Python code can read them.
#
# The job is wired to whichever database target is active (existing or new) via
# the locals defined in rds.tf and secrets.tf.

# Upload the job script to S3 so Glue can run it.
resource "aws_s3_object" "glue_script" {
  bucket = aws_s3_bucket.glue_scripts.id
  key    = "scripts/ingest_extract_load.py"
  source = "${path.module}/../glue_jobs/ingest_extract_load.py"
  etag   = filemd5("${path.module}/../glue_jobs/ingest_extract_load.py")
}

resource "aws_glue_job" "ingest_extract_load" {
  name     = var.glue_job_name
  role_arn = aws_iam_role.glue.arn

  # Use Glue 4.0 with Python 3.
  glue_version      = "4.0"
  number_of_workers = 2
  worker_type       = "G.1X"

  command {
    name            = "glueetl"
    python_version  = "3"
    script_location = "s3://${aws_s3_bucket.glue_scripts.id}/${aws_s3_object.glue_script.key}"
  }

  # Attach the VPC connection only if it was created (private DB access).
  connections = length(aws_glue_connection.aurora) > 0 ? [aws_glue_connection.aurora[0].name] : []

  # These values are read by the Python code via getResolvedOptions().
  default_arguments = {
    "--job-language" = "python"
    "--TempDir"      = var.glue_temp_s3_path

    # Source S3 (the raw bucket already exists; we only read from it).
    "--SOURCE_BUCKET"           = var.source_bucket
    "--SOURCE_BASE_PREFIX"      = var.source_base_prefix
    "--BUCKET_LAYOUT"           = var.bucket_layout
    "--SCHEMA_NAME"             = var.schema_name
    "--METADATA_OUTPUT_S3_PATH" = var.metadata_output_s3_path

    # Database target. When use_existing_db = true these resolve to the existing
    # DB values (see locals in rds.tf / secrets.tf). Credentials are referenced
    # ONLY by Secrets Manager ARN — never a username/password here.
    "--DB_HOST"       = local.active_db_host
    "--DB_PORT"       = tostring(local.active_db_port)
    "--DB_NAME"       = local.active_db_name
    "--DB_SECRET_ARN" = local.active_db_secret_arn

    # Bedrock (Qwen3 235B A22B 2507) settings.
    "--LLM_PROVIDER"        = var.llm_provider
    "--LLM_MODEL_ID"        = var.llm_model_id
    "--LLM_REGION"          = var.llm_region
    "--LLM_TEMPERATURE"     = tostring(var.llm_temperature)
    "--LLM_MAX_TOKENS"      = tostring(var.llm_max_tokens)
    "--LLM_TOP_P"           = tostring(var.llm_top_p)
    "--LLM_TIMEOUT_SECONDS" = tostring(var.llm_timeout_seconds)
  }
}
