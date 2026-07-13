"""
run_ingest_sample.py  (TEST / SUMMARY HARNESS -- not application logic)
-----------------------------------------------------------------------
Runs the EXISTING ingestion workflow for a fixed, curated set of exactly 10
source files under raw/WebTrusteeReports/, one after another, and prints a full
processing + row-count summary.

It reuses the real pipeline functions unchanged:
  glue_jobs/ingest_extract_load.process_one_file  (download -> extract all rows
  -> per-row LLM map -> validate -> insert/reject -> file log -> audit parquet)

It does NOT modify schemas or application logic. It only DELETEs nothing, adds
nothing permanent -- it selects 10 keys, calls the real per-file processor, and
reads row counts straight from the database (keyed by this run's load_batch_id).

Config comes from the same environment variables the Glue job uses. A dev/test
environment gate must pass before anything runs.
"""

import json
import os
import sys
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "glue_jobs"))

from src import schema_reader, s3_utils, tracking  # noqa: E402
from src.config import build_config  # noqa: E402
from src.db_utils import connect  # noqa: E402
import ingest_extract_load as ingest  # noqa: E402

SAFE_ENVIRONMENTS = {"development", "dev", "test", "testing", "local"}
AWS_REGION = os.environ.get("AWS_S3_REGION", "us-east-1")  # S3/DB region (Bedrock uses llm_region)

# Curated 10 supported source files (small, feasible), covering PDF + multi-row
# CSV across 5 deals under the single available trustee (BNY). Chosen instead of
# the lexicographic first-10 because those total ~24,600 rows = ~24,600 per-row
# Bedrock calls; this set exercises the same code paths at a feasible scale.
PREFIX = "raw/WebTrusteeReports/BNY/2026-07-06_18-06-30/"
SELECTED_KEYS = [
    PREFIX + "CIFC Funding 2015-IV, Ltd. CLO/SDF  Notes.csv",
    PREFIX + "CIFC Funding 2015-IV, Ltd. CLO/SDF Accounts.csv",
    PREFIX + "CIFC Funding 2015-IV, Ltd. CLO/SDF Test Results.csv",
    PREFIX + "CIFC Funding 2017-V, Ltd/SDF  Notes.csv",
    PREFIX + "CIFC Funding 2017-V, Ltd/SDF Accounts.csv",
    PREFIX + "CIFC Funding 2018-IV, Ltd. (CLO)/SDF  Notes.csv",
    PREFIX + "CIFC Funding 2018-IV, Ltd. (CLO)/SDF Test Results.csv",
    PREFIX + "CIFC Funding 2022-II, Ltd/SDF Accounts.csv",
    PREFIX + "GoldenTree Loan Management US CLO 1, Ltd/GoldenTree_Loan_Management_US_CLO_1,_Ltd_rpt_01_may_2026_Payment_Report.PDF",
    PREFIX + "CIFC Funding 2022-II, Ltd/CIFC_Funding_2022-II,_Ltd._rpt_23_jun_2026_Notice_Please_Read.PDF",
]


def _all_tables(conn, schema):
    with conn.cursor() as cur:
        cur.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema=%s AND table_type='BASE TABLE' ORDER BY table_name;",
            (schema,),
        )
        return [r[0] for r in cur.fetchall()]


def _count(conn, schema, table, where="", params=()):
    with conn.cursor() as cur:
        cur.execute(f'SELECT count(*) FROM "{schema}"."{table}" {where};', params)
        return cur.fetchone()[0]


def _has_column(conn, schema, table, column):
    with conn.cursor() as cur:
        cur.execute(
            "SELECT 1 FROM information_schema.columns "
            "WHERE table_schema=%s AND table_name=%s AND column_name=%s;",
            (schema, table, column),
        )
        return cur.fetchone() is not None


def main() -> None:
    config = build_config(ingest._resolve_args())
    schema = config.db_schema
    environment = os.environ.get("TARGET_ENVIRONMENT", "").strip().lower()
    started = datetime.now(timezone.utc)
    run_id = os.environ.get("JOB_RUN_ID") or f"sample-{started.strftime('%Y%m%d-%H%M%S')}"
    config.glue_job_run_id = run_id
    load_batch_id = f"{config.job_name}-{run_id}"

    print("=" * 78)
    print("WEB TRUSTEE INGESTION -- 10-FILE SAMPLE RUN")
    print(f"  Environment   : {environment or '(unset)'}")
    print(f"  AWS region    : {AWS_REGION} (S3/DB) | Bedrock region: {config.llm_region}")
    print(f"  S3 bucket     : {config.raw_files_bucket}")
    print(f"  S3 prefix     : {config.raw_files_prefix}")
    print(f"  DB host       : {config.db_host}")
    print(f"  DB name       : {config.db_name}")
    print(f"  DB schema     : {schema}")
    print(f"  Job command   : python glue_jobs/ingest_extract_load.py (per-file: process_one_file)")
    print(f"  Job name      : {config.job_name}")
    print(f"  Run ID        : {run_id}")
    print(f"  Load batch id : {load_batch_id}")
    print(f"  LLM model     : {config.llm_model_id}")
    print("  Selected 10 S3 keys:")
    for i, k in enumerate(SELECTED_KEYS, 1):
        print(f"    {i:>2}. {k}")
    print("=" * 78)

    if len(SELECTED_KEYS) != 10:
        print("STOP: selection is not exactly 10 files.")
        sys.exit(1)
    if environment not in SAFE_ENVIRONMENTS:
        print(f"STOP: environment {environment or '(unset)'!r} is not dev/test.")
        sys.exit(2)

    conn = connect(config, region=AWS_REGION)
    try:
        schema_map = schema_reader.read_schema(conn, schema=schema)
        schema_text = schema_reader.schema_for_prompt(schema_map)
        if not schema_map:
            print("STOP: no schema tables found."); sys.exit(1)

        tables = _all_tables(conn, schema)
        before = {t: _count(conn, schema, t) for t in tables}

        # ---- process the 10 files sequentially via the REAL processor ----
        tracking.start_load_control(conn, load_batch_id, config.job_name, run_id, started)
        conn.commit()

        file_metas = []
        for i, key in enumerate(SELECTED_KEYS, 1):
            print(f"\n--- FILE {i}/10: {key}")
            meta = ingest.process_one_file(
                conn, config, schema_map, schema_text,
                {"key": key, "size": 0}, load_batch_id, AWS_REGION,
            )
            file_metas.append({"num": i, "key": key, "meta": meta})
            print(f"    -> status={meta['status']} type={meta.get('file_type')} "
                  f"read={meta['row_count_extracted']} inserted={meta['row_count_inserted']} "
                  f"rejected={meta['row_count_rejected']} trustee={meta.get('trustee_name')}")

        counts = {"seen": 10,
                  "processed": sum(1 for f in file_metas if f["meta"]["status"] == "success"),
                  "skipped": sum(1 for f in file_metas if f["meta"]["status"] == "skipped"),
                  "failed": sum(1 for f in file_metas if f["meta"]["status"] not in ("success", "skipped"))}
        overall = "success" if counts["failed"] == 0 else "partial"
        tracking.finish_load_control(conn, load_batch_id, overall, counts, datetime.now(timezone.utc))
        conn.commit()

        after = {t: _count(conn, schema, t) for t in tables}

        # ---- per-table rows written BY THIS RUN (keyed by load_batch_id) ----
        per_table_inserted = {}
        for t in tables:
            if _has_column(conn, schema, t, "load_batch_id"):
                per_table_inserted[t] = _count(conn, schema, t, "WHERE load_batch_id=%s", (load_batch_id,))
            else:
                per_table_inserted[t] = 0

        rejected_by_table = {}
        with conn.cursor() as cur:
            cur.execute(
                f'SELECT COALESCE(target_table, \'(unmapped)\'), count(*) '
                f'FROM "{schema}".rejected_record WHERE load_batch_id=%s GROUP BY 1 ORDER BY 1;',
                (load_batch_id,),
            )
            for tbl, n in cur.fetchall():
                rejected_by_table[tbl] = n

        # ---- rejection detail rows for this run ----
        with conn.cursor() as cur:
            cur.execute(
                f'SELECT source_file_name, source_s3_key, target_table, rejection_type, rejected_reason '
                f'FROM "{schema}".rejected_record WHERE load_batch_id=%s ORDER BY source_file_name LIMIT 200;',
                (load_batch_id,),
            )
            rejection_detail = [
                {"file": r[0], "s3_key": r[1], "table": r[2], "type": r[3], "reason": r[4]}
                for r in cur.fetchall()
            ]

        # ---- file_ingestion_log rows for this run (incl. ZIP inner files) ----
        with conn.cursor() as cur:
            cur.execute(
                f'SELECT source_file_name, source_s3_key, file_type, status, '
                f'row_count_extracted, row_count_inserted, row_count_rejected, '
                f'llm_mapping_status, error_message '
                f'FROM "{schema}".file_ingestion_log WHERE load_batch_id=%s ORDER BY file_ingestion_log_id;',
                (load_batch_id,),
            )
            ingestion_log = [
                {"file": r[0], "s3_key": r[1], "type": r[2], "status": r[3],
                 "read": r[4], "inserted": r[5], "rejected": r[6],
                 "llm_status": r[7], "error": r[8]}
                for r in cur.fetchall()
            ]

        # ---- verification: source_system + Trustee Name actually written ----
        provenance = {}
        for t in tables:
            if per_table_inserted.get(t, 0) > 0 and _has_column(conn, schema, t, "source_system"):
                has_tn = _has_column(conn, schema, t, "Trustee Name")
                tn_expr = ', "Trustee Name"' if has_tn else ", NULL"
                with conn.cursor() as cur:
                    cur.execute(
                        f'SELECT DISTINCT source_system{tn_expr} FROM "{schema}"."{t}" '
                        f'WHERE load_batch_id=%s;', (load_batch_id,))
                    provenance[t] = [tuple(r) for r in cur.fetchall()]

        result = {
            "job_name": config.job_name, "run_id": run_id, "load_batch_id": load_batch_id,
            "start": started.isoformat(), "end": datetime.now(timezone.utc).isoformat(),
            "environment": environment, "tables": tables,
            "before": before, "after": after,
            "per_table_inserted": per_table_inserted, "rejected_by_table": rejected_by_table,
            "rejection_detail": rejection_detail, "ingestion_log": ingestion_log,
            "provenance": provenance,
            "files": [{"num": f["num"], "key": f["key"], "meta": f["meta"]} for f in file_metas],
        }
        out_path = os.path.join(os.environ.get("SUMMARY_DIR", "."), "ingest_sample_result.json")
        with open(out_path, "w", encoding="utf-8") as fh:
            json.dump(result, fh, indent=2, default=str)
        print(f"\nWROTE SUMMARY JSON -> {out_path}")
        print("DONE.")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
