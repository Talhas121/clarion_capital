"""
metadata_writer.py
------------------
Writes ONE Parquet audit file per processed source file to S3.

Layout (organized by source system / bank name):
  s3://<bucket>/audit/<source_system>/<source_file_stem>_<short_hash>.parquet

Examples:
  raw/WebTrusteeReports/BNY/report1.csv
    -> s3://.../audit/BNY/report1_abc12345.parquet
  raw/WebTrusteeReports/DeutscheBank/monthly/report2.xlsx
    -> s3://.../audit/DeutscheBank/report2_def67890.parquet

Why the short hash: two files that share a name but live under different
sub-folders would otherwise overwrite each other. The first 8 characters of the
file SHA256 keep each one unique.

This module only depends on S3 + Arrow (never the database), so the Glue job can
still write a per-file FAILURE audit record even when Aurora writes fail.
"""

import io
import re

import boto3
import pyarrow as pa
import pyarrow.parquet as pq

# Used when the source system (bank folder) cannot be worked out.
UNKNOWN_SOURCE_SYSTEM = "UNKNOWN"


def _parse_s3_uri(uri: str):
    """Split 's3://bucket/prefix/...' into (bucket, prefix). Trailing / removed."""
    match = re.match(r"^s3://([^/]+)/?(.*)$", uri.strip())
    if not match:
        raise ValueError(f"Not a valid S3 URI: {uri}")
    bucket, prefix = match.group(1), match.group(2)
    return bucket, prefix.rstrip("/")


def _file_stem(file_name: str) -> str:
    """Return the file name without its extension. 'report1.csv' -> 'report1'."""
    return file_name.rsplit(".", 1)[0] if "." in file_name else file_name


def _sanitize(name: str) -> str:
    """
    Make a string safe for an S3 key: keep letters, digits, '.', '_' and '-';
    turn every other run of characters into a single '_'.

    'Monthly Report 1' -> 'Monthly_Report_1'
    """
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._-")
    return safe or "file"


def _short_hash(file_sha256: str) -> str:
    """First 8 characters of the SHA256 (or 'nohash' if we don't have one)."""
    return (file_sha256 or "")[:8] or "nohash"


def build_metadata_path(metadata_output_s3_path: str, source_system: str, source_file_name: str,
                        file_sha256: str, load_batch_id: str = None):
    """
    Build the audit Parquet location for one source file.

    The folder is the real source system (bank name) when known. When the source
    system is missing or "UNKNOWN", we fall back to another valid identifier (the
    batch id) so audit files stay traceable instead of landing under audit/UNKNOWN/.
    Only when no valid identifier is available do we use UNKNOWN as a last resort.

    Returns (bucket, key, full_s3_path). Example:
      build_metadata_path("s3://b/audit/", "BNY", "report1.csv", "abc123456789")
      -> ("b", "audit/BNY/report1_abc12345.parquet", "s3://b/audit/BNY/report1_abc12345.parquet")
    """
    bucket, base_prefix = _parse_s3_uri(metadata_output_s3_path)

    system = _sanitize(source_system) if source_system else ""
    if not system or system.upper() == UNKNOWN_SOURCE_SYSTEM:
        system = _sanitize(load_batch_id) if load_batch_id else UNKNOWN_SOURCE_SYSTEM

    stem = _sanitize(_file_stem(source_file_name))
    file_name = f"{stem}_{_short_hash(file_sha256)}.parquet"
    key = "/".join(part for part in [base_prefix, system, file_name] if part)
    return bucket, key, f"s3://{bucket}/{key}"


def write_file_metadata(metadata_output_s3_path: str, record: dict) -> str:
    """
    Write ONE metadata dict as its own Parquet file and return the s3:// path.

    The `record` should include at least: source_system, source_file_name,
    file_sha256. The function adds `metadata_parquet_s3_path` to the record so the
    audit file also records where it lives.

    Safe to call for both successful and failed files.
    """
    source_system = record.get("source_system")
    trustee_name = record.get("trustee_name")
    source_file_name = record.get("source_file_name") or "unknown_file"
    file_sha256 = record.get("file_sha256")
    load_batch_id = record.get("load_batch_id")

    # Group audit files by the real bank/trustee name when we have one. For Web
    # Trustee reports source_system is a constant portal name, so the trustee
    # name keeps the per-bank audit layout; other sources fall back to
    # source_system (then batch id, then UNKNOWN inside build_metadata_path).
    folder_identifier = trustee_name or source_system

    bucket, key, full_path = build_metadata_path(
        metadata_output_s3_path, folder_identifier, source_file_name, file_sha256, load_batch_id
    )

    # Record where this audit file was written, then serialize a single row.
    record = dict(record)
    record["metadata_parquet_s3_path"] = full_path

    # Normalize every value to a string so mixed/None values never break Arrow.
    normalized = [{k: (None if v is None else str(v)) for k, v in record.items()}]

    table = pa.Table.from_pylist(normalized)
    buffer = io.BytesIO()
    pq.write_table(table, buffer)
    buffer.seek(0)

    boto3.client("s3").put_object(Bucket=bucket, Key=key, Body=buffer.getvalue())
    return full_path
