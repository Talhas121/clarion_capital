"""
test_web_trustee_metadata.py
----------------------------
Checks the Web Trustee source-metadata mapping:

  * s3_utils.derive_web_trustee_metadata(): source_system is always
    "WebTrusteeportal" and trustee_name is the FIRST folder after
    raw/WebTrusteeReports/ (URL-decoded, nested folders ignored).
  * aurora_writer enriches every accepted row with these values, into whatever
    column a table actually has (source_system / trustee_name / "Trustee Name"),
    and these source-derived values win over any LLM-supplied nulls.
  * ZIP inner files inherit the trustee name of the OUTER ZIP object's key.

Everything is mocked; no real AWS / Aurora is touched.
"""

from unittest.mock import MagicMock

import ingest_extract_load as ingest  # from glue_jobs/ (added to path in conftest)
from src import aurora_writer, s3_utils

WTP = "WebTrusteeportal"


# ---- derive_web_trustee_metadata ------------------------------------------

def test_bny_folder():
    meta = s3_utils.derive_web_trustee_metadata("raw/WebTrusteeReports/BNY/report.csv")
    assert meta == {"source_system": WTP, "trustee_name": "BNY"}


def test_deutsche_bank_folder_with_space():
    meta = s3_utils.derive_web_trustee_metadata("raw/WebTrusteeReports/Deutsche Bank/report.xlsx")
    assert meta == {"source_system": WTP, "trustee_name": "Deutsche Bank"}


def test_url_encoded_folder_name_is_decoded():
    meta = s3_utils.derive_web_trustee_metadata("raw/WebTrusteeReports/Deutsche%20Bank/2026/report.csv")
    assert meta == {"source_system": WTP, "trustee_name": "Deutsche Bank"}


def test_nested_folders_use_only_first_folder():
    meta = s3_utils.derive_web_trustee_metadata("raw/WebTrusteeReports/BNY/2026/June/report.csv")
    assert meta["trustee_name"] == "BNY"
    assert meta["source_system"] == WTP


def test_zip_outer_key_yields_trustee_name():
    # The trustee name comes from the outer ZIP object's S3 path.
    meta = s3_utils.derive_web_trustee_metadata("raw/WebTrusteeReports/BNY/archive.zip")
    assert meta == {"source_system": WTP, "trustee_name": "BNY"}


def test_missing_trustee_folder_gives_null_trustee_but_keeps_source_system():
    # A file directly under the prefix has no trustee folder -> trustee_name None,
    # source_system still the portal (the filename is NOT used as a trustee name).
    meta = s3_utils.derive_web_trustee_metadata("raw/WebTrusteeReports/report.csv")
    assert meta == {"source_system": WTP, "trustee_name": None}


def test_key_outside_prefix_returns_empty():
    # Another source is untouched -> existing behavior for the caller.
    assert s3_utils.derive_web_trustee_metadata("raw/AnotherSource/BNY/report.csv") == {}
    assert s3_utils.derive_web_trustee_metadata("") == {}


def test_leading_slash_is_tolerated():
    meta = s3_utils.derive_web_trustee_metadata("/raw/WebTrusteeReports/BNY/report.csv")
    assert meta == {"source_system": WTP, "trustee_name": "BNY"}


# ---- row enrichment in aurora_writer --------------------------------------

def _find_insert(cursor):
    for call in cursor.execute.call_args_list:
        sql = call.args[0]
        if sql.strip().upper().startswith("INSERT INTO"):
            return sql, (call.args[1] if len(call.args) > 1 else None)
    return None, None


def _extracted(**over):
    base = {
        "source_file_name": "report.csv",
        "source_s3_key": "raw/WebTrusteeReports/BNY/report.csv",
        "source_system": WTP,
        "trustee_name": "BNY",
        "file_type": "csv",
        "extracted_values": {"deal_name": "Example Deal"},
    }
    base.update(over)
    return base


def _cols(*names):
    """information_schema.columns fetchall shape: list of 1-tuples."""
    return [(n,) for n in names]


def test_table_with_only_source_system_gets_source_system(fake_conn):
    conn, cursor = fake_conn(fetchall=_cols("deal_name", "source_system", "file_sha256"))
    accepted = [{"table": "deal", "fields": {"deal_name": "X"}}]

    aurora_writer.insert_accepted(conn, accepted, _extracted(), "hash", "batch")

    sql, params = _find_insert(cursor)
    assert "source_system" in sql
    assert "trustee_name" not in sql          # table has no such column -> dropped
    assert WTP in params


def test_table_with_only_trustee_name_gets_trustee_name(fake_conn):
    conn, cursor = fake_conn(fetchall=_cols("deal_name", "trustee_name", "file_sha256"))
    accepted = [{"table": "deal", "fields": {"deal_name": "X"}}]

    aurora_writer.insert_accepted(conn, accepted, _extracted(), "hash", "batch")

    sql, params = _find_insert(cursor)
    assert "trustee_name" in sql
    assert "BNY" in params


def test_table_with_both_columns_gets_both(fake_conn):
    conn, cursor = fake_conn(fetchall=_cols("deal_name", "source_system", "trustee_name"))
    accepted = [{"table": "deal", "fields": {"deal_name": "X"}}]

    aurora_writer.insert_accepted(conn, accepted, _extracted(), "hash", "batch")

    sql, params = _find_insert(cursor)
    assert "source_system" in sql and "trustee_name" in sql
    assert WTP in params and "BNY" in params


def test_quoted_trustee_name_column_is_supported(fake_conn):
    # A table whose column is literally "Trustee Name" (with a space) is filled.
    conn, cursor = fake_conn(fetchall=_cols("deal_name", "Trustee Name"))
    accepted = [{"table": "deal", "fields": {"deal_name": "X"}}]

    aurora_writer.insert_accepted(conn, accepted, _extracted(), "hash", "batch")

    sql, params = _find_insert(cursor)
    assert '"Trustee Name"' in sql
    assert "BNY" in params


def test_source_derived_values_override_llm_nulls(fake_conn):
    # If the LLM mapping tries to set these fields to null, the source-derived
    # values must take precedence (they are applied AFTER the LLM fields).
    conn, cursor = fake_conn(fetchall=_cols("deal_name", "source_system", "trustee_name"))
    accepted = [{"table": "deal",
                 "fields": {"deal_name": "X", "source_system": None, "trustee_name": None}}]

    aurora_writer.insert_accepted(conn, accepted, _extracted(), "hash", "batch")

    sql, params = _find_insert(cursor)
    # Map column -> bound value to assert the nulls were overridden.
    cols = [c.strip().strip('"') for c in sql.split("(", 1)[1].split(")", 1)[0].split(",")]
    row = dict(zip(cols, params))
    assert row["source_system"] == WTP
    assert row["trustee_name"] == "BNY"


# ---- end-to-end enrichment through the Glue job ---------------------------

def _make_zip(files: dict) -> bytes:
    import io
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, content in files.items():
            z.writestr(name, content)
    return buf.getvalue()


def test_standalone_file_enriches_every_row_with_source_values(monkeypatch, config):
    # Each mapped row (insert flow) carries source_system + trustee_name from key.
    monkeypatch.setattr(ingest.s3_utils, "download_bytes",
                        lambda *a, **k: b"deal_name,currency\nA,USD\nB,EUR\n")
    monkeypatch.setattr(ingest.tracking, "already_processed", lambda *a, **k: False)
    monkeypatch.setattr(ingest.aurora_writer, "delete_previous_file_rows", lambda *a, **k: None)
    monkeypatch.setattr(ingest.aurora_writer, "insert_accepted",
                        lambda conn, acc, ex, sha, b, delete_previous=True: len(acc))
    monkeypatch.setattr(ingest.aurora_writer, "insert_rejected", lambda *a, **k: 0)
    monkeypatch.setattr(ingest.tracking, "log_file", lambda *a, **k: None)
    monkeypatch.setattr(ingest.metadata_writer, "write_file_metadata", lambda p, r: "s3://x/a.parquet")

    seen = []

    def fake_map(cfg, record, schema_text):
        seen.append((record["source_system"], record["trustee_name"]))
        return [{"target_schema": "brz_webtrustee", "target_table": "deal",
                 "fields": dict(record["extracted_values"])}]

    monkeypatch.setattr(ingest.llm_mapper, "get_mapping", fake_map)

    conn = MagicMock()
    meta = ingest.process_one_file(
        conn, config, {"deal": {"deal_name": "text", "currency": "text"}},
        "deal: deal_name(text)",
        {"key": "raw/WebTrusteeReports/Deutsche Bank/2026/report.csv", "size": 10}, "batch1", None,
    )

    assert meta["source_system"] == WTP
    assert meta["trustee_name"] == "Deutsche Bank"
    # Every extracted row was enriched, not just the first.
    assert seen == [(WTP, "Deutsche Bank"), (WTP, "Deutsche Bank")]


def test_zip_inner_files_inherit_outer_trustee_name(monkeypatch, config):
    # Inner ZIP files use the OUTER zip key's trustee name, not the inner names.
    zip_bytes = _make_zip({
        "internal_name_A.csv": "deal_name,currency\nA1,USD\n",
        "internal_name_B.csv": "deal_name,currency\nB1,EUR\n",
    })
    monkeypatch.setattr(ingest.s3_utils, "download_bytes", lambda *a, **k: zip_bytes)
    monkeypatch.setattr(ingest.tracking, "already_processed", lambda *a, **k: False)
    monkeypatch.setattr(ingest.aurora_writer, "delete_previous_file_rows", lambda *a, **k: None)
    monkeypatch.setattr(ingest.aurora_writer, "insert_accepted",
                        lambda conn, acc, ex, sha, b, delete_previous=True: len(acc))
    monkeypatch.setattr(ingest.aurora_writer, "insert_rejected", lambda *a, **k: 0)
    monkeypatch.setattr(ingest.tracking, "log_file", lambda *a, **k: None)
    monkeypatch.setattr(ingest.metadata_writer, "write_file_metadata", lambda p, r: "s3://x/a.parquet")

    seen = []

    def fake_map(cfg, record, schema_text):
        seen.append((record["source_system"], record["trustee_name"]))
        return [{"target_schema": "brz_webtrustee", "target_table": "deal",
                 "fields": dict(record["extracted_values"])}]

    monkeypatch.setattr(ingest.llm_mapper, "get_mapping", fake_map)

    conn = MagicMock()
    meta = ingest.process_one_file(
        conn, config, {"deal": {"deal_name": "text"}}, "deal: deal_name(text)",
        {"key": "raw/WebTrusteeReports/BNY/archive.zip", "size": 10}, "batch1", None,
    )

    assert meta["source_system"] == WTP
    assert meta["trustee_name"] == "BNY"
    assert seen == [(WTP, "BNY"), (WTP, "BNY")]
