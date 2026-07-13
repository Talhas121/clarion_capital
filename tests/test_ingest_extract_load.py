"""
test_ingest_extract_load.py
---------------------------
Checks the full Glue pipeline flow with EVERYTHING mocked:
  S3 (list/download), Aurora (insert/log), the LLM mapper, and Parquet writing.

We test:
  * a successful file end-to-end
  * a failed file (extraction error) is logged and does not crash the run
  * idempotency: an already-processed file is skipped
  * the run-level main() loop counts results and writes metadata
"""

from unittest.mock import MagicMock

import ingest_extract_load as ingest  # from glue_jobs/ (added to path in conftest)

# A small pretend schema the validator will use.
SCHEMA_MAP = {"deal": {"deal_name": "text", "currency": "text"}}
SCHEMA_TEXT = "deal: deal_name(text), currency(text)"

GOOD_EXTRACT = {
    "source_file_name": "example.csv",
    "source_s3_key": "raw/bny/example.csv",
    "source_system": "BNY",
    "file_type": "csv",
    "extracted_values": {"deal_name": "Example Deal", "currency": "USD"},
}

GOOD_MAPPING = [
    {
        "target_schema": "brz_webtrustee",
        "target_table": "deal",
        "operation": "insert",
        "confidence": 0.9,
        "fields": {"deal_name": "Example Deal", "currency": "USD"},
    }
]


def _patch_common(monkeypatch):
    """Mock all external calls used inside process_one_file (incl. audit write)."""
    monkeypatch.setattr(ingest.s3_utils, "download_bytes", lambda *a, **k: b"deal_name\nExample")
    monkeypatch.setattr(ingest.aurora_writer, "insert_accepted", lambda *a, **k: 1)
    monkeypatch.setattr(ingest.aurora_writer, "insert_rejected", lambda *a, **k: 0)
    # The multi-row loop clears prior rows once via delete_previous_file_rows.
    monkeypatch.setattr(ingest.aurora_writer, "delete_previous_file_rows", lambda *a, **k: None)
    monkeypatch.setattr(ingest.tracking, "log_file", lambda *a, **k: None)
    # The per-file audit Parquet write is mocked so no real S3 call happens.
    monkeypatch.setattr(ingest.metadata_writer, "write_file_metadata", lambda path, record: "s3://fake/audit/x.parquet")


def test_process_one_file_success(monkeypatch, config):
    # Happy path: file downloads, extracts, maps, validates, inserts -> success.
    _patch_common(monkeypatch)
    monkeypatch.setattr(ingest.tracking, "already_processed", lambda *a, **k: False)
    monkeypatch.setattr(ingest.file_extractors, "extract_file", lambda fn, key, data: GOOD_EXTRACT)
    monkeypatch.setattr(ingest.llm_mapper, "get_mapping", lambda cfg, ex, st: GOOD_MAPPING)

    conn = MagicMock()
    meta = ingest.process_one_file(
        conn, config, SCHEMA_MAP, SCHEMA_TEXT,
        {"key": "raw/bny/example.csv", "size": 10}, "batch1", None,
    )

    assert meta["status"] == "success"
    assert meta["row_count_inserted"] == 1
    assert meta["target_tables_used"] == "deal"
    assert meta["error_message"] is None


def test_process_one_file_success_with_mocked_bedrock(monkeypatch, config):
    # Same happy path, but we mock the Bedrock CALL (not get_mapping), so the real
    # get_mapping -> parse path runs against a fake Qwen response. No AWS touched.
    monkeypatch.setattr(ingest.s3_utils, "download_bytes", lambda *a, **k: b"deal_name\nExample")
    monkeypatch.setattr(ingest.aurora_writer, "insert_accepted", lambda *a, **k: 1)
    monkeypatch.setattr(ingest.aurora_writer, "insert_rejected", lambda *a, **k: 0)
    monkeypatch.setattr(ingest.aurora_writer, "delete_previous_file_rows", lambda *a, **k: None)
    monkeypatch.setattr(ingest.tracking, "log_file", lambda *a, **k: None)
    monkeypatch.setattr(ingest.tracking, "already_processed", lambda *a, **k: False)
    monkeypatch.setattr(ingest.file_extractors, "extract_file", lambda fn, key, data: GOOD_EXTRACT)
    monkeypatch.setattr(ingest.metadata_writer, "write_file_metadata", lambda path, record: "s3://fake/audit/x.parquet")

    # Mock only the Bedrock network call; get_mapping's real JSON parsing runs.
    fake_qwen_response = (
        '[{"target_schema": "brz_webtrustee", "target_table": "deal", '
        '"fields": {"deal_name": "Example Deal", "currency": "USD"}}]'
    )
    monkeypatch.setattr(ingest.llm_mapper, "_call_bedrock", lambda cfg, message: fake_qwen_response)

    conn = MagicMock()
    meta = ingest.process_one_file(
        conn, config, SCHEMA_MAP, SCHEMA_TEXT,
        {"key": "raw/bny/example.csv", "size": 10}, "batch1", None,
    )

    assert meta["status"] == "success"
    assert meta["target_tables_used"] == "deal"


def test_process_one_file_failure_is_logged(monkeypatch, config):
    # If extraction raises, the file is marked failed but the run continues.
    _patch_common(monkeypatch)
    monkeypatch.setattr(ingest.tracking, "already_processed", lambda *a, **k: False)

    def boom(fn, key, data):
        raise ValueError("cannot parse this file")

    monkeypatch.setattr(ingest.file_extractors, "extract_file", boom)

    conn = MagicMock()
    meta = ingest.process_one_file(
        conn, config, SCHEMA_MAP, SCHEMA_TEXT,
        {"key": "raw/bny/bad.csv", "size": 10}, "batch1", None,
    )

    assert meta["status"] == "failed"
    assert "cannot parse this file" in meta["error_message"]
    # The failure path should roll back the transaction.
    assert conn.rollback.called


def test_idempotency_already_processed_file_is_skipped(monkeypatch, config):
    # If the file's hash already loaded successfully, it must be skipped and the
    # LLM must NOT be called (we make get_mapping blow up to prove it isn't used).
    _patch_common(monkeypatch)
    monkeypatch.setattr(ingest.tracking, "already_processed", lambda *a, **k: True)

    def should_not_run(*a, **k):
        raise AssertionError("LLM should not be called for a skipped file")

    monkeypatch.setattr(ingest.llm_mapper, "get_mapping", should_not_run)

    conn = MagicMock()
    meta = ingest.process_one_file(
        conn, config, SCHEMA_MAP, SCHEMA_TEXT,
        {"key": "raw/bny/example.csv", "size": 10}, "batch1", None,
    )

    assert meta["status"] == "skipped"


def test_new_hash_is_processed(monkeypatch, config):
    # A brand-new file (not seen before) should be processed, not skipped.
    _patch_common(monkeypatch)
    monkeypatch.setattr(ingest.tracking, "already_processed", lambda *a, **k: False)
    monkeypatch.setattr(ingest.file_extractors, "extract_file", lambda fn, key, data: GOOD_EXTRACT)
    monkeypatch.setattr(ingest.llm_mapper, "get_mapping", lambda cfg, ex, st: GOOD_MAPPING)

    conn = MagicMock()
    meta = ingest.process_one_file(
        conn, config, SCHEMA_MAP, SCHEMA_TEXT,
        {"key": "raw/bny/new.csv", "size": 10}, "batch1", None,
    )
    assert meta["status"] == "success"


def test_source_system_inferred_from_folder():
    # The source system is the first folder after source_base_prefix.
    from src import s3_utils
    base = "raw/WebTrusteeReports/"
    assert s3_utils.source_system_from_key("raw/WebTrusteeReports/BNY/report1.csv", base) == "BNY"
    assert s3_utils.source_system_from_key("raw/WebTrusteeReports/DeutscheBank/monthly/report2.xlsx", base) == "DeutscheBank"
    assert s3_utils.source_system_from_key("raw/WebTrusteeReports/DodgeBank/reports/file3.pdf", base) == "DodgeBank"
    # A file directly under the base prefix (no bank folder) -> UNKNOWN.
    assert s3_utils.source_system_from_key("raw/WebTrusteeReports/loose_file.csv", base) == "UNKNOWN"


def test_process_one_file_sets_source_system_and_audit_fields(monkeypatch, config):
    # For a Web Trustee key, source_system is the constant portal name and the
    # trustee name is the first folder; the audit writer gets the configured path.
    _patch_common(monkeypatch)
    monkeypatch.setattr(ingest.tracking, "already_processed", lambda *a, **k: False)
    monkeypatch.setattr(ingest.file_extractors, "extract_file", lambda fn, key, data: GOOD_EXTRACT)
    monkeypatch.setattr(ingest.llm_mapper, "get_mapping", lambda cfg, ex, st: GOOD_MAPPING)
    config.raw_files_prefix = "raw/WebTrusteeReports/"

    captured = {}
    monkeypatch.setattr(
        ingest.metadata_writer, "write_file_metadata",
        lambda path, record: captured.update({"path": path, "record": record}) or "s3://x/audit/BNY/report1_abc12345.parquet",
    )

    conn = MagicMock()
    meta = ingest.process_one_file(
        conn, config, SCHEMA_MAP, SCHEMA_TEXT,
        {"key": "raw/WebTrusteeReports/BNY/report1.csv", "size": 10}, "batch1", None,
    )

    assert meta["source_system"] == "WebTrusteeportal"
    assert meta["trustee_name"] == "BNY"
    assert meta["source_file_name"] == "report1.csv"
    assert meta["source_file_extension"] == "csv"
    assert meta["metadata_parquet_s3_path"].endswith(".parquet")
    # The audit writer was called with the configured metadata base path, and the
    # audit record carries both source-derived values.
    assert captured["path"] == config.metadata_output_s3_path
    assert captured["record"]["source_system"] == "WebTrusteeportal"
    assert captured["record"]["trustee_name"] == "BNY"
    # Required audit fields are present in the record.
    for k in ["job_name", "job_run_id", "load_batch_id", "source_bucket",
              "source_base_prefix", "llm_provider", "llm_model_id", "target_schema"]:
        assert k in meta


def _multi_row_extract(rows):
    """Build an extract_file result carrying many data rows."""
    return {
        "source_file_name": "multi.csv",
        "source_s3_key": "raw/bny/multi.csv",
        "source_system": "BNY",
        "file_type": "csv",
        "rows": rows,
        "extracted_values": rows[0],
    }


def test_every_row_is_mapped_and_inserted(monkeypatch, config):
    # A multi-row file must map + insert EACH row (not just the first). An 86-row
    # CSV should therefore yield 86 row-processing attempts.
    _patch_common(monkeypatch)
    monkeypatch.setattr(ingest.tracking, "already_processed", lambda *a, **k: False)

    rows = [{"deal_name": f"Deal {i}", "currency": "USD"} for i in range(86)]
    monkeypatch.setattr(ingest.file_extractors, "extract_file", lambda fn, key, data: _multi_row_extract(rows))

    calls = {"map": 0, "insert": 0}

    def fake_map(cfg, record, schema_text):
        calls["map"] += 1
        return [{"target_schema": "brz_webtrustee", "target_table": "deal",
                 "fields": dict(record["extracted_values"])}]

    def fake_insert(conn, accepted, extracted, sha, batch, delete_previous=True):
        calls["insert"] += 1
        return len(accepted)

    monkeypatch.setattr(ingest.llm_mapper, "get_mapping", fake_map)
    monkeypatch.setattr(ingest.aurora_writer, "insert_accepted", fake_insert)

    conn = MagicMock()
    meta = ingest.process_one_file(
        conn, config, SCHEMA_MAP, SCHEMA_TEXT,
        {"key": "raw/bny/multi.csv", "size": 10}, "batch1", None,
    )

    assert meta["row_count_extracted"] == 86    # 86 rows seen
    assert calls["map"] == 86                    # every row mapped
    assert calls["insert"] == 86                 # every row inserted
    assert meta["row_count_inserted"] == 86
    assert meta["status"] == "success"


def test_invalid_row_between_valid_rows_does_not_block_others(monkeypatch, config):
    # One row whose mapping the validator rejects must NOT stop the valid rows.
    _patch_common(monkeypatch)
    monkeypatch.setattr(ingest.tracking, "already_processed", lambda *a, **k: False)

    rows = [
        {"deal_name": "Good 1", "currency": "USD"},
        {"deal_name": "Bad", "currency": "USD"},     # will map to an unknown column
        {"deal_name": "Good 3", "currency": "USD"},
    ]
    monkeypatch.setattr(ingest.file_extractors, "extract_file", lambda fn, key, data: _multi_row_extract(rows))

    def fake_map(cfg, record, schema_text):
        if record["extracted_values"]["deal_name"] == "Bad":
            # Not a real column -> the validator will reject it (not insert it).
            return [{"target_schema": "brz_webtrustee", "target_table": "deal",
                     "fields": {"not_a_real_column": "x"}}]
        return [{"target_schema": "brz_webtrustee", "target_table": "deal",
                 "fields": dict(record["extracted_values"])}]

    inserted_batches = []
    rejected_batches = []
    monkeypatch.setattr(ingest.llm_mapper, "get_mapping", fake_map)
    monkeypatch.setattr(ingest.aurora_writer, "insert_accepted",
                        lambda conn, acc, ex, sha, b, delete_previous=True: (inserted_batches.append(acc) or len(acc)))
    monkeypatch.setattr(ingest.aurora_writer, "insert_rejected",
                        lambda conn, rej, unm, ex, sha, b: (rejected_batches.append(rej) or len(rej)))

    conn = MagicMock()
    meta = ingest.process_one_file(
        conn, config, SCHEMA_MAP, SCHEMA_TEXT,
        {"key": "raw/bny/multi.csv", "size": 10}, "batch1", None,
    )

    assert meta["row_count_extracted"] == 3
    assert meta["row_count_inserted"] == 2       # the 2 good rows still inserted
    assert meta["row_count_rejected"] >= 1       # the bad row was rejected, not dropped
    assert meta["status"] == "success"


def _make_zip(files: dict) -> bytes:
    """Build an in-memory ZIP from {name: str}."""
    import io
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, content in files.items():
            z.writestr(name, content)
    return buf.getvalue()


def _zip_mocks(monkeypatch, zip_bytes):
    """Wire mocks for a ZIP run: real extract_file, mocked DB/LLM/audit."""
    monkeypatch.setattr(ingest.s3_utils, "download_bytes", lambda *a, **k: zip_bytes)
    monkeypatch.setattr(ingest.tracking, "already_processed", lambda *a, **k: False)
    monkeypatch.setattr(ingest.aurora_writer, "delete_previous_file_rows", lambda *a, **k: None)
    monkeypatch.setattr(ingest.aurora_writer, "insert_rejected", lambda *a, **k: 0)
    monkeypatch.setattr(ingest.tracking, "log_file", lambda *a, **k: None)
    monkeypatch.setattr(ingest.metadata_writer, "write_file_metadata", lambda p, r: "s3://x/audit.parquet")


def test_zip_processes_every_inner_file_and_row(monkeypatch, config):
    # A ZIP with two CSVs (one multi-row) must process ALL rows of ALL files.
    zip_bytes = _make_zip({
        "SDF A.csv": "deal_name,currency\nA1,USD\nA2,USD\n",   # 2 rows
        "SDF B.csv": "deal_name,currency\nB1,EUR\n",           # 1 row
    })
    _zip_mocks(monkeypatch, zip_bytes)

    mapped = []

    def fake_map(cfg, record, schema_text):
        mapped.append((record["source_file_name"], record["extracted_values"]["deal_name"]))
        return [{"target_schema": "brz_webtrustee", "target_table": "deal",
                 "fields": dict(record["extracted_values"])}]

    monkeypatch.setattr(ingest.llm_mapper, "get_mapping", fake_map)
    monkeypatch.setattr(ingest.aurora_writer, "insert_accepted",
                        lambda conn, acc, ex, sha, b, delete_previous=True: len(acc))

    conn = MagicMock()
    meta = ingest.process_one_file(
        conn, config, SCHEMA_MAP, SCHEMA_TEXT,
        {"key": "raw/bny/bundle.zip", "size": 10}, "batch1", None,
    )

    assert meta["file_type"] == "zip"
    assert meta["status"] == "success"
    # 3 rows total across both inner files, processed sequentially (A before B).
    assert [n for n, _ in mapped] == ["SDF A.csv", "SDF A.csv", "SDF B.csv"]
    assert meta["row_count_extracted"] == 3
    assert meta["row_count_inserted"] == 3


def test_zip_unsupported_inner_file_is_skipped(monkeypatch, config):
    # An unsupported entry is skipped with a warning; the CSVs still process.
    zip_bytes = _make_zip({
        "good1.csv": "deal_name,currency\nG1,USD\n",
        "notes.txt": "just some text, not supported",
        "good2.csv": "deal_name,currency\nG2,EUR\n",
    })
    _zip_mocks(monkeypatch, zip_bytes)
    monkeypatch.setattr(ingest.llm_mapper, "get_mapping",
                        lambda cfg, rec, st: [{"target_schema": "brz_webtrustee", "target_table": "deal",
                                               "fields": dict(rec["extracted_values"])}])
    monkeypatch.setattr(ingest.aurora_writer, "insert_accepted",
                        lambda conn, acc, ex, sha, b, delete_previous=True: len(acc))

    conn = MagicMock()
    meta = ingest.process_one_file(
        conn, config, SCHEMA_MAP, SCHEMA_TEXT,
        {"key": "raw/bny/mixed.zip", "size": 10}, "batch1", None,
    )

    assert meta["status"] == "success"          # unsupported entry is not a failure
    assert meta["row_count_inserted"] == 2       # both CSVs processed


def test_zip_failed_inner_file_does_not_stop_others(monkeypatch, config):
    # A header-only CSV in the middle fails extraction; the others still process.
    zip_bytes = _make_zip({
        "good1.csv": "deal_name,currency\nG1,USD\n",
        "empty.csv": "deal_name,currency\n",     # header only -> extract raises
        "good2.csv": "deal_name,currency\nG2,EUR\n",
    })
    _zip_mocks(monkeypatch, zip_bytes)
    monkeypatch.setattr(ingest.llm_mapper, "get_mapping",
                        lambda cfg, rec, st: [{"target_schema": "brz_webtrustee", "target_table": "deal",
                                               "fields": dict(rec["extracted_values"])}])
    monkeypatch.setattr(ingest.aurora_writer, "insert_accepted",
                        lambda conn, acc, ex, sha, b, delete_previous=True: len(acc))

    conn = MagicMock()
    meta = ingest.process_one_file(
        conn, config, SCHEMA_MAP, SCHEMA_TEXT,
        {"key": "raw/bny/withbad.zip", "size": 10}, "batch1", None,
    )

    # One inner file failed -> ZIP status "partial", but the 2 good files inserted.
    assert meta["status"] == "partial"
    assert meta["row_count_inserted"] == 2


def test_corrupted_zip_marks_file_failed(monkeypatch, config):
    # A corrupted ZIP is a whole-file failure that the run survives.
    _zip_mocks(monkeypatch, b"this is not a zip")

    conn = MagicMock()
    meta = ingest.process_one_file(
        conn, config, SCHEMA_MAP, SCHEMA_TEXT,
        {"key": "raw/bny/broken.zip", "size": 10}, "batch1", None,
    )

    assert meta["status"] == "failed"
    assert meta["error_message"]                 # the ZIP error is recorded
    assert conn.rollback.called


def test_main_flow_counts_files(monkeypatch, config):
    # Full run: list 2 files (one succeeds, one fails). Per-file audit Parquet is
    # written inside process_one_file (mocked here), so main just counts results.
    monkeypatch.setattr(ingest, "connect", lambda cfg, region=None: MagicMock())
    monkeypatch.setattr(ingest, "_resolve_args", lambda: {
        "JOB_NAME": "test-job", "JOB_RUN_ID": "run1",
        "SOURCE_BUCKET": "b", "SOURCE_BASE_PREFIX": "raw/WebTrusteeReports/",
        "METADATA_OUTPUT_S3_PATH": "s3://clarion-raw-ingestion-059314539891/audit/",
        "DB_HOST": "h", "DB_PORT": "5432", "DB_NAME": "d", "SCHEMA_NAME": "brz_webtrustee",
        "DB_SECRET_ARN": "arn", "LLM_PROVIDER": "bedrock", "LLM_MODEL_ID": "m",
        "LLM_REGION": "us-east-1",
    })
    monkeypatch.setattr(ingest.tracking, "start_load_control", lambda *a, **k: None)
    monkeypatch.setattr(ingest.schema_reader, "read_schema", lambda conn, schema="brz_webtrustee": SCHEMA_MAP)
    monkeypatch.setattr(ingest.s3_utils, "list_raw_files", lambda *a, **k: [
        {"key": "raw/WebTrusteeReports/BNY/ok.csv", "size": 1},
        {"key": "raw/WebTrusteeReports/BNY/bad.csv", "size": 1},
    ])

    # First file succeeds, second fails.
    def fake_process(conn, cfg, sm, st, file_info, batch, region):
        if "ok" in file_info["key"]:
            return {"status": "success"}
        return {"status": "failed", "error_message": "boom"}

    monkeypatch.setattr(ingest, "process_one_file", fake_process)

    finished = {}
    monkeypatch.setattr(ingest.tracking, "finish_load_control",
                        lambda conn, batch, status, counts, ended, error_message=None: finished.update(
                            {"status": status, "counts": counts}))

    ingest.main()

    # One success, one failure -> run status "partial".
    assert finished["status"] == "partial"
    assert finished["counts"]["processed"] == 1
    assert finished["counts"]["failed"] == 1
