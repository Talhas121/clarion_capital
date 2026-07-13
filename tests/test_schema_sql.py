"""
test_schema_sql.py
------------------
Static checks on db/schema/WebTrusteeReports.sql (no database needed).
Confirms the expanded table set exists, the single schema is used, and that the
file stays additive (no destructive or forbidden SQL).
"""

import os

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))

# All 21 business tables + 3 tracking tables that must be present.
EXPECTED_TABLES = [
    "party", "deal", "obligor", "security", "tranche", "deal_account",
    "deal_party_role", "compliance_test_definition", "note_distribution",
    "collateral_holding", "security_rating", "interest_accrual",
    "amortization_cashflow", "trade", "compliance_test_result",
    "account_balance", "interest_coverage_detail", "waterfall_execution",
    "rating_action", "deal_date", "deal_parameter",
    "file_ingestion_log", "load_control", "rejected_record",
]

# SQL patterns that must NEVER appear (destructive or forbidden for this POC).
FORBIDDEN = ["drop table", "drop schema", "foreign key", "references", "partition by"]


def _read_sql() -> str:
    with open(os.path.join(ROOT, "db", "schema", "WebTrusteeReports.sql"), "r", encoding="utf-8") as f:
        return f.read()


def _sql_without_comments() -> str:
    """
    Return the SQL with '-- ...' comments removed, so a comment that merely
    mentions "no foreign keys" doesn't trip the forbidden-pattern check.
    Only executable SQL is inspected.
    """
    code_lines = []
    for line in _read_sql().splitlines():
        code = line.split("--", 1)[0]  # drop trailing/inline comment
        code_lines.append(code)
    return "\n".join(code_lines)


def test_creates_the_single_schema():
    sql = _read_sql()
    assert "CREATE SCHEMA IF NOT EXISTS brz_webtrustee" in sql


def test_creates_file_ingestion_log_under_brz_webtrustee():
    sql = _read_sql()
    assert "brz_webtrustee.file_ingestion_log" in sql


def test_old_schema_name_is_not_used():
    # The old "WebTrusteeReports" schema must not appear anywhere in the SQL.
    assert "WebTrusteeReports" not in _read_sql()


def test_no_destructive_or_forbidden_sql():
    # Check executable SQL only (comments may mention "no foreign keys" etc.).
    sql = _sql_without_comments().lower()
    for pattern in FORBIDDEN:
        assert pattern not in sql, f"forbidden SQL found: {pattern}"


def test_all_expected_tables_present():
    sql = _read_sql()
    for table in EXPECTED_TABLES:
        assert f"brz_webtrustee.{table}" in sql, f"missing table {table}"


def test_uses_create_table_if_not_exists():
    sql = _read_sql()
    # Every table is created idempotently.
    assert sql.count("CREATE TABLE IF NOT EXISTS") >= len(EXPECTED_TABLES)


def test_upgrades_use_add_column_if_not_exists():
    sql = _read_sql()
    # Existing tables are topped up idempotently, never re-created destructively.
    assert "ADD COLUMN IF NOT EXISTS" in sql


def test_only_the_one_schema_is_referenced():
    # No other schema prefixes (ref/core/stg/etl/load/quarantine) may appear.
    sql = _sql_without_comments().lower()
    for bad_schema in ["ref.", "core.", "stg.", "etl.", "load.", "quarantine."]:
        assert bad_schema not in sql
