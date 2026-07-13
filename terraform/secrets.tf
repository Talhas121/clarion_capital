# secrets.tf
# Database credentials live in AWS Secrets Manager.
#
# Two cases:
#   - use_existing_db = true  -> the secret already exists; we only reference its
#                                ARN (var.existing_db_secret_arn). Nothing created.
#   - use_existing_db = false -> we create a new secret for the new Aurora cluster.
#
# The LLM secret (var.llm_secret_arn) is assumed to already exist and is only
# referenced by IAM, so it is not created here.

# Random password for a newly created DB (only when we create a new DB).
resource "random_password" "db" {
  count   = var.use_existing_db ? 0 : 1
  length  = 20
  special = true
}

# The secret container for a new DB.
resource "aws_secretsmanager_secret" "db" {
  count       = var.use_existing_db ? 0 : 1
  name        = var.db_secret_name
  description = "Aurora PostgreSQL credentials for ${var.project_name}"
}

# The secret value: standard username/password JSON that Glue can read.
resource "aws_secretsmanager_secret_version" "db" {
  count     = var.use_existing_db ? 0 : 1
  secret_id = aws_secretsmanager_secret.db[0].id
  secret_string = jsonencode({
    username = var.db_username
    password = random_password.db[0].result
    host     = try(aws_rds_cluster.this[0].endpoint, "")
    port     = 5432
    dbname   = var.db_name
  })
}

# A single, provider-agnostic way for the rest of the config to reference the
# active DB secret ARN, whether existing or newly created.
locals {
  active_db_secret_arn = var.use_existing_db ? var.existing_db_secret_arn : try(aws_secretsmanager_secret.db[0].arn, "")
}
