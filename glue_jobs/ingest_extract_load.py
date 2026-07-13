"""
ingest_extract_load.py
----------------------
The main Glue job. It ties all the src/ helpers together into the simple flow:

  raw files in S3
    -> extract values (CSV/XLSX/PDF)
    -> read live brz_webtrustee schema from Aurora
    -> send values + schema to the LLM
    -> validate the LLM's JSON mapping
    -> insert validated rows into brz_webtrustee tables
    -> write rejected/unmapped values to rejected_record
    -> update file_ingestion_log + load_control
    -> write run metadata as Parquet to S3

Design notes:
  * One file that fails does NOT stop the whole run. We log it and move on.
  * Idempotency: files already loaded successfully (same SHA256) are skipped.
  * Even if Aurora writes fail, we still try to write failure metadata to S3.
"""

import os
import sys
import traceback
from datetime import datetime, timezone

# Make src/ importable both in Glue and locally.
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from src import aurora_writer, file_extractors, llm_mapper, mapping_validator, metadata_writer, s3_utils, schema_reader, tracking  # noqa: E402
from src.config import build_config  # noqa: E402
from src.db_utils import connect  # noqa: E402


def _resolve_args() -> dict:
    """
    Read Glue job arguments. In Glue we use awsglue.utils.getResolvedOptions.
    Locally (no awsglue) we fall back to environment variables.
    """
    # These match the --UPPER_CASE arguments set in terraform/glue.tf.
    # config.build_config() reads them case-insensitively.
    arg_keys = [
        "JOB_NAME", "JOB_RUN_ID",
        "SOURCE_BUCKET", "SOURCE_BASE_PREFIX", "BUCKET_LAYOUT", "SCHEMA_NAME",
        "METADATA_OUTPUT_S3_PATH",
        "DB_HOST", "DB_PORT", "DB_NAME", "DB_SECRET_ARN",
        "LLM_PROVIDER", "LLM_MODEL_ID", "LLM_REGION",
        "LLM_TEMPERATURE", "LLM_MAX_TOKENS", "LLM_TOP_P", "LLM_TIMEOUT_SECONDS",
    ]
    try:
        from awsglue.utils import getResolvedOptions
        # Only pass keys that were actually supplied to avoid getResolvedOptions errors.
        present = [k for k in arg_keys if f"--{k}" in sys.argv]
        return getResolvedOptions(sys.argv, present)
    except Exception:  # noqa: BLE001 - not running inside Glue
        return {k: os.environ.get(k.upper(), "") for k in arg_keys}


def _now():
    return datetime.now(timezone.utc)


def _load_batch_id(config) -> str:
    """A batch id ties one Glue run together. Use the Glue run id if available."""
    return f"{config.job_name}-{config.glue_job_run_id}"


def _process_payload(conn, config, schema_map, schema_text, source_file_name, source_s3_key,
                     data, file_sha256, source_system, trustee_name, batch_folder, load_batch_id):
    """
    Run ONE file's bytes through the normal path: extract every row -> map ->
    validate -> insert -> write the Aurora file log. Returns a small result dict
    of counts/status. Raises on extraction/processing errors so the caller can
    decide how to record the failure (one standalone file, or one ZIP entry).

    This is the exact per-file workflow used for standalone files; ZIP entries
    reuse it unchanged so nothing is duplicated.
    """
    extracted = file_extractors.extract_file(source_file_name, source_s3_key, data)
    extracted["source_system"] = source_system
    extracted["trustee_name"] = trustee_name
    file_type = extracted["file_type"]

    # One record per data row, each shaped exactly like the old single extracted
    # dict so mapping / validation / insertion are unchanged.
    row_values_list = extracted.get("rows") or [extracted.get("extracted_values", {})]

    # Map + validate EACH row independently. A bad row is recorded and skipped so
    # it cannot stop the remaining rows.
    per_row = []
    for row_values in row_values_list:
        record = {
            "source_file_name": source_file_name,
            "source_s3_key": source_s3_key,
            "source_system": source_system,
            "trustee_name": trustee_name,
            "file_type": file_type,
            "extracted_values": row_values,
        }
        try:
            mapping = llm_mapper.get_mapping(config, record, schema_text)
            result = mapping_validator.validate_mapping(mapping, schema_map)
        except Exception as row_exc:  # noqa: BLE001 - one bad row must not stop the rest
            result = {
                "accepted": [],
                "rejected": [{"target_table": None,
                              "reason": f"row mapping error: {row_exc}", "fields": {}}],
                "unmapped": [],
            }
        per_row.append((record, result))

    # Idempotency: clear this file's earlier rows ONCE per target table.
    tables_touched = {a["table"] for _, r in per_row for a in r["accepted"]}
    for table in sorted(tables_touched):
        aurora_writer.delete_previous_file_rows(conn, table, file_sha256)

    # Insert accepted + rejected rows for every row (no re-delete).
    inserted = 0
    rejected_written = 0
    unmapped_fields = 0
    tables_used = set()
    any_accepted = False
    for record, result in per_row:
        inserted += aurora_writer.insert_accepted(
            conn, result["accepted"], record, file_sha256, load_batch_id, delete_previous=False,
        )
        rejected_written += aurora_writer.insert_rejected(
            conn, result["rejected"], result["unmapped"], record, file_sha256, load_batch_id
        )
        unmapped_fields += sum(len(u.get("unmapped_fields", {})) for u in result["unmapped"])
        tables_used |= {a["table"] for a in result["accepted"]}
        any_accepted = any_accepted or bool(result["accepted"])
    conn.commit()

    llm_mapping_status = "ok" if any_accepted else "partial"
    tracking.log_file(conn, {
        "source_system": source_system,
        "source_file_name": source_file_name,
        "source_s3_key": source_s3_key,
        "batch_folder": batch_folder,
        "load_batch_id": load_batch_id,
        "file_sha256": file_sha256,
        "file_type": file_type,
        "status": "success",
        "row_count_extracted": len(row_values_list),
        "row_count_inserted": inserted,
        "row_count_rejected": rejected_written,
        "unmapped_field_count": unmapped_fields,
        "llm_mapping_status": llm_mapping_status,
    })
    conn.commit()

    return {
        "file_type": file_type,
        "row_count_extracted": len(row_values_list),
        "row_count_inserted": inserted,
        "row_count_rejected": rejected_written,
        "unmapped_field_count": unmapped_fields,
        "target_tables": tables_used,
        "llm_mapping_status": llm_mapping_status,
    }


def _process_zip(conn, config, schema_map, schema_text, zip_key, zip_name, data,
                 source_system, trustee_name, batch_folder, load_batch_id, meta):
    """
    Expand a ZIP in memory and run EACH supported inner file through the same
    per-file workflow (_process_payload), sequentially. One failing inner file is
    logged and skipped; the rest keep processing. Aggregate counts land in `meta`.

    A whole-ZIP problem (corrupted / encrypted / zip-bomb) raised by
    iter_zip_entries propagates to the caller and fails the ZIP as a whole.

    source_system / trustee_name come from the OUTER ZIP object's S3 path (the
    caller derived them from zip_key), not from the inner file names.
    """
    meta["file_type"] = "zip"
    totals = {"extracted": 0, "inserted": 0, "rejected": 0, "unmapped": 0}
    tables_used = set()
    ok = failed = unsupported = seen = 0

    for inner_name, inner_bytes in file_extractors.iter_zip_entries(data):
        seen += 1
        # Unsupported inner files are skipped with a warning (not a failure).
        if not file_extractors.is_supported_extract(inner_name):
            print(f"WARNING: ZIP '{zip_name}': skipping unsupported entry '{inner_name}'")
            unsupported += 1
            continue

        inner_key = f"{zip_key}!{inner_name}"     # keeps ZIP + inner name traceable
        inner_sha = s3_utils.sha256_of_bytes(inner_bytes)
        try:
            res = _process_payload(
                conn, config, schema_map, schema_text,
                inner_name, inner_key, inner_bytes, inner_sha,
                source_system, trustee_name, batch_folder, load_batch_id,
            )
            totals["extracted"] += res["row_count_extracted"]
            totals["inserted"] += res["row_count_inserted"]
            totals["rejected"] += res["row_count_rejected"]
            totals["unmapped"] += res["unmapped_field_count"]
            tables_used |= res["target_tables"]
            ok += 1
            print(f"  ZIP '{zip_name}' -> '{inner_name}': success "
                  f"({res['row_count_inserted']} inserted)")
        except Exception as inner_exc:  # noqa: BLE001 - one entry must not stop the ZIP
            conn.rollback()
            failed += 1
            err = f"{type(inner_exc).__name__}: {inner_exc}"
            print(f"WARNING: ZIP '{zip_name}': entry '{inner_name}' failed: {err}")
            # Record the failed inner file via the existing tracking mechanism.
            try:
                tracking.log_file(conn, {
                    "source_system": source_system,
                    "source_file_name": inner_name,
                    "source_s3_key": inner_key,
                    "batch_folder": batch_folder,
                    "load_batch_id": load_batch_id,
                    "file_sha256": inner_sha,
                    "file_type": None,
                    "status": "failed",
                    "error_message": err,
                    "llm_mapping_status": "not_run",
                })
                conn.commit()
            except Exception:  # noqa: BLE001
                conn.rollback()

    meta["row_count_extracted"] = totals["extracted"]
    meta["row_count_inserted"] = totals["inserted"]
    meta["row_count_rejected"] = totals["rejected"]
    meta["unmapped_field_count"] = totals["unmapped"]
    meta["target_tables_used"] = ",".join(sorted(tables_used))
    meta["llm_mapping_status"] = "ok" if ok else "partial"
    meta["status"] = "success" if failed == 0 else "partial"
    print(f"ZIP '{zip_name}': {ok} ok, {failed} failed, {unsupported} unsupported "
          f"(of {seen} entries)")


def process_one_file(conn, config, schema_map, schema_text, file_info, load_batch_id, region):
    """
    Process a single S3 file end-to-end. Returns a metadata dict describing what
    happened, and writes ONE audit Parquet file for this source file to S3 under
    <metadata_output_s3_path>/<source_system>/<file_stem>_<short_hash>.parquet.

    A ZIP file is expanded in memory and each supported inner file is processed
    through the same workflow (see _process_zip / _process_payload).
    """
    key = file_info["key"]
    file_name = key.rsplit("/", 1)[-1]
    # Web Trustee reports: source system is always "WebTrusteeportal" and the
    # trustee name is the first folder after raw/WebTrusteeReports/. Any other
    # source keeps the existing folder-based source system (trustee_name unused).
    web_meta = s3_utils.derive_web_trustee_metadata(key)
    if web_meta:
        source_system = web_meta["source_system"]
        trustee_name = web_meta["trustee_name"]
        if trustee_name is None:
            print(f"WARNING: no trustee folder in Web Trustee key '{key}'; "
                  f"source_system={source_system}, trustee_name=None")
    else:
        source_system = s3_utils.source_system_from_key(key, config.raw_files_prefix)
        trustee_name = None
    extension = file_name.rsplit(".", 1)[-1].lower() if "." in file_name else ""
    batch_folder = s3_utils.batch_folder_from_key(key)
    started = _now()

    meta = {
        "job_name": config.job_name,
        "job_run_id": config.glue_job_run_id,
        "load_batch_id": load_batch_id,
        "source_bucket": config.raw_files_bucket,
        "source_base_prefix": config.raw_files_prefix,
        "source_system": source_system,
        "trustee_name": trustee_name,
        "source_s3_key": key,
        "source_file_name": file_name,
        "source_file_extension": extension,
        "file_sha256": None,
        "processing_start_timestamp": started.isoformat(),
        "processing_end_timestamp": None,
        "status": "failed",
        "row_count_extracted": 0,
        "row_count_inserted": 0,
        "row_count_rejected": 0,
        "unmapped_field_count": 0,
        "llm_provider": config.llm_provider,
        "llm_model_id": config.llm_model_id,
        "llm_mapping_status": "not_run",
        "target_schema": config.db_schema,
        "target_tables_used": "",
        "error_message": None,
    }

    try:
        # 1. Download + hash for idempotency.
        data = s3_utils.download_bytes(config.raw_files_bucket, key, region=region)
        file_sha256 = s3_utils.sha256_of_bytes(data)
        meta["file_sha256"] = file_sha256

        # 2. Skip if this exact file already loaded successfully.
        if tracking.already_processed(conn, file_sha256):
            meta["status"] = "skipped"
            meta["llm_mapping_status"] = "skipped"
        elif file_extractors.detect_file_type(file_name) == "zip":
            # 3z. A ZIP: expand in memory and process each supported inner file
            # through the SAME per-file workflow (sequential, continue-on-failure).
            _process_zip(conn, config, schema_map, schema_text, key, file_name, data,
                         source_system, trustee_name, batch_folder, load_batch_id, meta)
        else:
            # 3. A standalone file: extract all rows, map, validate, insert, log.
            res = _process_payload(
                conn, config, schema_map, schema_text, file_name, key, data,
                file_sha256, source_system, trustee_name, batch_folder, load_batch_id,
            )
            meta["file_type"] = res["file_type"]
            meta["row_count_extracted"] = res["row_count_extracted"]
            meta["row_count_inserted"] = res["row_count_inserted"]
            meta["row_count_rejected"] = res["row_count_rejected"]
            meta["unmapped_field_count"] = res["unmapped_field_count"]
            meta["target_tables_used"] = ",".join(sorted(res["target_tables"]))
            meta["llm_mapping_status"] = res["llm_mapping_status"]
            meta["status"] = "success"

    except Exception as exc:  # noqa: BLE001 - one bad file must not stop the run
        conn.rollback()
        meta["status"] = "failed"
        meta["error_message"] = f"{type(exc).__name__}: {exc}"
        # Best-effort Aurora failure log (don't let logging failure crash the run).
        try:
            tracking.log_file(conn, {
                "source_system": source_system,
                "source_file_name": file_name,
                "source_s3_key": key,
                "batch_folder": batch_folder,
                "load_batch_id": load_batch_id,
                "file_sha256": meta.get("file_sha256"),
                "file_type": meta.get("file_type"),
                "status": "failed",
                "error_message": meta["error_message"],
                "llm_mapping_status": meta["llm_mapping_status"],
            })
            conn.commit()
        except Exception:  # noqa: BLE001
            conn.rollback()

    meta["processing_end_timestamp"] = _now().isoformat()

    # Write the per-file audit Parquet (best-effort, even on failure/skip).
    try:
        meta["metadata_parquet_s3_path"] = metadata_writer.write_file_metadata(
            config.metadata_output_s3_path, meta
        )
    except Exception as exc:  # noqa: BLE001 - audit write must not crash the run
        print(f"WARNING: failed to write audit metadata for {key}: {exc}")

    return meta


def main() -> None:
    args = _resolve_args()
    config = build_config(args)
    region = config.llm_region or None
    load_batch_id = _load_batch_id(config)

    print(f"Starting run {load_batch_id}")
    print(f"Reading files from s3://{config.raw_files_bucket}/{config.raw_files_prefix}")
    print(f"Audit metadata base: {config.metadata_output_s3_path}")

    counts = {"seen": 0, "processed": 0, "skipped": 0, "failed": 0}

    conn = None
    try:
        conn = connect(config, region=region)

        # Open the batch control row and read the live schema once per run.
        tracking.start_load_control(conn, load_batch_id, config.job_name, config.glue_job_run_id, _now())
        conn.commit()

        schema_map = schema_reader.read_schema(conn, schema=config.db_schema)
        schema_text = schema_reader.schema_for_prompt(schema_map)
        if not schema_map:
            raise RuntimeError(f'No tables found in schema "{config.db_schema}". Run db_setup.py first.')

        files = s3_utils.list_raw_files(config.raw_files_bucket, config.raw_files_prefix, region=region)
        counts["seen"] = len(files)
        print(f"Found {len(files)} file(s).")

        for file_info in files:
            # Each file writes its own audit Parquet inside process_one_file.
            meta = process_one_file(conn, config, schema_map, schema_text, file_info, load_batch_id, region)
            if meta["status"] == "success":
                counts["processed"] += 1
            elif meta["status"] == "skipped":
                counts["skipped"] += 1
            else:
                counts["failed"] += 1
            print(f"  {file_info['key']} -> {meta['status']}")

        overall_status = "success" if counts["failed"] == 0 else "partial"
        tracking.finish_load_control(conn, load_batch_id, overall_status, counts, _now())
        conn.commit()

    except Exception as exc:  # noqa: BLE001
        print("Run-level failure:", exc)
        traceback.print_exc()
        if conn is not None:
            try:
                conn.rollback()
                tracking.finish_load_control(conn, load_batch_id, "failed", counts, _now(), error_message=str(exc))
                conn.commit()
            except Exception:  # noqa: BLE001
                pass
    finally:
        if conn is not None:
            conn.close()

    print(f"Run {load_batch_id} finished. Counts: {counts}")


if __name__ == "__main__":
    main()
