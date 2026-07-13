"""
tracking.py
-----------
Writes pipeline tracking rows into Aurora:
  * file_ingestion_log  -> one row per file processed
  * load_control        -> one row per Glue run (a "batch")

Also provides the idempotency check: has this exact file (by SHA256) already
been loaded successfully?
"""

SCHEMA = "brz_webtrustee"


def already_processed(conn, file_sha256: str) -> bool:
    """
    Return True if a file with this hash already has a 'success' row in
    file_ingestion_log. Used to skip re-processing the same file.
    """
    sql = f"""
        SELECT 1 FROM "{SCHEMA}".file_ingestion_log
        WHERE file_sha256 = %s AND status = 'success'
        LIMIT 1;
    """
    with conn.cursor() as cur:
        cur.execute(sql, (file_sha256,))
        return cur.fetchone() is not None


def start_load_control(conn, load_batch_id, job_name, glue_job_run_id, started_at) -> None:
    """Insert the opening row for this Glue run."""
    sql = f"""
        INSERT INTO "{SCHEMA}".load_control
            (load_batch_id, job_name, glue_job_run_id, status, started_at)
        VALUES (%s, %s, %s, 'running', %s);
    """
    with conn.cursor() as cur:
        cur.execute(sql, (load_batch_id, job_name, glue_job_run_id, started_at))


def finish_load_control(conn, load_batch_id, status, counts, ended_at, error_message=None) -> None:
    """
    Update the load_control row for this run with final counts and status.
    `counts` is a dict with keys: seen, processed, skipped, failed.
    """
    sql = f"""
        UPDATE "{SCHEMA}".load_control
        SET status = %s,
            files_seen = %s,
            files_processed = %s,
            files_skipped = %s,
            files_failed = %s,
            ended_at = %s,
            error_message = %s
        WHERE load_batch_id = %s;
    """
    with conn.cursor() as cur:
        cur.execute(
            sql,
            (
                status,
                counts.get("seen", 0),
                counts.get("processed", 0),
                counts.get("skipped", 0),
                counts.get("failed", 0),
                ended_at,
                error_message,
                load_batch_id,
            ),
        )


def log_file(conn, record: dict) -> None:
    """
    Insert one row into file_ingestion_log.

    `record` keys (all optional but recommended):
      source_system, source_file_name, source_s3_key, batch_folder,
      load_batch_id, file_sha256, file_type, status, row_count_extracted,
      row_count_inserted, row_count_rejected, unmapped_field_count,
      llm_mapping_status, error_message
    """
    sql = f"""
        INSERT INTO "{SCHEMA}".file_ingestion_log
            (source_system, source_file_name, source_s3_key, batch_folder,
             load_batch_id, file_sha256, file_type, status,
             row_count_extracted, row_count_inserted, row_count_rejected,
             unmapped_field_count, llm_mapping_status, error_message)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s);
    """
    with conn.cursor() as cur:
        cur.execute(
            sql,
            (
                record.get("source_system"),
                record.get("source_file_name"),
                record.get("source_s3_key"),
                record.get("batch_folder"),
                record.get("load_batch_id"),
                record.get("file_sha256"),
                record.get("file_type"),
                record.get("status"),
                record.get("row_count_extracted", 0),
                record.get("row_count_inserted", 0),
                record.get("row_count_rejected", 0),
                record.get("unmapped_field_count", 0),
                record.get("llm_mapping_status"),
                record.get("error_message"),
            ),
        )
