# WebTrusteeReports — Simplified Glue + Terraform Data Pipeline (POC)

A **simple proof-of-concept** pipeline that reads raw report files from S3,
extracts values, asks an LLM which database table/column each value belongs to,
validates that answer, and loads the data into a single Aurora PostgreSQL schema:
`brz_webtrustee`.

> New to the project? Read the design doc first:
> [`docs/simplified_pipeline_design.md`](docs/simplified_pipeline_design.md)
> and the diagram [`docs/simplified_pipeline_architecture.mmd`](docs/simplified_pipeline_architecture.mmd).

---

## 1. Project overview

- **Terraform** builds/wires the AWS infrastructure (S3, IAM, Glue, optional Aurora).
- **Glue** reads raw files, extracts values, and loads them into Aurora.
- **An LLM** proposes the field → table/column mapping (we never fully trust it).
- **Our code** validates the mapping against the real schema before inserting.
- **Tracking** happens in Aurora tables **and** as Parquet metadata files in S3.

Everything lives in **one** schema: `brz_webtrustee` (lowercase, no quotes needed).
There are no staging/core/ref schemas, no SCD2, no CDC, no foreign keys — on purpose.

---

## 2. Architecture summary

```
Terraform -> AWS infra -> (existing Aurora OR new Aurora) -> brz_webtrustee schema
Glue: read S3 file -> extract -> read live schema -> LLM mapping -> validate
      -> insert into brz_webtrustee.* -> log file_ingestion_log/load_control
      -> write run metadata Parquet to S3
```

See the [design document](docs/simplified_pipeline_design.md) for the full picture.

---

## 3. Folder structure

```
Clarion/
  docs/
    simplified_pipeline_design.md        # plain-language design (read first)
    simplified_pipeline_architecture.mmd # Mermaid diagram
  terraform/
    providers.tf variables.tf main.tf outputs.tf terraform.tfvars.example
    s3.tf iam.tf glue.tf rds.tf secrets.tf networking.tf
  db/schema/
    WebTrusteeReports.sql                # idempotent schema (safe to re-run)
  glue_jobs/
    db_setup.py                          # creates the schema/tables
    ingest_extract_load.py               # the main Glue job
  src/
    config.py s3_utils.py db_utils.py schema_reader.py file_extractors.py
    llm_mapper.py mapping_validator.py aurora_writer.py metadata_writer.py tracking.py
  prompts/
    llm_table_mapping_prompt.txt         # strict LLM instructions (JSON only)
  README.md
  requirements.txt
```

---

## 4. Prerequisites

- An AWS account and credentials configured (`aws configure`).
- [Terraform](https://developer.hashicorp.com/terraform/downloads) >= 1.3.
- Python 3.10+ for running the DB setup / local testing.
- **Amazon Bedrock** access to the mapping model (see below).

### LLM mapping model (Amazon Bedrock)

The LLM mapping step uses **Amazon Bedrock Qwen3 235B A22B 2507**. Configure it
in `terraform.tfvars`:

```hcl
llm_provider        = "bedrock"
llm_model_id        = "qwen.qwen3-235b-a22b-2507-v1:0"
llm_region          = "us-east-2"
llm_temperature     = 0.0
llm_max_tokens      = 4096
llm_top_p           = 0.1
llm_timeout_seconds = 120
```

Notes:
- Your AWS account must have **Bedrock model access enabled** for
  *Qwen3 235B A22B 2507*.
- The `llm_region` must be a region that **supports this Qwen model** for your
  account. `us-east-2` is a placeholder default — do not use `us-east-1` for this
  model unless you explicitly change it.
- If Bedrock calls fail, check **(1) model access**, **(2) IAM permissions**
  (`bedrock:InvokeModel` / `bedrock:InvokeModelWithResponseStream`), and
  **(3) the region**.
- Qwen is used **only** to suggest table/column mappings. It never writes to the
  database and never generates SQL — the Python validation layer decides what is
  inserted.

Install Python dependencies (for local runs / db_setup):

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

---

## 5. Update terraform.tfvars (replace the XYZ placeholders)

```powershell
cd terraform
Copy-Item terraform.tfvars.example terraform.tfvars
notepad terraform.tfvars   # replace every XYZ / placeholder with real values
```

Key decisions in `terraform.tfvars`:

- **Use an existing database** (default, and what this project is configured for):
  ```hcl
  use_existing_db        = true
  existing_db_host       = "clo-automation.cluster-cbu6zhlkffil.us-east-1.rds.amazonaws.com"
  existing_db_port       = 5432
  existing_db_name       = "clo_automation_bronze"
  existing_db_secret_arn = "arn:aws:secretsmanager:us-east-1:059314539891:secret:rds!cluster-131e1fca-8d88-4f53-8fbb-86040240d155-FBQACJ"
  ```
  Terraform will **not** create or modify any Aurora cluster.

  About `existing_db_secret_arn`:
  - This is a **Secrets Manager ARN** (not a secret name).
  - **Terraform** uses this ARN to grant the Glue role
    `secretsmanager:GetSecretValue` + `secretsmanager:DescribeSecret`.
  - **Glue / Python** use this ARN at runtime to fetch the DB username/password.
  - **Never** hardcode the DB username or password in code or tfvars.

- **Create a new database** instead (optional new-db mode):
  ```
  use_existing_db = false
  create_new_db   = true
  cluster_identifier / database_name / master_username / networking = ...
  ```

> Guardrail: `use_existing_db` and `create_new_db` must not both be `true`
> (Terraform will stop with a clear error if they are).

---

## 6. Terraform setup commands (Windows PowerShell)

```powershell
cd terraform
terraform init          # download providers
terraform plan          # preview what will be created (review carefully)
terraform apply         # create/wire the infrastructure
```

Useful outputs after apply:

```powershell
terraform output glue_job_name
terraform output raw_files_bucket
terraform output active_db_host
terraform output metadata_output_s3_path
```

> This project never runs destructive Terraform. It does not drop databases or
> production tables. Review `terraform plan` before every `apply`.

---

## 7. Create the database schema (run once)

The schema file is **idempotent** — safe to run repeatedly, never drops anything.

Set connection details, then run the setup script:

```powershell
# AWS profile + region for the Secrets Manager call that fetches DB credentials.
$env:AWS_PROFILE   = "clarion059"
$env:AWS_REGION    = "us-east-1"

$env:DB_HOST       = "clo-automation.cluster-cbu6zhlkffil.us-east-1.rds.amazonaws.com"
$env:DB_PORT       = "5432"
$env:DB_NAME       = "clo_automation_bronze"
$env:DB_SCHEMA     = "brz_webtrustee"
# Reference the DB credentials by Secrets Manager ARN. The AWS region for the
# secret call is taken automatically from the ARN (us-east-1 here).
$env:DB_SECRET_ARN = "arn:aws:secretsmanager:us-east-1:059314539891:secret:rds!cluster-131e1fca-8d88-4f53-8fbb-86040240d155-FBQACJ"

python .\glue_jobs\db_setup.py
```

This creates the `brz_webtrustee` schema, the business tables, and the
tracking tables.

> You can also run the SQL directly with `psql`:
> `psql "host=... dbname=... user=... " -f db\schema\WebTrusteeReports.sql`

### 7a. Create ONLY the `file_ingestion_log` table

If you want to create just the one tracking table (and nothing else), use the
focused script `scripts/create_one_table.py`. It runs only a small idempotent SQL
block — it does **not** run the full schema and does **not** create any other
tables or drop anything.

```powershell
cd D:\Clarion

$env:AWS_PROFILE="clarion059"
$env:AWS_REGION="us-east-1"

$env:DB_HOST="clo-automation.cluster-cbu6zhlkffil.us-east-1.rds.amazonaws.com"
$env:DB_PORT="5432"
$env:DB_NAME="clo_automation_bronze"
$env:DB_SECRET_ARN="arn:aws:secretsmanager:us-east-1:059314539891:secret:rds!cluster-131e1fca-8d88-4f53-8fbb-86040240d155-FBQACJ"
$env:SCHEMA_NAME="brz_webtrustee"

python scripts/create_one_table.py
```

On success it prints:
`SUCCESS: table brz_webtrustee.file_ingestion_log exists (created or already present).`

Verify it yourself with this query:

```sql
SELECT table_schema, table_name
FROM information_schema.tables
WHERE table_schema = 'brz_webtrustee'
  AND table_name = 'file_ingestion_log';
```

> Note: the Aurora endpoint is private (`publicly_accessible = false`), so run
> this from a host that can reach the DB (a bastion / EC2 in the VPC). From a
> laptop outside the VPC the connection will time out.

---

## 8. Deploy / run the Glue ingest job

Terraform already uploads `glue_jobs/ingest_extract_load.py` to the Glue scripts
bucket and creates the job. To re-upload after editing the script:

```powershell
aws s3 cp .\glue_jobs\ingest_extract_load.py `
  s3://<glue_scripts_bucket>/scripts/ingest_extract_load.py
```

Glue needs the extra Python libraries. When creating/updating the job, add:

```
--additional-python-modules psycopg2-binary,openpyxl,pypdf,pyarrow
```

Start a run:

```powershell
aws glue start-job-run --job-name (terraform -chdir=terraform output -raw glue_job_name)
```

Watch it:

```powershell
aws glue get-job-runs --job-name <glue_job_name> --max-items 1
```

Logs are in CloudWatch Logs under `/aws-glue/`.

---

## 9. How the job behaves

For each file under `s3://<raw_files_bucket>/<raw_files_prefix>`:

1. Download + SHA256 hash.
2. **Skip** if that hash already loaded successfully (idempotency).
3. Extract values (CSV / XLSX / PDF).
4. Read the live `brz_webtrustee` schema.
5. Send values + schema to the LLM; get JSON mapping.
6. **Validate** the mapping (real tables/columns/types only).
7. Insert accepted rows (delete-and-reload per file).
8. Write rejected/unmapped values to `rejected_record`.
9. Update `file_ingestion_log` + `load_control`.
10. Write run metadata Parquet to S3.

One bad file does not stop the run; it is logged and the job continues.

---

## 10. How to check the S3 audit Parquet metadata

Metadata is written under `metadata_output_s3_path` (the **audit** location),
**one Parquet file per processed source file**, organized by source system:

```
s3://clarion-raw-ingestion-059314539891/audit/<source_system>/<source_file_name_without_extension>_<short_file_hash>.parquet
```

- `source_system` comes from the bank/source folder under
  `raw/WebTrusteeReports/` (the first folder after `source_base_prefix`).
- Each source file gets its **own** audit Parquet file (no single shared file).
- The `<short_file_hash>` (first 8 chars of the file SHA256) stops two files with
  the same name (in different sub-folders) from overwriting each other.
- This audit file helps you debug exactly what happened for that one file.

Examples:

| Source file | Audit Parquet |
|-------------|---------------|
| `raw/WebTrusteeReports/BNY/report1.csv` | `audit/BNY/report1_abc12345.parquet` |
| `raw/WebTrusteeReports/DeutscheBank/monthly/report2.xlsx` | `audit/DeutscheBank/report2_def67890.parquet` |
| `raw/WebTrusteeReports/DodgeBank/reports/file3.pdf` | `audit/DodgeBank/file3_<hash>.parquet` |

If the source system cannot be inferred, the file is written under `audit/UNKNOWN/`.

List and download:

```powershell
aws s3 ls s3://clarion-raw-ingestion-059314539891/audit/ --recursive --profile clarion059
aws s3 cp s3://clarion-raw-ingestion-059314539891/audit/BNY/report1_abc12345.parquet .\report1.parquet --profile clarion059
```

Inspect locally:

```powershell
python -c "import pandas as pd; print(pd.read_parquet('report1.parquet'))"
```

---

## 11. How to check Aurora tracking tables

```sql
-- per-file results
SELECT source_file_name, status, row_count_inserted, row_count_rejected, processed_at
FROM brz_webtrustee.file_ingestion_log
ORDER BY processed_at DESC;

-- per-run summary
SELECT load_batch_id, status, files_seen, files_processed, files_failed, ended_at
FROM brz_webtrustee.load_control
ORDER BY created_at DESC;

-- values that could not be trusted / mapped
SELECT source_file_name, target_table, rejected_reason, unmapped_fields
FROM brz_webtrustee.rejected_record
ORDER BY created_at DESC;
```

---

## 12. Safety and constraints (important)

- Uses **only** the `brz_webtrustee` schema. No other schemas are created.
- The LLM returns **JSON only** — it never generates SQL or touches the database.
- All LLM output is **validated** against the real schema before any insert.
- **No foreign keys**: missing fields don't reject a whole row; unmapped values
  go to `unmapped_fields` / `rejected_record`.
- Schema SQL is **idempotent and additive** — it never drops schemas/tables/data.
- Terraform never runs destructive commands and never creates a new DB when
  `use_existing_db = true`.
- This is a **POC**. Keep it simple; harden before any production use.

---

## 13. Where to change things

| I want to... | Edit this |
|--------------|-----------|
| Add/rename a table or column | `db/schema/WebTrusteeReports.sql` (+ re-run db_setup) |
| Change what the LLM is told | `prompts/llm_table_mapping_prompt.txt` |
| Add a table for the LLM to target | just add it to `db/schema/WebTrusteeReports.sql` — `schema_reader` discovers it automatically (only `TRACKING_TABLES` are excluded) |
| Tighten validation rules | `src/mapping_validator.py` |
| Support a new file type | `src/file_extractors.py` |
| Use a different LLM provider | `src/llm_mapper.py` (`_call_bedrock`) |
| Change infra / variables | `terraform/*.tf` and `terraform.tfvars` |
