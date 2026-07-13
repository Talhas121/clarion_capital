# main.tf
# This file is intentionally light. The real resources are split into focused
# files for readability:
#
#   providers.tf   - provider + version config
#   variables.tf   - all input variables
#   s3.tf          - S3 buckets
#   secrets.tf     - Secrets Manager (new DB only)
#   networking.tf  - subnet group + Glue connection
#   rds.tf         - Aurora cluster (new DB only)
#   iam.tf         - Glue IAM role and policies
#   glue.tf        - the Glue job + script upload
#   outputs.tf     - useful outputs
#
# The "random" provider (used to generate a DB password for a new DB) is
# declared alongside aws in providers.tf, since a module may have only one
# required_providers block.

# Safety guardrail: a new Aurora cluster is only ever created when
# use_existing_db = false AND create_new_db = true (see rds.tf local.make_new_db).
# This check stops a confusing config where both flags are true at once.
check "db_flags_are_consistent" {
  assert {
    condition     = !(var.use_existing_db && var.create_new_db)
    error_message = "use_existing_db and create_new_db must not both be true. To use an existing DB, set create_new_db=false. To create a new DB, set use_existing_db=false."
  }
}
