"""
test_aurora_writer.py
---------------------
Checks that rows are inserted SAFELY:
  * INSERT statements use parameter placeholders (%s), never string-built values.
  * The LLM's raw text is never executed as SQL.
  * Unknown columns are dropped before insert.
  * Rejected/unmapped values are written to rejected_record.
Uses a FAKE DB connection; no real Aurora is touched.
"""

from src import aurora_writer

# Columns that _table_columns() will "find" on the deal table (via fake fetchall).
DEAL_COLUMNS = [
    ("deal_name",), ("currency",), ("source_file_name",), ("source_s3_key",),
    ("source_system",), ("file_sha256",), ("load_batch_id",),
    ("raw_extracted_data",), ("source_metadata",),
]

EXTRACTED = {
    "source_file_name": "example.csv",
    "source_s3_key": "raw/bny/example.csv",
    "source_system": "BNY",
    "file_type": "csv",
    "extracted_values": {"deal_name": "Example Deal"},
}


def _find_insert_call(cursor):
    """Return the (sql, params) of the INSERT statement the code executed."""
    for call in cursor.execute.call_args_list:
        sql = call.args[0]
        if sql.strip().upper().startswith("INSERT INTO"):
            params = call.args[1] if len(call.args) > 1 else None
            return sql, params
    return None, None


def test_insert_uses_parameterized_query(fake_conn):
    # The build should use %s placeholders and pass values separately.
    conn, cursor = fake_conn(fetchall=DEAL_COLUMNS)
    accepted = [{"table": "deal", "fields": {"deal_name": "Example Deal"}, "confidence": 0.9}]

    inserted = aurora_writer.insert_accepted(conn, accepted, EXTRACTED, "hash123", "batch1")

    assert inserted == 1
    sql, params = _find_insert_call(cursor)
    assert sql is not None
    assert '%s' in sql                              # placeholders used
    assert '"brz_webtrustee"."deal"' in sql         # correct quoted schema+table
    assert isinstance(params, list)                 # values passed as parameters
    assert "Example Deal" in params                 # value is a parameter, not inline


def test_raw_llm_sql_is_never_executed(fake_conn):
    # A malicious value must be passed as a parameter, NOT concatenated into SQL.
    conn, cursor = fake_conn(fetchall=DEAL_COLUMNS)
    evil = "'; DROP TABLE deal; --"
    accepted = [{"table": "deal", "fields": {"deal_name": evil}, "confidence": 0.5}]

    aurora_writer.insert_accepted(conn, accepted, EXTRACTED, "hash123", "batch1")

    sql, params = _find_insert_call(cursor)
    assert evil not in sql          # the dangerous text is NOT in the SQL string
    assert evil in params           # it is safely carried as a bound parameter


def test_unknown_columns_are_dropped_before_insert(fake_conn):
    # A column not present on the table must be removed before the insert.
    conn, cursor = fake_conn(fetchall=DEAL_COLUMNS)
    accepted = [{"table": "deal", "fields": {"deal_name": "X", "ghost_column": "Y"}, "confidence": 0.5}]

    aurora_writer.insert_accepted(conn, accepted, EXTRACTED, "hash123", "batch1")

    sql, _params = _find_insert_call(cursor)
    assert "ghost_column" not in sql
    assert "deal_name" in sql


def test_operational_fields_are_added_by_code(fake_conn):
    # Code (not the LLM) should add file_sha256 / load_batch_id when the table
    # has those columns.
    conn, cursor = fake_conn(fetchall=DEAL_COLUMNS)
    accepted = [{"table": "deal", "fields": {"deal_name": "X"}, "confidence": 0.5}]

    aurora_writer.insert_accepted(conn, accepted, EXTRACTED, "hash123", "batch1")

    sql, params = _find_insert_call(cursor)
    assert "file_sha256" in sql
    assert "hash123" in params
    assert "batch1" in params


def test_insert_into_any_validated_table(fake_conn):
    # aurora_writer is generic: it can insert into ANY validated table (here a
    # newly-added table) using parameterized SQL, not just the original few.
    note_dist_columns = [
        ("payment_date",), ("total_distribution_amount",), ("source_file_name",),
        ("source_s3_key",), ("source_system",), ("file_sha256",), ("load_batch_id",),
        ("raw_extracted_data",), ("source_metadata",),
    ]
    conn, cursor = fake_conn(fetchall=note_dist_columns)
    accepted = [{"table": "note_distribution", "fields": {"total_distribution_amount": "1000"}, "confidence": 0.8}]

    inserted = aurora_writer.insert_accepted(conn, accepted, EXTRACTED, "hash123", "batch1")

    assert inserted == 1
    sql, params = _find_insert_call(cursor)
    assert '"brz_webtrustee"."note_distribution"' in sql
    assert "%s" in sql                      # parameterized, not string-built
    assert "1000" in params                 # value carried as a bound parameter


def test_insert_rejected_writes_rejected_records(fake_conn):
    # Rejected and unmapped values should each become a rejected_record row.
    conn, cursor = fake_conn()
    rejected = [{"target_table": "deal", "reason": "bad column", "fields": {"x": 1}}]
    unmapped = [{"unmapped_fields": {"mystery": "v"}, "reason": "no match"}]

    count = aurora_writer.insert_rejected(conn, rejected, unmapped, EXTRACTED, "hash123", "batch1")

    assert count == 2
    # Every executed statement should target the rejected_record table.
    for call in cursor.execute.call_args_list:
        assert "rejected_record" in call.args[0]


def test_db_error_propagates_for_caller_to_handle(fake_conn):
    # If the DB raises during insert, the error should bubble up so the Glue job
    # can roll back and log the failure (tested in the pipeline flow tests).
    conn, cursor = fake_conn(fetchall=DEAL_COLUMNS)
    cursor.execute.side_effect = Exception("simulated DB error")
    accepted = [{"table": "deal", "fields": {"deal_name": "X"}, "confidence": 0.5}]

    try:
        aurora_writer.insert_accepted(conn, accepted, EXTRACTED, "hash123", "batch1")
        raised = False
    except Exception:
        raised = True
    assert raised is True
