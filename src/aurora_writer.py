"""
aurora_writer.py
----------------
Writes validated rows into the brz_webtrustee business tables, and writes
rejected/unmapped values into brz_webtrustee.rejected_record.

Idempotency: before inserting a file's rows we delete any previous rows for the
same file (matched by file_sha256) in each target table. This "delete-and-reload
per file" keeps re-runs from creating duplicates without any CDC/SCD2 machinery.

Safety:
  * We only ever touch the brz_webtrustee schema.
  * We build SQL with a fixed, quoted schema name and validated table/column
    names (validation already happened in mapping_validator.py). Values are
    always passed as parameters, never string-formatted into SQL.
"""

import json

SCHEMA = "brz_webtrustee"

# Operational fields the CODE adds (never the LLM). Only added when the target
# table actually has that column.
def _operational_fields(extracted: dict, file_sha256: str, load_batch_id: str) -> dict:
    trustee_name = extracted.get("trustee_name")
    return {
        "source_file_name": extracted.get("source_file_name"),
        "source_s3_key": extracted.get("source_s3_key"),
        "source_system": extracted.get("source_system"),
        # Trustee name is written wherever a matching column exists. Both the
        # snake_case and the quoted "Trustee Name" spellings are offered; the
        # real-column filter in insert_accepted keeps only the one a table
        # actually defines (and drops both when neither exists).
        "trustee_name": trustee_name,
        "Trustee Name": trustee_name,
        "file_sha256": file_sha256,
        "load_batch_id": load_batch_id,
        "raw_extracted_data": json.dumps(extracted.get("extracted_values", {}), default=str),
        "source_metadata": json.dumps(
            {
                "file_type": extracted.get("file_type"),
                "source_s3_key": extracted.get("source_s3_key"),
            },
            default=str,
        ),
    }


def _table_columns(conn, table: str) -> set:
    """Return the set of real column names for a table (used to filter extras)."""
    query = """
        SELECT column_name FROM information_schema.columns
        WHERE table_schema = %s AND table_name = %s;
    """
    with conn.cursor() as cur:
        cur.execute(query, (SCHEMA, table))
        return {row[0] for row in cur.fetchall()}


def delete_previous_file_rows(conn, table: str, file_sha256: str) -> None:
    """Delete this file's earlier rows from one table (idempotent reload)."""
    columns = _table_columns(conn, table)
    if "file_sha256" not in columns:
        return
    sql = f'DELETE FROM "{SCHEMA}"."{table}" WHERE file_sha256 = %s;'
    with conn.cursor() as cur:
        cur.execute(sql, (file_sha256,))


def insert_accepted(conn, accepted: list, extracted: dict, file_sha256: str, load_batch_id: str,
                    delete_previous: bool = True) -> int:
    """
    Insert accepted mappings. Returns the number of rows inserted.

    Each accepted item -> one row in its target table, with operational fields
    merged in. Columns that do not exist on the table are silently dropped
    (they were already validated, this is just a final guard).

    delete_previous: when True (default) clear this file's earlier rows in the
    touched tables first (idempotent reload). Set to False when the caller has
    already cleared them once for the whole file (e.g. multi-row processing),
    so per-row inserts do not wipe rows just inserted for the same file.
    """
    inserted = 0
    ops = _operational_fields(extracted, file_sha256, load_batch_id)

    # Idempotency: clear old rows for this file in the tables we are about to load.
    if delete_previous:
        tables_touched = {item["table"] for item in accepted}
        for table in tables_touched:
            delete_previous_file_rows(conn, table, file_sha256)

    for item in accepted:
        table = item["table"]
        real_columns = _table_columns(conn, table)

        # Start from the LLM's validated fields, then add operational fields
        # that actually exist on this table.
        row = dict(item["fields"])
        for op_col, op_val in ops.items():
            if op_col in real_columns:
                row[op_col] = op_val

        # Final guard: keep only real columns.
        row = {c: v for c, v in row.items() if c in real_columns}
        if not row:
            continue

        col_names = list(row.keys())
        placeholders = ", ".join(["%s"] * len(col_names))
        quoted_cols = ", ".join(f'"{c}"' for c in col_names)
        sql = f'INSERT INTO "{SCHEMA}"."{table}" ({quoted_cols}) VALUES ({placeholders});'
        with conn.cursor() as cur:
            cur.execute(sql, [row[c] for c in col_names])
        inserted += 1

    return inserted


def insert_rejected(conn, rejected: list, unmapped: list, extracted: dict, file_sha256: str, load_batch_id: str) -> int:
    """
    Write rejected and unmapped values into rejected_record. Returns the count of
    rejected_record rows written.
    """
    rows = 0
    sql = f"""
        INSERT INTO "{SCHEMA}".rejected_record
            (source_system, source_file_name, source_s3_key, load_batch_id,
             file_sha256, target_table, rejected_reason, unmapped_fields, raw_extracted_data)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s);
    """
    common = (
        extracted.get("source_system"),
        extracted.get("source_file_name"),
        extracted.get("source_s3_key"),
        load_batch_id,
        file_sha256,
    )
    raw_json = json.dumps(extracted.get("extracted_values", {}), default=str)

    with conn.cursor() as cur:
        for item in rejected:
            cur.execute(
                sql,
                common
                + (
                    item.get("target_table"),
                    item.get("reason", "rejected"),
                    json.dumps(item.get("fields", {}), default=str),
                    raw_json,
                ),
            )
            rows += 1
        for item in unmapped:
            cur.execute(
                sql,
                common
                + (
                    None,
                    item.get("reason", "unmapped"),
                    json.dumps(item.get("unmapped_fields", {}), default=str),
                    raw_json,
                ),
            )
            rows += 1

    return rows
