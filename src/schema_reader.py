"""
schema_reader.py
----------------
Reads the LIVE table/column layout of the brz_webtrustee schema from Aurora.

This is important: the LLM is only allowed to map values into tables and columns
that really exist. So we read the truth from the database and pass it to the LLM,
and we later validate the LLM's answer against this same truth.
"""


# Tracking tables are managed by our own code (not by the LLM), so they are
# never offered to the LLM as mapping targets. Every OTHER table in the schema
# is discovered dynamically, so adding new tables to the SQL file automatically
# makes them available to the LLM — no code change needed here.
TRACKING_TABLES = {
    "file_ingestion_log",
    "load_control",
    "rejected_record",
}


def _is_surrogate_pk(table_name: str, column_name: str) -> bool:
    """
    True if this column is the table's auto-generated surrogate primary key.

    Every business table uses `<table_name>_id` as its identity PRIMARY KEY
    (e.g. deal.deal_id, security.security_id). Postgres generates these, so the
    LLM must never target them. Note this is table-scoped: a FK-style column like
    tranche.deal_id (deal_id on the `tranche` table) is NOT a surrogate PK here
    and stays mappable.
    """
    return column_name == f"{table_name}_id"


def read_schema(conn, schema: str = "brz_webtrustee") -> dict:
    """
    Return a dict describing ALL business tables the LLM may use, discovered live
    from the database:

        {
          "deal": {"deal_name": "text", "currency": "text", ...},
          "note_distribution": {...},
          "security_rating": {...},
          ...
        }

    Every table under the schema is included EXCEPT the tracking tables. We do not
    assume any fixed list, so the expanded table set is picked up automatically.
    """
    query = """
        SELECT table_name, column_name, data_type
        FROM information_schema.columns
        WHERE table_schema = %s
        ORDER BY table_name, ordinal_position;
    """
    schema_map = {}
    with conn.cursor() as cur:
        cur.execute(query, (schema,))
        for table_name, column_name, data_type in cur.fetchall():
            if table_name in TRACKING_TABLES:
                continue
            # Never offer the auto-generated surrogate PK as a mapping target.
            if _is_surrogate_pk(table_name, column_name):
                continue
            schema_map.setdefault(table_name, {})[column_name] = data_type
    return schema_map


def schema_for_prompt(schema_map: dict) -> str:
    """
    Turn the schema dict into a compact, human/LLM-readable text block that we
    paste into the prompt. Example line:

        deal: deal_name(text), currency(text), report_date(date)
    """
    lines = []
    for table, columns in schema_map.items():
        cols = ", ".join(f"{name}({dtype})" for name, dtype in columns.items())
        lines.append(f"{table}: {cols}")
    return "\n".join(lines)
