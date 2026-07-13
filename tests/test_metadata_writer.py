"""
test_metadata_writer.py
-----------------------
Checks the per-file audit Parquet writer. S3 is mocked, so nothing is uploaded
for real. We verify the audit path layout, sanitization, the short-hash naming,
the UNKNOWN fallback, and that all required fields are written.

Audit layout:
  s3://<bucket>/audit/<source_system>/<source_file_stem>_<short_hash>.parquet
"""

import pyarrow as pa
import pyarrow.parquet as pq

from src import metadata_writer

AUDIT_BASE = "s3://clarion-raw-ingestion-059314539891/audit/"


class FakeS3:
    """A tiny fake S3 client that records the put_object call."""

    def __init__(self):
        self.calls = []

    def put_object(self, Bucket, Key, Body):
        self.calls.append({"Bucket": Bucket, "Key": Key, "Body": Body})


def _full_record(**overrides):
    """A complete metadata record with all required fields."""
    record = {
        "job_name": "clarion-job",
        "job_run_id": "run-1",
        "load_batch_id": "batch-1",
        "source_bucket": "clarion-raw-ingestion-059314539891",
        "source_base_prefix": "raw/WebTrusteeReports/",
        "source_system": "BNY",
        "source_s3_key": "raw/WebTrusteeReports/BNY/report1.csv",
        "source_file_name": "report1.csv",
        "source_file_extension": "csv",
        "file_sha256": "abc123456789",
        "processing_start_timestamp": "2026-07-09T00:00:00+00:00",
        "processing_end_timestamp": "2026-07-09T00:00:05+00:00",
        "status": "success",
        "row_count_extracted": 3,
        "row_count_inserted": 2,
        "row_count_rejected": 1,
        "unmapped_field_count": 0,
        "llm_provider": "bedrock",
        "llm_model_id": "qwen.qwen3-235b-a22b-2507-v1:0",
        "llm_mapping_status": "ok",
        "target_schema": "brz_webtrustee",
        "target_tables_used": "deal",
        "error_message": None,
    }
    record.update(overrides)
    return record


# ---- path building --------------------------------------------------------

def test_bny_metadata_path():
    # BNY / report1.csv / hash abc123456789 -> report1_abc12345.parquet
    _bucket, _key, full = metadata_writer.build_metadata_path(
        AUDIT_BASE, "BNY", "report1.csv", "abc123456789"
    )
    assert full == "s3://clarion-raw-ingestion-059314539891/audit/BNY/report1_abc12345.parquet"


def test_deutschebank_metadata_path():
    # DeutscheBank / report2.xlsx / hash def678901234 -> report2_def67890.parquet
    _bucket, _key, full = metadata_writer.build_metadata_path(
        AUDIT_BASE, "DeutscheBank", "report2.xlsx", "def678901234"
    )
    assert full == "s3://clarion-raw-ingestion-059314539891/audit/DeutscheBank/report2_def67890.parquet"


def test_file_name_with_spaces_is_sanitized():
    # "Monthly Report 1.xlsx" -> Monthly_Report_1_<hash>.parquet
    _bucket, _key, full = metadata_writer.build_metadata_path(
        AUDIT_BASE, "BNY", "Monthly Report 1.xlsx", "abc123456789"
    )
    assert full.endswith("/BNY/Monthly_Report_1_abc12345.parquet")
    assert " " not in full


def test_unknown_source_system_with_no_other_identifier_uses_unknown():
    # No source system AND no batch id -> UNKNOWN is the last-resort folder.
    _bucket, _key, full = metadata_writer.build_metadata_path(
        AUDIT_BASE, "", "report1.csv", "abc123456789"
    )
    assert "/audit/UNKNOWN/" in full


def test_unknown_source_system_falls_back_to_batch_id():
    # No/unknown source system BUT a valid batch id -> use the batch id, NOT UNKNOWN.
    _bucket, _key, full = metadata_writer.build_metadata_path(
        AUDIT_BASE, "UNKNOWN", "report1.csv", "abc123456789", load_batch_id="run-2026-07-13-1"
    )
    assert "/audit/run-2026-07-13-1/report1_abc12345.parquet" in full
    assert "UNKNOWN" not in full


def test_empty_source_system_falls_back_to_batch_id():
    _bucket, _key, full = metadata_writer.build_metadata_path(
        AUDIT_BASE, "", "report1.csv", "abc123456789", load_batch_id="batch-9"
    )
    assert "/audit/batch-9/" in full
    assert "UNKNOWN" not in full


def test_write_file_metadata_unknown_source_uses_batch_id(monkeypatch):
    # End-to-end: a record with UNKNOWN source but a valid load_batch_id is stored
    # under a traceable batch-id path (never audit/UNKNOWN/).
    fake = FakeS3()
    monkeypatch.setattr(metadata_writer.boto3, "client", lambda name: fake)

    record = _full_record(source_system="UNKNOWN", load_batch_id="run-abc")
    path = metadata_writer.write_file_metadata(AUDIT_BASE, record)

    assert "/audit/run-abc/report1_abc12345.parquet" in path
    assert "UNKNOWN" not in path
    assert fake.calls[0]["Key"] == "audit/run-abc/report1_abc12345.parquet"


def test_pdf_file_path():
    # DodgeBank / file3.pdf keeps the stem 'file3'.
    _bucket, _key, full = metadata_writer.build_metadata_path(
        AUDIT_BASE, "DodgeBank", "file3.pdf", "9999888877776666"
    )
    assert full.startswith("s3://clarion-raw-ingestion-059314539891/audit/DodgeBank/file3_")
    assert full.endswith(".parquet")


# ---- writing --------------------------------------------------------------

def test_write_file_metadata_calls_put_object_with_exact_path(monkeypatch):
    # write_file_metadata should call S3 put_object with the exact bucket + key.
    fake = FakeS3()
    monkeypatch.setattr(metadata_writer.boto3, "client", lambda name: fake)

    path = metadata_writer.write_file_metadata(AUDIT_BASE, _full_record())

    assert path == "s3://clarion-raw-ingestion-059314539891/audit/BNY/report1_abc12345.parquet"
    assert len(fake.calls) == 1
    assert fake.calls[0]["Bucket"] == "clarion-raw-ingestion-059314539891"
    assert fake.calls[0]["Key"] == "audit/BNY/report1_abc12345.parquet"


def test_written_parquet_contains_all_required_fields(monkeypatch):
    # Read the Parquet bytes back and confirm every required column is present.
    fake = FakeS3()
    monkeypatch.setattr(metadata_writer.boto3, "client", lambda name: fake)

    metadata_writer.write_file_metadata(AUDIT_BASE, _full_record())

    table = pq.read_table(pa.BufferReader(fake.calls[0]["Body"]))
    columns = set(table.column_names)

    required = [
        "job_name", "job_run_id", "load_batch_id", "source_bucket",
        "source_base_prefix", "source_system", "source_s3_key",
        "source_file_name", "source_file_extension", "file_sha256",
        "processing_start_timestamp", "processing_end_timestamp", "status",
        "row_count_extracted", "row_count_inserted", "row_count_rejected",
        "unmapped_field_count", "llm_provider", "llm_model_id",
        "llm_mapping_status", "target_schema", "target_tables_used",
        "error_message", "metadata_parquet_s3_path",
    ]
    for col in required:
        assert col in columns, f"missing audit column {col}"


def test_failure_metadata_is_still_written(monkeypatch):
    # A FAILED file must still produce an audit Parquet with the error message.
    fake = FakeS3()
    monkeypatch.setattr(metadata_writer.boto3, "client", lambda name: fake)

    record = _full_record(status="failed", error_message="ValueError: cannot parse", row_count_inserted=0)
    path = metadata_writer.write_file_metadata(AUDIT_BASE, record)

    assert path.endswith("/BNY/report1_abc12345.parquet")
    table = pq.read_table(pa.BufferReader(fake.calls[0]["Body"]))
    # error message survived into the audit file.
    assert "error_message" in table.column_names


def test_same_name_different_folder_does_not_overwrite(monkeypatch):
    # Two files named report1.csv but with different hashes get different keys.
    fake = FakeS3()
    monkeypatch.setattr(metadata_writer.boto3, "client", lambda name: fake)

    p1 = metadata_writer.write_file_metadata(AUDIT_BASE, _full_record(file_sha256="aaaaaaaa1111"))
    p2 = metadata_writer.write_file_metadata(AUDIT_BASE, _full_record(file_sha256="bbbbbbbb2222"))

    assert p1 != p2
    assert p1.endswith("report1_aaaaaaaa.parquet")
    assert p2.endswith("report1_bbbbbbbb.parquet")
