"""
file_extractors.py
------------------
Turn a raw file (CSV / XLSX / PDF) into a simple, normalized dict of extracted
values. For the POC we keep extraction deliberately simple.

The output shape is always:

    {
      "source_file_name": "example.csv",
      "source_s3_key": "raw/example.csv",
      "source_system": "BNY",
      "file_type": "csv",
      "extracted_values": { ... key/value pairs ... }
    }

For CSV/XLSX we read EVERY data row as key/value pairs (one dict per row). For
PDF we pull simple "Label: value" style lines out of the text as a single record.
"""

import io
import os
import zipfile


def detect_file_type(file_name: str) -> str:
    """Guess the file type from its extension."""
    lower = file_name.lower()
    if lower.endswith(".csv"):
        return "csv"
    if lower.endswith(".xlsx") or lower.endswith(".xls"):
        return "xlsx"
    if lower.endswith(".pdf"):
        return "pdf"
    if lower.endswith(".zip"):
        return "zip"
    return "unknown"


# File types the single-file extractor knows how to read (used to decide which
# entries inside a ZIP we can process; nested ZIPs are treated as unsupported).
_EXTRACTABLE_TYPES = ("csv", "xlsx", "pdf")


def is_supported_extract(file_name: str) -> bool:
    """True if extract_file() can read this file (csv/xlsx/xls/pdf)."""
    return detect_file_type(file_name) in _EXTRACTABLE_TYPES


def guess_source_system(key: str) -> str:
    """
    Very simple source-system guess from the S3 key/path. The POC just looks for
    a known name in the path; otherwise returns "unknown".
    """
    lower = key.lower()
    for name in ("bny", "deutsche", "db", "statestreet", "citi"):
        if name in lower:
            return name.upper()
    return "unknown"


def _extract_csv(data: bytes) -> list:
    """Read EVERY data row of a CSV as a list of key/value dicts (one per row)."""
    import csv

    text = data.decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(text))
    return [dict(row) for row in reader]


def _extract_xlsx(data: bytes) -> list:
    """Read EVERY data row of the first sheet as a list of key/value dicts."""
    from openpyxl import load_workbook

    workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    sheet = workbook.active
    rows = sheet.iter_rows(values_only=True)
    headers = next(rows, None)
    if not headers:
        return []

    result = []
    for row in rows:
        values = {}
        for header, value in zip(headers, row):
            if header is None:
                continue
            values[str(header)] = value
        # Skip fully-empty rows (openpyxl can yield trailing blank rows).
        if any(v is not None for v in values.values()):
            result.append(values)
    return result


def _table_to_lines(table) -> list:
    """
    Turn one extracted table (a list of row lists) into readable lines. The first
    non-empty row is used as the header; each later row becomes:

        "Header1: value1 | Header2: value2 | ..."

    Empty rows and empty cells are skipped. Columns with no header fall back to
    "colN" so no value is silently lost.
    """
    lines = []
    header = None
    for raw_row in table or []:
        cells = [("" if c is None else str(c)).strip() for c in raw_row]
        if not any(cells):                      # skip fully-empty rows
            continue
        if header is None:                      # first non-empty row = header
            header = cells
            continue
        parts = []
        for i, value in enumerate(cells):
            if value == "":
                continue
            key = header[i] if i < len(header) and header[i] else f"col{i + 1}"
            parts.append(f"{key}: {value}")
        if parts:
            lines.append(" | ".join(parts))
    return lines


def _extract_pdf(data: bytes) -> dict:
    """
    Table-aware PDF extraction using pdfplumber.

    For every page, in order, we keep:
      * plain text  -> "Label: value" lines become key/value pairs (as before), and
      * tables      -> each row becomes a readable "Header: value | ..." string so
                       tabular data is preserved instead of flattened into a blob.

    Returns a dict of extracted values. A malformed/unreadable PDF is handled
    gracefully (returns {}), so the caller rejects the file instead of crashing.
    """
    import pdfplumber

    values = {}
    table_row_index = 0
    try:
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            for page in pdf.pages:
                # 1) Plain page text -> keep "Label: value" lines.
                try:
                    text = page.extract_text() or ""
                except Exception:  # noqa: BLE001 - one bad page must not stop the rest
                    text = ""
                for line in text.splitlines():
                    if ":" in line:
                        label, value = line.split(":", 1)
                        label, value = label.strip(), value.strip()
                        if label and value:
                            values[label] = value

                # 2) Tables -> readable "Header: value | ..." rows (page order kept).
                try:
                    tables = page.extract_tables() or []
                except Exception:  # noqa: BLE001 - table detection can fail per page
                    tables = []
                for table in tables:
                    for line in _table_to_lines(table):
                        table_row_index += 1
                        values[f"table_row_{table_row_index}"] = line
    except Exception as exc:  # noqa: BLE001 - malformed PDF must not crash the pipeline
        print(f"WARNING: pdfplumber could not parse PDF: {exc}")
        return {}

    return values


def extract_file(file_name: str, s3_key: str, data: bytes) -> dict:
    """
    Main entry point. Detect the file type, extract its values, and return the
    normalized dict. Raises ValueError if nothing could be extracted so the
    caller can reject the file cleanly.
    """
    file_type = detect_file_type(file_name)

    if file_type == "csv":
        rows = _extract_csv(data)
    elif file_type == "xlsx":
        rows = _extract_xlsx(data)
    elif file_type == "pdf":
        # A PDF is treated as a single record (one dict), kept as a one-item list.
        single = _extract_pdf(data)
        rows = [single] if single else []
    else:
        raise ValueError(f"Unsupported file type for '{file_name}'")

    # Drop empty rows so header-only / blank files still raise cleanly below.
    rows = [row for row in rows if row]
    if not rows:
        raise ValueError(f"No values could be extracted from '{file_name}'")

    return {
        "source_file_name": file_name,
        "source_s3_key": s3_key,
        "source_system": guess_source_system(s3_key),
        "file_type": file_type,
        # ALL data rows (one dict per row). `extracted_values` keeps the first row
        # for backward compatibility with any caller that still reads a single row.
        "rows": rows,
        "extracted_values": rows[0],
    }


# ---------------------------------------------------------------------------
# ZIP support: read a ZIP fully in memory and yield its real inner files.
#
# We never write ZIP entries to disk, so ZIP Slip cannot overwrite files; we
# still validate paths defensively and skip unsafe ones. Basic zip-bomb limits
# and encrypted-entry rejection are applied. These small constants live here
# because the project has no central limits config yet.
# ---------------------------------------------------------------------------
ZIP_MAX_FILES = 1000                                   # max real files per ZIP
ZIP_MAX_FILE_UNCOMPRESSED_BYTES = 500 * 1024 * 1024    # 500 MB per entry
ZIP_MAX_TOTAL_UNCOMPRESSED_BYTES = 2 * 1024 * 1024 * 1024  # 2 GB per ZIP
ZIP_MAX_COMPRESSION_RATIO = 200                        # suspicious ratio cutoff


def _is_ignorable_zip_name(name: str) -> bool:
    """Directory entries and OS metadata files we should skip (not process)."""
    if name.endswith("/"):                       # directory entry / empty folder
        return True
    parts = name.replace("\\", "/").split("/")
    if "__MACOSX" in parts:                      # macOS resource-fork folder
        return True
    base = parts[-1]
    if base in ("", ".DS_Store", "Thumbs.db"):   # OS metadata files
        return True
    if base.startswith("._"):                    # AppleDouble metadata
        return True
    return False


def _is_safe_zip_path(name: str) -> bool:
    """Reject absolute paths, drive letters, and path traversal (ZIP Slip)."""
    if name.startswith("/") or name.startswith("\\") or ":" in name:
        return False
    norm = os.path.normpath(name).replace("\\", "/")
    if norm == ".." or norm.startswith("../") or "/../" in norm:
        return False
    return True


def iter_zip_entries(data: bytes):
    """
    Yield (inner_name, inner_bytes) for each real file inside a ZIP, read fully
    in memory and in archive order (sequential).

    Skips (continues past): directory entries, OS metadata (__MACOSX, .DS_Store,
    Thumbs.db, ._*), and unsafe/traversal paths (logged).

    Raises ValueError for a whole-ZIP problem: corrupted/invalid ZIP, encrypted
    entries, or zip-bomb limit breaches (file count / size / ratio).
    """
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise ValueError(f"corrupted or invalid ZIP file: {exc}")

    real = [i for i in zf.infolist() if not _is_ignorable_zip_name(i.filename)]
    if len(real) > ZIP_MAX_FILES:
        raise ValueError(f"ZIP has too many files ({len(real)} > {ZIP_MAX_FILES})")

    total_uncompressed = 0
    for info in real:
        name = info.filename

        # Encrypted entries (general-purpose bit 0) are not supported.
        if info.flag_bits & 0x1:
            raise ValueError(f"encrypted ZIP entries are not supported: '{name}'")

        # Zip-bomb guards.
        if info.file_size > ZIP_MAX_FILE_UNCOMPRESSED_BYTES:
            raise ValueError(f"ZIP entry too large: '{name}' ({info.file_size} bytes)")
        total_uncompressed += info.file_size
        if total_uncompressed > ZIP_MAX_TOTAL_UNCOMPRESSED_BYTES:
            raise ValueError("ZIP total uncompressed size exceeds limit")
        if info.compress_size and (info.file_size / info.compress_size) > ZIP_MAX_COMPRESSION_RATIO:
            raise ValueError(f"suspicious compression ratio for '{name}'")

        # Never process an unsafe path; skip it but keep going.
        if not _is_safe_zip_path(name):
            print(f"WARNING: skipping unsafe ZIP entry path (possible ZIP Slip): '{name}'")
            continue

        with zf.open(info) as fh:
            inner_bytes = fh.read()
        yield name, inner_bytes
