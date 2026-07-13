"""
test_terraform_config.py
------------------------
Static checks on the Terraform files (no Terraform CLI needed). These confirm
the existing-DB-by-ARN configuration is present and the old secret-name usage is
gone. We only read the files as text.
"""

import os

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))

REAL_ARN = "arn:aws:secretsmanager:us-east-1:059314539891:secret:rds!cluster-131e1fca-8d88-4f53-8fbb-86040240d155-FBQACJ"

# The full set of Glue arguments the job must receive.
REQUIRED_GLUE_ARGS = [
    "--SOURCE_BUCKET", "--SOURCE_BASE_PREFIX", "--BUCKET_LAYOUT", "--SCHEMA_NAME",
    "--METADATA_OUTPUT_S3_PATH",
    "--DB_HOST", "--DB_PORT", "--DB_NAME", "--DB_SECRET_ARN",
    "--LLM_PROVIDER", "--LLM_MODEL_ID", "--LLM_REGION",
    "--LLM_TEMPERATURE", "--LLM_MAX_TOKENS", "--LLM_TOP_P", "--LLM_TIMEOUT_SECONDS",
]


def _read(rel_path: str) -> str:
    with open(os.path.join(ROOT, rel_path), "r", encoding="utf-8") as f:
        return f.read()


# ---- terraform.tfvars -----------------------------------------------------

def test_tfvars_uses_secret_arn_not_name():
    tf = _read("terraform/terraform.tfvars")
    assert "existing_db_secret_arn" in tf
    assert "existing_db_secret_name" not in tf   # old name must be gone
    assert REAL_ARN in tf                        # the actual ARN is documented


def test_tfvars_uses_existing_db():
    tf = _read("terraform/terraform.tfvars")
    assert "use_existing_db" in tf and "true" in tf
    assert 'existing_db_host       = "clo-automation.cluster-cbu6zhlkffil.us-east-1.rds.amazonaws.com"' in tf
    assert 'existing_db_name       = "clo_automation_bronze"' in tf


def test_tfvars_points_at_clo_automation_db():
    # The DB target must be the clo-automation / clo_automation_bronze database,
    # not the clarion-aurora one.
    tf = _read("terraform/terraform.tfvars")
    assert 'existing_db_secret_arn = "arn:aws:secretsmanager:us-east-1:059314539891:secret:rds!cluster-131e1fca-8d88-4f53-8fbb-86040240d155-FBQACJ"' in tf
    # The clarion-aurora database must be gone entirely.
    assert "clarion-aurora" not in tf
    assert 'existing_db_name       = "clarion"' not in tf
    assert 'database_name      = "clarion"' not in tf
    assert "2d13d7de-4436-47a4-a4ad-554efe680a7e-fBnkJn" not in tf


def test_tfvars_source_base_prefix_is_dynamic_root():
    tf = _read("terraform/terraform.tfvars")
    assert 'source_base_prefix = "raw/WebTrusteeReports/"' in tf


def test_tfvars_schema_name_is_brz_webtrustee():
    # The pipeline schema must be the new brz_webtrustee (not the old name).
    tf = _read("terraform/terraform.tfvars")
    assert 'schema_name = "brz_webtrustee"' in tf
    assert 'schema_name = "WebTrusteeReports"' not in tf


def test_variables_schema_name_default_is_brz_webtrustee():
    v = _read("terraform/variables.tf")
    assert 'default     = "brz_webtrustee"' in v


def test_glue_passes_schema_name_argument():
    # The Glue job must receive --SCHEMA_NAME from the configured variable
    # (spacing-agnostic so terraform fmt alignment does not break the check).
    g = _read("terraform/glue.tf")
    assert "--SCHEMA_NAME" in g
    assert "var.schema_name" in g


def test_metadata_output_path_is_audit():
    # The audit Parquet base path must be the new /audit/ location, not the old one.
    tf = _read("terraform/terraform.tfvars")
    assert 'metadata_output_s3_path = "s3://clarion-raw-ingestion-059314539891/audit/"' in tf
    assert "metadata/glue-runs" not in tf

    variables = _read("terraform/variables.tf")
    assert 'default     = "s3://clarion-raw-ingestion-059314539891/audit/"' in variables


def test_glue_passes_metadata_output_path():
    g = _read("terraform/glue.tf")
    assert '"--METADATA_OUTPUT_S3_PATH" = var.metadata_output_s3_path' in g


def test_tfvars_has_no_hardcoded_password():
    # We never ASSIGN a DB password in tfvars (a comment may mention the word).
    tf = _read("terraform/terraform.tfvars").lower()
    assert "password =" not in tf
    assert "master_password" not in tf


# ---- glue.tf --------------------------------------------------------------

def test_glue_uses_db_secret_arn_not_name():
    g = _read("terraform/glue.tf")
    assert "--DB_SECRET_ARN" in g
    assert "--DB_SECRET_NAME" not in g


def test_glue_has_all_required_arguments():
    g = _read("terraform/glue.tf")
    for arg in REQUIRED_GLUE_ARGS:
        assert arg in g, f"missing Glue argument {arg}"


# ---- variables.tf ---------------------------------------------------------

def test_variables_declare_secret_arn_not_name():
    v = _read("terraform/variables.tf")
    assert 'variable "existing_db_secret_arn"' in v
    assert 'existing_db_secret_name' not in v


# ---- iam.tf ---------------------------------------------------------------

def test_iam_grants_secret_read_permissions():
    iam = _read("terraform/iam.tf")
    assert "secretsmanager:GetSecretValue" in iam
    assert "secretsmanager:DescribeSecret" in iam
    # The DB secret ARN flows in via local.active_db_secret_arn.
    assert "local.active_db_secret_arn" in iam


# ---- rds.tf: existing DB must NOT create a cluster ------------------------

def test_existing_db_mode_does_not_create_cluster():
    rds = _read("terraform/rds.tf")
    # The Aurora cluster is gated by local.make_new_db, which is 0 when
    # use_existing_db = true -> count 0 -> no cluster created.
    assert 'resource "aws_rds_cluster" "this"' in rds
    assert "count = local.make_new_db" in rds
    assert "use_existing_db" in rds
    assert "create_new_db" in rds
