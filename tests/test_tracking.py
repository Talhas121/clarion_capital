"""
test_tracking.py
----------------
Checks the tracking helpers (file_ingestion_log, load_control) and the
idempotency check, all against a FAKE DB connection.
"""

from datetime import datetime, timezone

from src import tracking


def test_already_processed_true_when_success_row_exists(fake_conn):
    # If a matching 'success' row exists, the file counts as already processed.
    conn, cursor = fake_conn(fetchone=(1,))
    assert tracking.already_processed(conn, "hash123") is True

    # The check must be parameterized with the hash (no string building).
    args, _ = cursor.execute.call_args
    assert args[1] == ("hash123",)


def test_already_processed_false_when_no_row(fake_conn):
    # No matching success row -> not processed yet -> should be re-processed.
    conn, _cursor = fake_conn(fetchone=None)
    assert tracking.already_processed(conn, "newhash") is False


def test_start_load_control_inserts_running_row(fake_conn):
    # Starting a run should insert an opening load_control row with status running.
    conn, cursor = fake_conn()
    now = datetime.now(timezone.utc)
    tracking.start_load_control(conn, "batch1", "job1", "run1", now)

    sql = cursor.execute.call_args.args[0]
    assert "load_control" in sql
    assert "INSERT" in sql.upper()
    assert "running" in sql


def test_finish_load_control_updates_counts(fake_conn):
    # Finishing a run should UPDATE load_control with the final counts/status.
    conn, cursor = fake_conn()
    counts = {"seen": 3, "processed": 2, "skipped": 0, "failed": 1}
    tracking.finish_load_control(conn, "batch1", "partial", counts, datetime.now(timezone.utc))

    sql, params = cursor.execute.call_args.args[0], cursor.execute.call_args.args[1]
    assert "UPDATE" in sql.upper()
    assert "load_control" in sql
    assert "partial" in params      # status is passed as a parameter
    assert "batch1" in params       # batch id is passed as a parameter


def test_log_file_inserts_into_file_ingestion_log(fake_conn):
    # A per-file result should insert one row into file_ingestion_log.
    conn, cursor = fake_conn()
    record = {
        "source_system": "BNY",
        "source_file_name": "example.csv",
        "source_s3_key": "raw/bny/example.csv",
        "load_batch_id": "batch1",
        "file_sha256": "hash123",
        "file_type": "csv",
        "status": "success",
        "row_count_extracted": 3,
        "row_count_inserted": 2,
        "row_count_rejected": 1,
        "unmapped_field_count": 0,
        "llm_mapping_status": "ok",
    }
    tracking.log_file(conn, record)

    sql, params = cursor.execute.call_args.args[0], cursor.execute.call_args.args[1]
    assert "file_ingestion_log" in sql
    assert "INSERT" in sql.upper()
    assert "example.csv" in params
    assert "success" in params


def test_log_file_sql_excludes_metadata_parquet_column(fake_conn):
    # The removed column must NOT appear in the INSERT (it is not in the DB table).
    conn, cursor = fake_conn()
    tracking.log_file(conn, {"source_file_name": "x.csv", "status": "success"})

    sql = cursor.execute.call_args.args[0]
    assert "metadata_parquet_s3_path" not in sql
    # The number of columns and value placeholders must match (no orphaned column).
    assert sql.count("%s") == 14


def test_log_file_with_missing_optional_fields_does_not_break(fake_conn):
    # A sparse record (most fields missing) must still insert without error; the
    # missing values default via .get() and the removed column is never referenced.
    conn, cursor = fake_conn()
    tracking.log_file(conn, {"status": "failed", "error_message": "boom"})

    sql, params = cursor.execute.call_args.args[0], cursor.execute.call_args.args[1]
    assert "metadata_parquet_s3_path" not in sql
    assert "failed" in params
    assert "boom" in params
    assert len(params) == 14        # every column still bound, none dropped/added
