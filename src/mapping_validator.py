"""
mapping_validator.py
--------------------
Never trust the LLM blindly. This module checks the LLM's JSON mapping against
the REAL schema we read from Aurora, and splits it into:

  * accepted  -> safe to insert (real table, real columns, sane types)
  * rejected  -> could not be trusted (bad table/column/type) -> rejected_record
  * unmapped  -> the LLM itself said it had no home for these  -> rejected_record

The rule of thumb: if in doubt, reject rather than insert bad data.
"""

from decimal import Decimal, InvalidOperation

# The one schema the whole pipeline is allowed to use. Any other value
# (including the old "WebTrusteeReports") is rejected.
ALLOWED_SCHEMA = "brz_webtrustee"

# Postgres data types we treat as "numeric-ish" for a light type sanity check.
_NUMERIC_TYPES = {"integer", "bigint", "numeric", "double precision", "real", "smallint"}


def _looks_numeric(value) -> bool:
    """Return True if the value can reasonably be treated as a number."""
    if isinstance(value, (int, float, Decimal)):
        return True
    if isinstance(value, str):
        try:
            Decimal(value.replace(",", "").strip())
            return True
        except (InvalidOperation, ValueError):
            return False
    return False


def _value_type_ok(value, pg_type: str) -> bool:
    """
    Light-touch type check. We only guard the obvious mistake of putting clearly
    non-numeric text into a numeric column. Everything else is allowed through
    (Postgres will do the final casting on insert).
    """
    if value is None:
        return True
    if pg_type in _NUMERIC_TYPES:
        return _looks_numeric(value)
    return True


def validate_mapping(mapping: list, schema_map: dict) -> dict:
    """
    Validate the LLM mapping list against schema_map (from schema_reader.read_schema).

    Returns:
        {
          "accepted": [ {"table": ..., "fields": {...}, "confidence": ...}, ... ],
          "rejected": [ {"target_table": ..., "reason": ..., "fields": {...}}, ... ],
          "unmapped": [ {"unmapped_fields": {...}, "reason": ...}, ... ],
        }
    """
    accepted = []
    rejected = []
    unmapped = []

    if not isinstance(mapping, list):
        rejected.append({"target_table": None, "reason": "LLM output was not a JSON array", "fields": {}})
        return {"accepted": accepted, "rejected": rejected, "unmapped": unmapped}

    for item in mapping:
        if not isinstance(item, dict):
            rejected.append({"target_table": None, "reason": "mapping item was not an object", "fields": {}})
            continue

        # Case 1: the LLM explicitly reported unmapped values.
        if "unmapped_fields" in item:
            unmapped.append(
                {
                    "unmapped_fields": item.get("unmapped_fields", {}),
                    "reason": item.get("reason", "unmapped by LLM"),
                }
            )
            continue

        # Case 2: a real mapping object.
        target_schema = item.get("target_schema")
        target_table = item.get("target_table")
        fields = item.get("fields", {})
        confidence = item.get("confidence")

        if target_schema != ALLOWED_SCHEMA:
            rejected.append({"target_table": target_table, "reason": f"schema must be {ALLOWED_SCHEMA}", "fields": fields})
            continue

        if target_table not in schema_map:
            rejected.append({"target_table": target_table, "reason": "table does not exist in schema", "fields": fields})
            continue

        if not isinstance(fields, dict) or not fields:
            rejected.append({"target_table": target_table, "reason": "no fields provided", "fields": fields})
            continue

        real_columns = schema_map[target_table]
        clean_fields = {}
        bad_fields = {}

        # The table's auto-generated surrogate primary key and the matching
        # source-id column (e.g. deal -> deal_id / source_deal_id).
        surrogate_pk = f"{target_table}_id"
        source_id_col = f"source_{target_table}_id"

        for col, val in fields.items():
            # Never insert the surrogate PK: Postgres generates it, and writing a
            # source value here causes duplicate-key errors. If the file carried
            # its own identifier (e.g. "Deal_ID") the LLM put here, keep it in the
            # matching source_<table>_id column instead (that column is plain TEXT
            # with no unique constraint, so the value may repeat freely). If there
            # is no such column, drop it silently and let the PK auto-generate.
            if col == surrogate_pk:
                if val is not None and source_id_col in real_columns and source_id_col not in fields:
                    clean_fields.setdefault(source_id_col, str(val))
                continue
            if col not in real_columns:
                bad_fields[col] = val
                continue
            if not _value_type_ok(val, real_columns[col]):
                bad_fields[col] = val
                continue
            clean_fields[col] = val

        # Keep the columns that passed; report the ones that failed.
        if clean_fields:
            accepted.append({"table": target_table, "fields": clean_fields, "confidence": confidence})
        if bad_fields:
            rejected.append(
                {
                    "target_table": target_table,
                    "reason": "unknown columns or bad value types",
                    "fields": bad_fields,
                }
            )

    return {"accepted": accepted, "rejected": rejected, "unmapped": unmapped}
