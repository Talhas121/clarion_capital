# Simplified WebTrusteeReports Data Pipeline — Design (POC)

This document explains the pipeline in **plain, beginner-friendly language**.
It is written first, before any code, so everyone agrees on the design.

---

## 1. Project goal

We want a **simple proof-of-concept (POC)** data pipeline that:

1. Reads raw report files from an **S3 bucket** (CSV, XLSX, PDF).
2. **Extracts** the useful values out of each file.
3. Looks at the **real database tables** we already have in Aurora PostgreSQL
   (under one schema called `brz_webtrustee`).
4. Asks a **Large Language Model (LLM)** to decide *which extracted value
   belongs in which table and column*.
5. **Validates** the LLM's answer against the real schema (never trust it blindly).
6. **Inserts** the validated values into the `brz_webtrustee` tables.
7. **Tracks** every file it processed (success or failure).
8. **Saves job-run metadata** as a Parquet file in S3 for auditing.

We do **not** yet fully understand the trustee report domain
(BNY / Deutsche Bank / etc.), so instead of hardcoding a fixed mapping,
we let the LLM propose the mapping and we verify it in code.

> This is a POC. Keep it simple. No staging layers, no SCD2, no CDC,
> no multiple schemas, no foreign-key-heavy logic.

---

## 2. Simplified architecture (in words)

```
Terraform builds/wires the AWS infrastructure.
      |
      v
If an Aurora DB already exists -> use it. Otherwise -> create one.
      |
      v
One PostgreSQL schema is used: brz_webtrustee.
      |
      v
Glue reads raw files from S3, one at a time.
      |
      v
Glue extracts values from each file (CSV / XLSX / PDF).
      |
      v
Glue reads the live brz_webtrustee table schema from Aurora.
      |
      v
Glue sends (extracted values + schema) to the LLM.
      |
      v
LLM returns a strict JSON table/column mapping.
      |
      v
Code validates the mapping against the real schema.
      |
      v
Glue inserts the validated data into brz_webtrustee tables.
      |
      v
Glue logs the result in file_ingestion_log and load_control.
      |
      v
Glue writes job-run metadata as a Parquet file in S3.
```

---

## 3. Mermaid architecture diagram

The full diagram lives in
[`simplified_pipeline_architecture.mmd`](simplified_pipeline_architecture.mmd).
It is duplicated here so it renders inline on GitHub / VS Code:

```mermaid
flowchart TD
    TF["Terraform"]
    WIRE["Creates / wires AWS infrastructure"]
    DBDEC{"use_existing_db ?"}
    EXIST["Use existing Aurora (do NOT create new)"]
    NEW["Create new Aurora PostgreSQL cluster"]
    SCHEMA['Create / use ONE schema: brz_webtrustee']

    S3RAW[("S3 raw files bucket")]
    READ["Glue reads raw S3 files"]
    PARSE["Glue parses / extracts values"]
    READSCHEMA["Glue reads current schema from Aurora"]
    BEDROCK["Amazon Bedrock Runtime"]
    QWEN["Qwen3 235B A22B 2507 (mapping only)"]
    MAP["Model returns strict JSON mapping"]
    VALIDATE["Python validation layer decides what inserts"]
    WRITE["Write validated data into brz_webtrustee tables"]
    LOG["Log success/failure: file_ingestion_log + load_control"]
    META[("Save run metadata as Parquet in S3")]
    REJECT["brz_webtrustee.rejected_record"]

    TF --> WIRE --> DBDEC
    DBDEC -- "true" --> EXIST
    DBDEC -- "false" --> NEW
    EXIST --> SCHEMA
    NEW --> SCHEMA
    SCHEMA --> S3RAW --> READ --> PARSE --> READSCHEMA --> BEDROCK --> QWEN --> MAP --> VALIDATE --> WRITE --> LOG --> META
    VALIDATE -. "invalid / unmapped" .-> REJECT
```

---

## 4. Terraform flow

Terraform is the tool that builds and connects the AWS pieces.

What it does:

1. Creates the **S3 raw files bucket** (or points at an existing name).
2. Creates the **S3 metadata output location** (for Parquet run metadata).
3. Creates the **Glue scripts bucket** and **Glue temp location**.
4. Creates the **Glue job** and its **IAM role + policies**.
5. Grants Glue permission to use **S3, Secrets Manager, Aurora, CloudWatch Logs**,
   and the **LLM service** (e.g. Amazon Bedrock) if needed.
6. Handles the database in **two modes**:
   - `use_existing_db = true` → **do not** create Aurora; just wire Glue to the
     existing host, port, database name, and the credentials **Secrets Manager
     ARN** (`existing_db_secret_arn`).
   - `use_existing_db = false` → create a **new Aurora PostgreSQL cluster** and a
     matching secret, then wire Glue to it.

**Database credentials (existing DB):** we reference the secret only by ARN:

```
existing_db_secret_arn = "arn:aws:secretsmanager:us-east-1:059314539891:secret:rds!cluster-131e1fca-8d88-4f53-8fbb-86040240d155-FBQACJ"
```

- This is a **Secrets Manager ARN** (never a secret name, never a raw password).
- **Terraform** uses this ARN to grant the Glue role `GetSecretValue` +
  `DescribeSecret`.
- **Glue / Python** use this ARN at runtime (`get_secret_value(SecretId=arn)`) to
  read `username` / `password` and open the PostgreSQL connection.
- The DB **username/password are never hardcoded** anywhere.

> Terraform never runs destructive commands here.
> It never drops databases or production tables.

---

## 5. Glue job flow

The main Glue job is `glue_jobs/ingest_extract_load.py`. Step by step:

1. Read Glue **job arguments** (bucket names, DB target, LLM config, metadata path).
2. Connect to **S3** and list raw files under the configured prefix.
3. For **each file**:
   1. Download it and compute a **SHA256 hash**.
   2. Check `file_ingestion_log` — if this hash already loaded successfully, **skip it**.
   3. **Extract values** from the file (CSV / XLSX / PDF).
   4. Read the **live table schema** from Aurora under `brz_webtrustee`.
   5. Send **extracted values + schema** to the **LLM**.
   6. Receive the **JSON mapping**.
   7. **Validate** the mapping (real schema, real tables, real columns, value types).
   8. **Insert** validated rows into the target tables (delete-and-reload per file for idempotency).
   9. Write any **rejected / unmapped** values to `rejected_record`.
   10. Update `file_ingestion_log` and `load_control`.
   11. Write **job-run metadata** as Parquet to S3.
4. If Aurora tracking itself fails, the job **still tries** to write a failure
   metadata Parquet file to S3.

---

## 6. LLM mapping flow (Amazon Bedrock — Qwen3 235B A22B 2507)

Because we don't yet know the exact field-to-table mapping, an LLM helps. This
project calls **Amazon Bedrock Runtime** with the **Qwen3 235B A22B 2507** model
(`qwen.qwen3-235b-a22b-2507-v1:0`). The mapping path is:

```
Glue
  -> Amazon Bedrock Runtime
  -> Qwen3 235B A22B 2507
  -> JSON table/column mapping
  -> Python validation layer
  -> Aurora PostgreSQL brz_webtrustee
```

Key boundaries:
- Qwen is used **only** for mapping.
- Qwen **does not** write to the database.
- Qwen **does not** generate SQL.
- The **Python validation layer** (`mapping_validator.py`) controls what is
  actually inserted — the model output is only a suggestion.

Model settings are configurable (Terraform vars / Glue args / `src/config.py`):
`llm_model_id`, `llm_region` (**placeholder `us-east-2`**), `llm_temperature`
(`0.0`), `llm_max_tokens` (`4096`), `llm_top_p` (`0.1`), `llm_timeout_seconds`
(`120`). All Bedrock request/response handling is isolated in `src/llm_mapper.py`.

Input we give the model:

- The **extracted values** from one file.
- The **source file metadata**.
- The **available tables** and **columns** (with data types) from Aurora.

Output the model must return — **JSON only**:

```json
[
  {
    "target_schema": "brz_webtrustee",
    "target_table": "deal",
    "operation": "insert",
    "confidence": 0.88,
    "fields": { "deal_name": "Example Deal", "source_system": "BNY", "currency": "USD" }
  },
  {
    "unmapped_fields": { "unknown_field_1": "some value" },
    "reason": "No matching table or column found in provided schema"
  }
]
```

**Rules enforced by our code (not by trusting the LLM):**

- `target_schema` **must** be `"brz_webtrustee"`.
- `target_table` **must** exist in Aurora.
- Every field name **must** be a real column of that table.
- The value type must be reasonable for the column.
- Operational fields (source file name, S3 key, file hash, load batch id) are
  **added by our code**, not the LLM.
- Anything invalid is **skipped or written to `rejected_record`** — it never
  breaks the whole file.

**The LLM may NOT:** invent schemas/tables/columns, generate SQL, or touch the
database directly. It only returns JSON.

The strict wording lives in
[`prompts/llm_table_mapping_prompt.txt`](../prompts/llm_table_mapping_prompt.txt).

---

## 7. Aurora schema design (one schema only)

Everything lives in the single schema `brz_webtrustee` (lowercase, no quotes needed).

**Business tables (expanded POC target set — 21 tables):**

`party`, `deal`, `obligor`, `security`, `tranche`, `deal_account`,
`deal_party_role`, `compliance_test_definition`, `note_distribution`,
`collateral_holding`, `security_rating`, `interest_accrual`,
`amortization_cashflow`, `trade`, `compliance_test_result`, `account_balance`,
`interest_coverage_detail`, `waterfall_execution`, `rating_action`, `deal_date`,
`deal_parameter`.

The LLM chooses among **all** of these dynamically. `schema_reader` reads the
live schema and hands every business table (with its real columns) to the model;
there is **no hardcoded target list** — adding a new table to
`db/schema/WebTrusteeReports.sql` automatically makes it available.

**Tracking tables (managed by our code, never offered to the LLM):**

| Table | Purpose |
|-------|---------|
| `file_ingestion_log` | One row per file processed (status, counts, hash, audit path) |
| `load_control` | High-level control of load batches |
| `rejected_record` | Values/files/rows that were invalid or unmapped |

Design choices for the POC:

- **No foreign keys, no partitions, no SCD2.** Missing fields should not reject
  a whole row; `*_id` columns are plain `BIGINT` links, not enforced FKs.
- Every business table carries the same **operational columns** (`source_system`,
  `source_bucket`, `source_base_prefix`, `source_file_name`, `source_s3_key`,
  `batch_folder`, `file_sha256`, `load_batch_id`, `record_hash`,
  `raw_extracted_data`, `llm_mapping_json`, `source_metadata`, `created_at`,
  `updated_at`).
- The SQL file is **additive & idempotent**: `CREATE TABLE IF NOT EXISTS` plus
  `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` to top up any older tables.
- Most business columns are **nullable** (POC files often have missing values).
- Simple identity primary keys; simple non-unique indexes only where they help.
- The schema file `db/schema/WebTrusteeReports.sql` is **idempotent**
  (`CREATE ... IF NOT EXISTS`) so it is safe to re-run.

---

## 8. S3 audit Parquet metadata design

In addition to the Aurora tracking tables, the Glue job writes **one Parquet
audit file per processed source file** to S3, organized by source system (bank).
This is for external audit and debugging.

The base location comes from the Terraform variable `metadata_output_s3_path`:

```
s3://clarion-raw-ingestion-059314539891/audit/
```

Layout — one file per source file:

```
s3://clarion-raw-ingestion-059314539891/audit/<source_system>/<source_file_stem>_<short_file_hash>.parquet
```

- `source_system` is the **first folder after `source_base_prefix`** (the bank
  name), e.g. `raw/WebTrusteeReports/BNY/report1.csv` → `BNY`.
- `<source_file_stem>` is the source file name **without its extension**,
  sanitized so spaces/unsafe characters become `_`
  (`"Monthly Report 1.xlsx"` → `Monthly_Report_1`).
- `<short_file_hash>` is the **first 8 characters of the file SHA256** so two
  files with the same name (in different sub-folders) never overwrite each other.
- If the source system cannot be inferred, the file goes under `audit/UNKNOWN/`.

Examples:

| Source file | Audit Parquet |
|-------------|---------------|
| `raw/WebTrusteeReports/BNY/report1.csv` | `audit/BNY/report1_abc12345.parquet` |
| `raw/WebTrusteeReports/DeutscheBank/monthly/report2.xlsx` | `audit/DeutscheBank/report2_def67890.parquet` |
| `raw/WebTrusteeReports/DodgeBank/reports/file3.pdf` | `audit/DodgeBank/file3_<hash>.parquet` |

Each audit record includes: `job_name`, `job_run_id`, `load_batch_id`,
`source_bucket`, `source_base_prefix`, `source_system`, `source_s3_key`,
`source_file_name`, `source_file_extension`, `file_sha256`,
`processing_start_timestamp`, `processing_end_timestamp`, `status`,
`row_count_extracted`, `row_count_inserted`, `row_count_rejected`,
`unmapped_field_count`, `llm_provider`, `llm_model_id`, `llm_mapping_status`,
`target_schema`, `target_tables_used`, `error_message`, and
`metadata_parquet_s3_path`.

Tracking therefore happens in **two places**:

1. **Aurora tables** — used by the pipeline itself.
2. **S3 audit Parquet files** — one per source file, used by humans for debugging.

Even if the Aurora insert fails, the job still writes a **failure** audit Parquet
file for that source file to S3.

---

## 9. Idempotency design

Keep it simple:

- Compute a **SHA256 hash** of each file.
- If a file with the same hash already has a **successful** row in
  `file_ingestion_log`, **skip** it.
- On reprocessing, use **delete-and-reload per file** (delete previous rows tied
  to that `load_batch_id` / file, then insert fresh) so re-runs do not duplicate.
- No CDC, no SCD2, no keymaps.

---

## 10. Risks and limitations (be honest)

- **LLM mapping is a guess.** We validate structure, but a confidently-wrong
  mapping could still place a value in a plausible-but-wrong column. Confidence
  scores and `rejected_record` help, but human review is recommended for the POC.
- **PDF extraction is basic.** We pull text simply; scanned/image PDFs may yield
  little or nothing. Those are logged and rejected, not silently dropped.
- **No foreign keys** means referential integrity is not enforced — intentional
  for the POC, but not production-grade.
- **Delete-and-reload** idempotency is simple but assumes a file maps to a
  bounded set of rows.
- **Cost / latency:** one LLM call per file. Fine for a POC, revisit at scale.
- Later, once the domain is understood, replace parts of the LLM mapping with
  **deterministic rules**.

---

## 11. Windows PowerShell run commands

> Full details are in the [`README.md`](../README.md). Quick reference:

```powershell
# 1. Configure Terraform variables
cd terraform
Copy-Item terraform.tfvars.example terraform.tfvars
# edit terraform.tfvars and replace every XYZ placeholder

# 2. Provision infrastructure
terraform init
terraform plan
terraform apply

# 3. Create the database schema (run once)
python ..\glue_jobs\db_setup.py

# 4. Upload Glue code and run the ingest job (see README for exact aws commands)
```

---

## 12. What we deliberately did NOT build

- No `ref`, `core`, `stg`, `etl`, `load`, or `quarantine` schemas.
- No staging Parquet → load tables → transform_merge → core tables flow.
- No SCD2 history, no CDC, no partitioning SQL, no keymap tables.
- No migration ledger, no foreign key constraints.

Everything stays in one schema with a straight-line flow:
**raw files → parse → LLM mapping → validation → `brz_webtrustee.*` → tracking → Parquet.**
