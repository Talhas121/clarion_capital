"""
test_migration_trustee_name.py
------------------------------
Checks the "Trustee Name" column migration WITHOUT touching a real database:

  * The schema file and the forward migration add "Trustee Name" to exactly the
    21 Web Trustee business destination tables, and to NONE of the tracking /
    audit tables (file_ingestion_log, load_control, rejected_record).
  * The forward migration is additive only (nullable, no backfill/DROP/NOT NULL),
    so existing rows keep NULL.
  * The downgrade removes ONLY the "Trustee Name" column (nothing else).
  * The safe migration runner parses the target tables and rejects unsafe SQL.

Real upgrade/downgrade execution against Aurora is gated behind the runner's
APPLY=yes + TARGET_ENVIRONMENT guards and is not exercised here (no test DB).
"""

import os
import re
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import apply_migration  # noqa: E402

SCHEMA_FILE = os.path.join(ROOT, "db", "schema", "WebTrusteeReports.sql")
UP_FILE = os.path.join(ROOT, "db", "migrations", "2026-07-13_add_trustee_name.up.sql")
DOWN_FILE = os.path.join(ROOT, "db", "migrations", "2026-07-13_add_trustee_name.down.sql")

# The 21 business destination tables that store per-record Web Trustee data.
BUSINESS_TABLES = [
    "party", "deal", "obligor", "security", "tranche", "deal_account",
    "deal_party_role", "compliance_test_definition", "note_distribution",
    "collateral_holding", "security_rating", "interest_accrual",
    "amortization_cashflow", "trade", "compliance_test_result",
    "account_balance", "interest_coverage_detail", "waterfall_execution",
    "rating_action", "deal_date", "deal_parameter",
]

# Tables that MUST NOT get the column (tracking / reject audit).
EXCLUDED_TABLES = ["file_ingestion_log", "load_control", "rejected_record"]


def _read(path):
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def _executable(path):
    """File contents with SQL comments stripped (so header prose isn't scanned)."""
    return apply_migration._strip_sql_comments(_read(path))


def _add_column_re(table):
    # ALTER TABLE brz_webtrustee.<table> ADD COLUMN IF NOT EXISTS "Trustee Name" TEXT;
    return re.compile(
        rf'ALTER\s+TABLE\s+brz_webtrustee\.{table}\s+ADD\s+COLUMN\s+IF\s+NOT\s+EXISTS\s+"Trustee Name"\s+TEXT',
        re.IGNORECASE,
    )


def _drop_column_re(table):
    return re.compile(
        rf'ALTER\s+TABLE\s+brz_webtrustee\.{table}\s+DROP\s+COLUMN\s+IF\s+EXISTS\s+"Trustee Name"',
        re.IGNORECASE,
    )


# ---- schema file ----------------------------------------------------------

def test_schema_file_adds_trustee_name_to_all_business_tables():
    sql = _read(SCHEMA_FILE)
    for table in BUSINESS_TABLES:
        assert _add_column_re(table).search(sql), f"schema missing Trustee Name for {table}"


def test_schema_file_does_not_add_trustee_name_to_excluded_tables():
    sql = _read(SCHEMA_FILE)
    for table in EXCLUDED_TABLES:
        assert not _add_column_re(table).search(sql), f"{table} must NOT get Trustee Name"


def test_schema_uses_quoted_identifier_not_snake_case():
    # The convention chosen is the quoted "Trustee Name"; snake_case trustee_name
    # must NOT be introduced (do not create both).
    sql = _read(SCHEMA_FILE)
    assert '"Trustee Name"' in sql
    assert "trustee_name" not in sql.lower()


# ---- forward migration ----------------------------------------------------

def test_up_migration_covers_exactly_the_business_tables():
    sql = _read(UP_FILE)
    targets = apply_migration.tables_altered(sql)
    assert sorted(targets) == sorted(f"brz_webtrustee.{t}" for t in BUSINESS_TABLES)


def test_up_migration_is_additive_and_preserves_data():
    sql = _executable(UP_FILE).upper()
    # Purely additive: no destructive or data-changing statements, and the new
    # column is nullable (no NOT NULL / DEFAULT), so existing rows keep NULL.
    for forbidden in ("DROP TABLE", "DROP COLUMN", "DELETE FROM", "TRUNCATE",
                      "UPDATE ", "NOT NULL", "DEFAULT"):
        assert forbidden not in sql, f"forward migration must not contain {forbidden!r}"


def test_up_migration_uses_add_column_if_not_exists():
    sql = _executable(UP_FILE)
    # 21 idempotent ADD COLUMN statements (comments stripped).
    assert len(re.findall(r"ADD\s+COLUMN\s+IF\s+NOT\s+EXISTS", sql, re.IGNORECASE)) == len(BUSINESS_TABLES)


# ---- downgrade ------------------------------------------------------------

def test_down_migration_drops_only_trustee_name():
    sql = _executable(DOWN_FILE)
    # Every DROP COLUMN targets exactly "Trustee Name" and nothing else.
    drops = re.findall(r'DROP\s+COLUMN\s+IF\s+EXISTS\s+("[^"]+")', sql, re.IGNORECASE)
    assert drops, "downgrade should contain DROP COLUMN statements"
    for col in drops:
        assert col == '"Trustee Name"', f"downgrade drops unexpected column: {col!r}"
    # No table-level or data-level destruction.
    upper = sql.upper()
    for forbidden in ("DROP TABLE", "DROP SCHEMA", "TRUNCATE", "DELETE FROM"):
        assert forbidden not in upper


def test_down_migration_covers_the_same_tables_as_up():
    down_targets = apply_migration.tables_altered(_read(DOWN_FILE))
    assert sorted(down_targets) == sorted(f"brz_webtrustee.{t}" for t in BUSINESS_TABLES)


def test_down_only_reverses_this_column_for_each_business_table():
    sql = _read(DOWN_FILE)
    for table in BUSINESS_TABLES:
        assert _drop_column_re(table).search(sql), f"downgrade missing DROP for {table}"


# ---- runner safety helpers ------------------------------------------------

def test_runner_parses_target_tables():
    targets = apply_migration.tables_altered(_read(UP_FILE))
    assert "brz_webtrustee.deal" in targets
    assert len(targets) == len(BUSINESS_TABLES)


def test_runner_validation_passes_for_the_real_migration():
    # Should not raise/exit for a safe, correctly-scoped migration.
    apply_migration.validate_migration(_read(UP_FILE), "brz_webtrustee")


def test_runner_validation_rejects_unsafe_sql():
    bad = 'ALTER TABLE brz_webtrustee.deal ADD COLUMN "Trustee Name" TEXT;\nDROP TABLE brz_webtrustee.deal;'
    with pytest.raises(SystemExit):
        apply_migration.validate_migration(bad, "brz_webtrustee")


def test_runner_stops_when_no_tables_identified():
    assert apply_migration.tables_altered("SELECT 1;") == []
