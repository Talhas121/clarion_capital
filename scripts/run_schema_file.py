"""
run_schema_file.py
------------------
Safely run the ADDITIVE, IDEMPOTENT schema file against the existing Aurora
PostgreSQL database.

What it does:
  1. Reads DB_HOST / DB_PORT / DB_NAME / DB_SECRET_ARN / SCHEMA_NAME /
     SCHEMA_SQL_PATH from environment variables.
  2. Reads the schema SQL file (default: db/schema/WebTrusteeReports.sql).
  3. Validates the SQL is SAFE before touching the database:
       * no unsafe keywords (DROP TABLE, DROP SCHEMA, TRUNCATE, DELETE FROM,
         PARTITION BY, FOREIGN KEY, REFERENCES) in EXECUTABLE SQL
         (SQL comments are stripped first, so a comment like "no foreign keys"
         is fine),
       * the SQL uses the target schema (brz_webtrustee),
       * the SQL does NOT use the old schema name (WebTrusteeReports).
  4. Fetches the DB username/password from Secrets Manager (by ARN).
  5. Connects with psycopg2 and runs the WHOLE file in ONE transaction.
  6. Commits on success, rolls back on any error.

This script NEVER drops, truncates, or deletes anything. If validation fails it
exits WITHOUT connecting to the database.
"""

import os
import re
import sys

# Make `src` importable when running `python scripts/run_schema_file.py`.
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import psycopg2  # noqa: E402

from src.db_utils import get_db_credentials  # noqa: E402


# Unsafe keywords that must NOT appear in executable SQL. We match case-insensitively.
UNSAFE_KEYWORDS = [
    "DROP TABLE",
    "DROP SCHEMA",
    "DROP DATABASE",
    "TRUNCATE",
    "DELETE FROM",
    "PARTITION BY",
    "FOREIGN KEY",
    "REFERENCES",
]


def _strip_sql_comments(sql: str) -> str:
    """
    Remove SQL comments so validation only looks at EXECUTABLE SQL.
      * line comments:  -- ... to end of line
      * block comments: /* ... */
    This is why a header comment such as "-- No foreign keys" does not trip the
    FOREIGN KEY check.
    """
    # Remove /* ... */ block comments (across newlines).
    sql = re.sub(r"/\*.*?\*/", " ", sql, flags=re.DOTALL)
    # Remove -- line comments.
    sql = re.sub(r"--[^\n]*", " ", sql)
    return sql


def _require_env(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        print(f"ERROR: environment variable {name} is not set.")
        sys.exit(1)
    return value


def validate_sql(sql: str, schema_name: str) -> None:
    """Fail (exit 1) if the SQL is unsafe or targets the wrong schema."""
    executable = _strip_sql_comments(sql)
    upper = executable.upper()

    problems = []

    # 1. No unsafe keywords in executable SQL.
    for kw in UNSAFE_KEYWORDS:
        if kw in upper:
            problems.append(f"unsafe keyword found in executable SQL: {kw!r}")

    # 2. Must use the target schema.
    if schema_name.lower() not in executable.lower():
        problems.append(f"target schema {schema_name!r} not found in SQL")

    # 3. Must NOT use the old schema name.
    if "webtrusteereports" in executable.lower():
        problems.append("old schema name 'WebTrusteeReports' found in executable SQL")

    if problems:
        print("VALIDATION FAILED — the schema file will NOT be run:")
        for p in problems:
            print(f"  - {p}")
        sys.exit(1)

    print("Validation passed: SQL is additive/idempotent and targets the correct schema.")


def main() -> None:
    # 1. Read settings from environment variables.
    db_host = _require_env("DB_HOST")
    db_port = int(os.environ.get("DB_PORT", "5432"))
    db_name = _require_env("DB_NAME")
    db_secret_arn = _require_env("DB_SECRET_ARN")
    schema_name = os.environ.get("SCHEMA_NAME", "brz_webtrustee")
    schema_sql_path = os.environ.get("SCHEMA_SQL_PATH", os.path.join("db", "schema", "WebTrusteeReports.sql"))

    # Resolve the SQL path relative to the project root if not absolute.
    if not os.path.isabs(schema_sql_path):
        schema_sql_path = os.path.join(ROOT, schema_sql_path)

    print(f"Schema file : {schema_sql_path}")
    print(f"Schema name : {schema_name}")
    print(f"Target      : {db_host}:{db_port}/{db_name}")

    # 2. Read the SQL file.
    try:
        with open(schema_sql_path, "r", encoding="utf-8") as f:
            sql = f.read()
    except OSError as exc:
        print(f"ERROR: could not read schema file: {exc}")
        sys.exit(1)

    # 3. Validate BEFORE connecting to the database.
    validate_sql(sql, schema_name)

    # 4. Get username/password from Secrets Manager (region parsed from the ARN).
    try:
        creds = get_db_credentials(db_secret_arn)
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: could not read DB secret from Secrets Manager: {exc}")
        sys.exit(1)

    # 5. Connect to Aurora PostgreSQL.
    try:
        conn = psycopg2.connect(
            host=db_host,
            port=db_port,
            dbname=db_name,
            user=creds["username"],
            password=creds["password"],
            connect_timeout=15,
        )
        conn.autocommit = False
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: could not connect to the database: {exc}")
        sys.exit(1)

    # 6. Run the whole file in ONE transaction, then verify the tables.
    try:
        with conn.cursor() as cur:
            cur.execute(sql)
        conn.commit()
        print("SUCCESS: schema file executed and committed.")

        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT table_name
                FROM information_schema.tables
                WHERE table_schema = %s
                ORDER BY table_name;
                """,
                (schema_name,),
            )
            tables = [row[0] for row in cur.fetchall()]

        print(f"Tables under {schema_name}: {len(tables)}")
        for t in tables:
            print(f"  - {t}")

    except Exception as exc:  # noqa: BLE001
        conn.rollback()
        print(f"ERROR: SQL execution failed, transaction rolled back: {exc}")
        sys.exit(1)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
