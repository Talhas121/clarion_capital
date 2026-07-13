# variables.tf
# Every input the pipeline needs. Real values are unknown right now, so
# terraform.tfvars.example uses XYZ placeholders that you replace later.

# ----------------------------------------------------------------------------
# General project settings
# ----------------------------------------------------------------------------
variable "aws_region" {
  description = "AWS region where everything is created."
  type        = string
  default     = "us-east-1"
}

variable "project_name" {
  description = "Short name used for tagging and naming resources."
  type        = string
  default     = "clarion"
}

variable "environment" {
  description = "Deployment environment, e.g. dev / test / prod."
  type        = string
  default     = "dev"
}

# ----------------------------------------------------------------------------
# S3 buckets and paths
# ----------------------------------------------------------------------------
variable "raw_files_bucket_name" {
  description = "S3 bucket that holds the raw report files (already exists; referenced, not created for real deployments)."
  type        = string
  default     = "clarion-raw-ingestion-059314539891"
}

variable "raw_files_prefix" {
  description = "Folder/prefix inside the raw bucket to read from, e.g. raw/."
  type        = string
  default     = "raw/"
}

variable "metadata_output_s3_path" {
  description = "S3 path where Glue writes run metadata as Parquet."
  type        = string
  default     = "s3://clarion-raw-ingestion-059314539891/audit/"
}

variable "glue_scripts_bucket_name" {
  description = "S3 bucket that holds the Glue job Python scripts."
  type        = string
  default     = "clarion-glue-scripts-059314539891"
}

variable "glue_temp_s3_path" {
  description = "S3 path Glue uses for temporary files."
  type        = string
  default     = "s3://clarion-raw-ingestion-059314539891/glue/temp/"
}

# ----------------------------------------------------------------------------
# Database target: existing vs new
# ----------------------------------------------------------------------------
variable "use_existing_db" {
  description = "When true, use an existing Aurora PostgreSQL database instead of creating a new one."
  type        = bool
  default     = true
}

variable "existing_db_host" {
  description = "Existing Aurora PostgreSQL writer/cluster endpoint."
  type        = string
  default     = "clo-automation.cluster-cbu6zhlkffil.us-east-1.rds.amazonaws.com"
}

variable "existing_db_port" {
  description = "Existing Aurora PostgreSQL port."
  type        = number
  default     = 5432
}

variable "existing_db_name" {
  description = "Existing Aurora PostgreSQL database name."
  type        = string
  default     = "clo_automation_bronze"
}

# We reference the existing database credentials ONLY by Secrets Manager ARN.
# We never store or hardcode the DB username/password. Terraform uses this ARN
# for IAM permissions; Glue/Python use it at runtime to fetch the credentials.
variable "existing_db_secret_arn" {
  description = "Secrets Manager ARN containing username/password for the existing Aurora PostgreSQL database."
  type        = string
  default     = "arn:aws:secretsmanager:us-east-1:059314539891:secret:rds!cluster-131e1fca-8d88-4f53-8fbb-86040240d155-FBQACJ"
}

variable "create_new_db" {
  description = "If true, allow Terraform to create a new Aurora cluster (only used when use_existing_db=false)."
  type        = bool
  default     = false
}

variable "db_cluster_identifier" {
  description = "Identifier for a newly created Aurora cluster."
  type        = string
  default     = ""
}

variable "db_name" {
  description = "Database name to create in a new Aurora cluster."
  type        = string
  default     = ""
}

variable "db_username" {
  description = "Master username for a new Aurora cluster."
  type        = string
  default     = ""
}

variable "db_secret_name" {
  description = "Secrets Manager name to create/manage for a new DB."
  type        = string
  default     = ""
}

variable "db_instance_class" {
  description = "Instance class for the new Aurora writer instance."
  type        = string
  default     = "db.t3.medium"
}

# ----------------------------------------------------------------------------
# Networking (only needed for a new DB or private Glue connections)
# ----------------------------------------------------------------------------
variable "vpc_id" {
  description = "VPC id used for the DB and Glue networking."
  type        = string
  default     = ""
}

variable "db_subnet_ids" {
  description = "Subnet ids for the Aurora DB subnet group."
  type        = list(string)
  default     = []
}

variable "private_subnet_ids" {
  description = "Private subnet ids used by Glue connections."
  type        = list(string)
  default     = []
}

variable "security_group_ids" {
  description = "Security group ids allowing Glue to reach Aurora."
  type        = list(string)
  default     = []
}

# ----------------------------------------------------------------------------
# Glue job settings
# ----------------------------------------------------------------------------
variable "glue_job_name" {
  description = "Name of the Glue ingest/extract/load job."
  type        = string
  default     = "webtrustee-ingest-extract-load"
}

variable "glue_role_name" {
  description = "Name of the IAM role Glue assumes."
  type        = string
  default     = "webtrustee-glue-role"
}

# ----------------------------------------------------------------------------
# LLM settings
# ----------------------------------------------------------------------------
# This project uses Amazon Bedrock with the Qwen3 235B A22B 2507 model to map
# extracted file values to existing brz_webtrustee tables/columns.
# The model is used ONLY for mapping. It never writes to the DB and never runs SQL.
variable "llm_provider" {
  description = "LLM provider. This project uses Amazon Bedrock."
  type        = string
  default     = "bedrock"
}

variable "llm_model_id" {
  description = "Bedrock model id used for table/column mapping (Qwen3 235B A22B 2507)."
  type        = string
  default     = "qwen.qwen3-235b-a22b-2507-v1:0"
}

variable "llm_region" {
  description = "Bedrock region for the Qwen model. IMPORTANT: the actual region may need to change depending on which region has this model enabled for your AWS account. Do NOT use us-east-1 for this model unless you explicitly change it later."
  type        = string
  default     = "us-east-2"
}

variable "llm_temperature" {
  description = "Sampling temperature. 0.0 gives the most deterministic mapping."
  type        = number
  default     = 0.0
}

variable "llm_max_tokens" {
  description = "Maximum tokens the model may return."
  type        = number
  default     = 4096
}

variable "llm_top_p" {
  description = "Nucleus sampling top_p. Low value keeps output focused/consistent."
  type        = number
  default     = 0.1
}

variable "llm_timeout_seconds" {
  description = "Timeout (seconds) for a single Bedrock call."
  type        = number
  default     = 120
}

variable "llm_secret_arn" {
  description = "Secrets Manager ARN for an LLM API key (not needed for Bedrock IAM auth; kept for flexibility)."
  type        = string
  default     = ""
}

# ----------------------------------------------------------------------------
# Additional stack inputs (declared so terraform.tfvars validates cleanly)
# ----------------------------------------------------------------------------
# NOTE: Several of these are environment/ops knobs for a fuller Clarion CLO
# stack. They are declared here (with safe defaults) so the provided
# terraform.tfvars has no "undeclared variable" warnings. Not all of them are
# wired to resources in this POC yet — see the TODOs in the summary.

variable "aws_account_id" {
  description = "AWS account id (used for naming/ARN construction)."
  type        = string
  default     = "059314539891"
}

variable "aws_cli_profile" {
  description = "Local AWS CLI profile name used when running Terraform."
  type        = string
  default     = "clarion059"
}

# The raw source bucket ALREADY EXISTS. It should be referenced, not created.
variable "source_bucket" {
  description = "Existing S3 bucket that holds the raw source files."
  type        = string
  default     = "clarion-raw-ingestion-059314539891"
}

variable "source_base_prefix" {
  description = "Base prefix under the source bucket, e.g. raw/WebTrusteeReports/. Source-system folders are discovered dynamically below this."
  type        = string
  default     = "raw/WebTrusteeReports/"
}

variable "bucket_layout" {
  description = "How raw files are laid out under the base prefix (POC: 'one')."
  type        = string
  default     = "one"
}

variable "raw_bucket_prefix" {
  description = "Name prefix for the raw ingestion bucket."
  type        = string
  default     = "clarion-raw-ingestion-059314539891"
}

variable "schema_name" {
  description = "Single PostgreSQL schema used by the pipeline."
  type        = string
  default     = "brz_webtrustee"
}

# ---- Networking knobs ----
variable "vpc_mode" {
  description = "Whether to create a new VPC or use an existing one."
  type        = string
  default     = "create"
}

variable "publicly_accessible" {
  description = "Whether resources should be publicly accessible."
  type        = bool
  default     = false
}

variable "egress_mode" {
  description = "Outbound network mode, e.g. vpc_endpoints."
  type        = string
  default     = "vpc_endpoints"
}

variable "vpc_cidr" {
  description = "CIDR block for a newly created VPC."
  type        = string
  default     = "10.20.0.0/16"
}

# ---- Optional new-DB-mode knobs (NOT used when use_existing_db = true) ----
variable "cluster_identifier" {
  description = "Aurora cluster identifier (only for optional new-db mode)."
  type        = string
  default     = "clo-automation"
}

variable "database_name" {
  description = "Database name (only for optional new-db mode)."
  type        = string
  default     = "clo_automation_bronze"
}

variable "master_username" {
  description = "Master username (only for optional new-db mode). Never a password."
  type        = string
  default     = "clarion_admin"
}

variable "pg_version" {
  description = "PostgreSQL major version for a new cluster."
  type        = string
  default     = "16"
}

variable "acu_min" {
  description = "Aurora Serverless v2 minimum ACUs."
  type        = number
  default     = 0
}

variable "acu_max" {
  description = "Aurora Serverless v2 maximum ACUs."
  type        = number
  default     = 16
}

variable "multi_az" {
  description = "Whether a new cluster is multi-AZ."
  type        = bool
  default     = false
}

# ---- Ops knobs ----
variable "env" {
  description = "Environment name, e.g. dev."
  type        = string
  default     = "dev"
}

variable "name_prefix" {
  description = "Prefix applied to resource names."
  type        = string
  default     = "clarion"
}

variable "kms" {
  description = "KMS handling mode, e.g. create."
  type        = string
  default     = "create"
}

variable "deploy_mode" {
  description = "Deploy mode hint, e.g. apply. This project never runs apply for you."
  type        = string
  default     = "apply"
}
