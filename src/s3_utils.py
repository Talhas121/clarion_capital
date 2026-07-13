"""
s3_utils.py
-----------
Small helpers for talking to S3: list raw files, download a file's bytes,
and compute a SHA256 hash. Kept intentionally tiny for the POC.
"""

import hashlib
from urllib.parse import unquote

import boto3

# Web Trustee reports live under this fixed prefix. For every file under it the
# source system is always the portal name (regardless of trustee folder or file
# type) and the trustee name is the FIRST folder after the prefix.
WEB_TRUSTEE_PREFIX = "raw/WebTrusteeReports/"
WEB_TRUSTEE_SOURCE_SYSTEM = "WebTrusteeportal"


def get_s3_client(region: str = None):
    """Return a boto3 S3 client."""
    return boto3.client("s3", region_name=region) if region else boto3.client("s3")


def list_raw_files(bucket: str, prefix: str, region: str = None):
    """
    List objects under a bucket/prefix.

    Returns a list of dicts: {"key": ..., "size": ...}. Folder markers
    (keys ending in "/") are skipped.
    """
    s3 = get_s3_client(region)
    paginator = s3.get_paginator("list_objects_v2")
    files = []
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        for obj in page.get("Contents", []):
            key = obj["Key"]
            if key.endswith("/"):
                continue
            files.append({"key": key, "size": obj["Size"]})
    return files


def download_bytes(bucket: str, key: str, region: str = None) -> bytes:
    """Download an object and return its raw bytes."""
    s3 = get_s3_client(region)
    response = s3.get_object(Bucket=bucket, Key=key)
    return response["Body"].read()


def sha256_of_bytes(data: bytes) -> str:
    """Return the hex SHA256 hash of some bytes. Used for idempotency."""
    return hashlib.sha256(data).hexdigest()


def batch_folder_from_key(key: str) -> str:
    """
    Pull the 'batch folder' out of an S3 key.

    Example: "raw/2026-07-09/file.csv" -> "raw/2026-07-09".
    If there is no folder, return an empty string.
    """
    if "/" in key:
        return key.rsplit("/", 1)[0]
    return ""


def source_system_from_key(s3_key: str, base_prefix: str) -> str:
    """
    Infer the source system (bank name) from the FIRST folder that comes right
    after the base prefix.

    Examples (base_prefix = "raw/WebTrusteeReports/"):
      raw/WebTrusteeReports/BNY/report1.csv                 -> "BNY"
      raw/WebTrusteeReports/DeutscheBank/monthly/r2.xlsx    -> "DeutscheBank"
      raw/WebTrusteeReports/report_directly_here.csv        -> "UNKNOWN"

    If the source system cannot be worked out, return "UNKNOWN".
    """
    prefix = (base_prefix or "").strip("/")
    key = s3_key.lstrip("/")

    # Remove the base prefix from the front of the key.
    if prefix and key.startswith(prefix + "/"):
        rest = key[len(prefix) + 1:]
    elif prefix and key.startswith(prefix):
        rest = key[len(prefix):]
    else:
        rest = key
    rest = rest.lstrip("/")

    # The source system is the first folder; there must be a folder (a "/").
    if "/" in rest:
        first_folder = rest.split("/", 1)[0].strip()
        if first_folder:
            return first_folder
    return "UNKNOWN"


def derive_web_trustee_metadata(s3_key: str) -> dict:
    """
    Derive source-system provenance for a Web Trustee report from its S3 key.

    For ANY key under 'raw/WebTrusteeReports/' the source system is always
    'WebTrusteeportal', and the trustee name is the FIRST folder after that
    prefix (URL-decoded and whitespace-trimmed). Folders nested after the
    trustee folder are ignored; the file name is never used as a trustee name.

      raw/WebTrusteeReports/BNY/report.csv                -> WebTrusteeportal / BNY
      raw/WebTrusteeReports/Deutsche%20Bank/report.xlsx   -> WebTrusteeportal / Deutsche Bank
      raw/WebTrusteeReports/BNY/2026/June/report.csv      -> WebTrusteeportal / BNY
      raw/WebTrusteeReports/report.csv  (no trustee folder)-> WebTrusteeportal / None

    Returns {} for any key that is NOT under the Web Trustee prefix, so callers
    keep their existing behavior for other sources.
    """
    normalized_key = unquote(s3_key or "").lstrip("/")
    if not normalized_key.startswith(WEB_TRUSTEE_PREFIX):
        return {}

    relative_path = normalized_key[len(WEB_TRUSTEE_PREFIX):]
    path_parts = [part.strip() for part in relative_path.split("/") if part.strip()]

    # A real trustee folder must have at least one more path component after it
    # (the file). A bare file directly under the prefix has no trustee folder.
    trustee_name = path_parts[0] if len(path_parts) >= 2 else None

    return {
        "source_system": WEB_TRUSTEE_SOURCE_SYSTEM,
        "trustee_name": trustee_name,
    }
