"""
test_schema_reader.py
---------------------
Checks that we read the live schema from Aurora correctly and only expose the
business tables the LLM is allowed to target. Uses a FAKE DB connection.
"""

from src import schema_reader


def test_read_schema_keeps_only_business_tables(fake_conn):
    # information_schema.columns returns (table_name, column_name, data_type).
    # We include a tracking table (file_ingestion_log) which must be excluded,
    # because the LLM should never target tracking tables.
    rows = [
        ("deal", "deal_name", "text"),
        ("deal", "currency", "text"),
        ("collateral_holding", "asset_id", "text"),
        ("file_ingestion_log", "status", "text"),  # tracking table -> excluded
    ]
    conn, _cursor = fake_conn(fetchall=rows)

    schema_map = schema_reader.read_schema(conn, schema="brz_webtrustee")

    assert "deal" in schema_map
    assert "collateral_holding" in schema_map
    assert "file_ingestion_log" not in schema_map          # excluded on purpose
    assert schema_map["deal"] == {"deal_name": "text", "currency": "text"}


def test_read_schema_returns_expanded_business_tables(fake_conn):
    # schema_reader must discover ALL business tables dynamically (not a fixed
    # short list) and still exclude the three tracking tables.
    rows = [
        ("deal", "deal_name", "text"),
        ("note_distribution", "payment_date", "date"),
        ("security_rating", "credit_rating_code", "text"),
        ("trade", "price", "numeric"),
        ("account_balance", "principal_balance", "numeric"),
        ("deal_parameter", "parameter_value", "numeric"),
        ("file_ingestion_log", "status", "text"),   # tracking -> excluded
        ("load_control", "status", "text"),          # tracking -> excluded
        ("rejected_record", "rejected_reason", "text"),  # tracking -> excluded
    ]
    conn, _cursor = fake_conn(fetchall=rows)

    schema_map = schema_reader.read_schema(conn, schema="brz_webtrustee")

    for table in ["deal", "note_distribution", "security_rating", "trade",
                  "account_balance", "deal_parameter"]:
        assert table in schema_map
    for tracking in schema_reader.TRACKING_TABLES:
        assert tracking not in schema_map


def test_read_schema_hides_surrogate_pk_but_keeps_fk_columns(fake_conn):
    # The auto-generated surrogate PK "<table>_id" must NOT be offered to the LLM,
    # but a same-named FK column on a DIFFERENT table (tranche.deal_id) must stay.
    rows = [
        ("deal", "deal_id", "bigint"),          # surrogate PK -> excluded
        ("deal", "source_deal_id", "text"),     # business id -> kept
        ("deal", "deal_name", "text"),
        ("tranche", "tranche_id", "bigint"),    # surrogate PK -> excluded
        ("tranche", "deal_id", "bigint"),       # FK-style -> KEPT (mappable)
        ("tranche", "tranche_name", "text"),
    ]
    conn, _cursor = fake_conn(fetchall=rows)

    schema_map = schema_reader.read_schema(conn, schema="brz_webtrustee")

    assert "deal_id" not in schema_map["deal"]            # surrogate PK hidden
    assert "source_deal_id" in schema_map["deal"]         # business id available
    assert "tranche_id" not in schema_map["tranche"]      # surrogate PK hidden
    assert "deal_id" in schema_map["tranche"]             # FK column still offered


def test_read_schema_uses_the_given_schema_name(fake_conn):
    # The query must be parameterized with the schema name (no string building).
    conn, cursor = fake_conn(fetchall=[])
    schema_reader.read_schema(conn, schema="brz_webtrustee")

    # The schema name should be passed as a query parameter, not concatenated.
    args, _kwargs = cursor.execute.call_args
    assert args[1] == ("brz_webtrustee",)


def test_schema_for_prompt_formats_tables_and_columns():
    # The prompt-friendly text should list each table with its columns/types.
    schema_map = {"deal": {"deal_name": "text", "currency": "text"}}
    text = schema_reader.schema_for_prompt(schema_map)

    assert "deal:" in text
    assert "deal_name(text)" in text
    assert "currency(text)" in text
