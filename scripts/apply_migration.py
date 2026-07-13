"""
apply_migration.py
------------------
Safely apply ONE additive SQL migration file (e.g. the "Trustee Name" column
add) to the Aurora PostgreSQL database, with guardrails.

It reads settings from environment variables:
  DB_HOST, DB_PORT, DB_NAME, DB_SECRET_ARN, SCHEMA_NAME (default brz_webtrustee)
  MIGRATION_SQL_PATH   -> path to the .sql migration to run
  TARGET_ENVIRONMENT   -> must be development/dev/test (production needs approval)
  ALLOW_PRODUCTION     -> set to "yes" to allow a production target (explicit approval)
  APPLY                -> set to "yes" to actually execute; otherwise DRY RUN only

Safety guarantees (checked BEFORE connecting):
  1. Prints host / database / schema (NEVER passwords or secrets).
  2. Refuses to run against a production target unless ALLOW_PRODUCTION=yes.
  3. Lists the EXACT tables the migration will alter (parsed from the SQL).
  4. Stops if no destination tables can be confidently identified.
  5. Rejects dangerous SQL (DROP TABLE/SCHEMA/DATABASE, TRUNCATE, DELETE FROM).
  6. Runs the whole file in ONE transaction; commits on success, rolls back on error.
  7. Defaults to a DRY RUN (prints the plan and exits) unless APPLY=yes.
"""

import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

# Dangerous keywords that must never appear in a migration we auto-apply.
UNSAFE_KEYWORDS = ["DROP TABLE", "DROP SCHEMA", "DROP DATABASE", "TRUNCATE", "DELETE FROM"]

# Environments we consider safe to apply to without extra approval.
SAFE_ENVIRONMENTS = {"development", "dev", "test", "testing", "local"}


def _strip_sql_comments(sql: str) -> str:
    sql = re.sub(r"/\*.*?\*/", " ", sql, flags=re.DOTALL)
    sql = re.sub(r"--[^\n]*", " ", sql)
    return sql


def _require_env(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        print(f"ERROR: environment variable {name} is not set.")
        sys.exit(1)
    return value


def tables_altered(sql: str) -> list:
    """Parse the DISTINCT 'schema.table' names from ALTER TABLE statements."""
    executable = _strip_sql_comments(sql)
    found = re.findall(r"ALTER\s+TABLE\s+([A-Za-z0-9_.\"]+)", executable, flags=re.IGNORECASE)
    seen, ordered = set(), []
    for name in found:
        clean = name.replace('"', "")
        if clean not in seen:
            seen.add(clean)
            ordered.append(clean)
    return ordered


def validate_migration(sql: str, schema_name: str) -> None:
    """Fail (exit 1) if the migration is unsafe or targets the wrong schema."""
    executable = _strip_sql_comments(sql)
    upper = executable.upper()
    problems = []

    for kw in UNSAFE_KEYWORDS:
        if kw in upper:
            problems.append(f"unsafe keyword in executable SQL: {kw!r}")
    if schema_name.lower() not in executable.lower():
        problems.append(f"target schema {schema_name!r} not referenced in the migration")

    if problems:
        print("VALIDATION FAILED — the migration will NOT be run:")
        for p in problems:
            print(f"  - {p}")
        sys.exit(1)


def main() -> None:
    db_host = _require_env("DB_HOST")
    db_port = int(os.environ.get("DB_PORT", "5432"))
    db_name = _require_env("DB_NAME")
    db_secret_arn = _require_env("DB_SECRET_ARN")
    schema_name = os.environ.get("SCHEMA_NAME", "brz_webtrustee")
    migration_path = _require_env("MIGRATION_SQL_PATH")
    environment = os.environ.get("TARGET_ENVIRONMENT", "").strip().lower()
    allow_production = os.environ.get("ALLOW_PRODUCTION", "").strip().lower() == "yes"
    apply_changes = os.environ.get("APPLY", "").strip().lower() == "yes"

    if not os.path.isabs(migration_path):
        migration_path = os.path.join(ROOT, migration_path)

    # 1. Show the target (never secrets).
    print("=" * 70)
    print("MIGRATION PLAN")
    print(f"  Host        : {db_host}:{db_port}")
    print(f"  Database    : {db_name}")
    print(f"  Schema      : {schema_name}")
    print(f"  Migration   : {migration_path}")
    print(f"  Environment : {environment or '(unset)'}")
    print(f"  Mode        : {'APPLY' if apply_changes else 'DRY RUN (set APPLY=yes to execute)'}")
    print("=" * 70)

    # 2. Read the migration file.
    try:
        with open(migration_path, "r", encoding="utf-8") as f:
            sql = f.read()
    except OSError as exc:
        print(f"ERROR: could not read migration file: {exc}")
        sys.exit(1)

    # 3. Validate safety + schema.
    validate_migration(sql, schema_name)

    # 4. Identify and display the tables that will be altered; stop if none.
    targets = tables_altered(sql)
    if not targets:
        print("ERROR: no destination tables could be identified in the migration. Stopping.")
        sys.exit(1)
    print(f"Tables to be altered ({len(targets)}):")
    for t in targets:
        print(f"  - {t}")

    # 5. Environment gate: production needs explicit approval.
    if environment not in SAFE_ENVIRONMENTS and not allow_production:
        print(
            f"\nSTOP: target environment {environment or '(unset)'!r} is not one of "
            f"{sorted(SAFE_ENVIRONMENTS)}.\n"
            "Set TARGET_ENVIRONMENT to a dev/test value, or ALLOW_PRODUCTION=yes to "
            "approve a production run explicitly."
        )
        sys.exit(2)

    # 6. Dry run stops here without connecting.
    if not apply_changes:
        print("\nDRY RUN complete. No database connection was made. Set APPLY=yes to execute.")
        return

    # 7. Execute in one transaction.
    import psycopg2  # imported lazily so a dry run needs no driver/network
    from src.db_utils import get_db_credentials

    try:
        creds = get_db_credentials(db_secret_arn)
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: could not read DB secret from Secrets Manager: {exc}")
        sys.exit(1)

    try:
        conn = psycopg2.connect(
            host=db_host, port=db_port, dbname=db_name,
            user=creds["username"], password=creds["password"], connect_timeout=15,
        )
        conn.autocommit = False
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: could not connect to the database: {exc}")
        sys.exit(1)

    try:
        with conn.cursor() as cur:
            cur.execute(sql)
        conn.commit()
        print("SUCCESS: migration executed and committed.")

        # Verify: show which of the target tables now have the "Trustee Name" column.
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT table_name FROM information_schema.columns
                WHERE table_schema = %s AND column_name = 'Trustee Name'
                ORDER BY table_name;
                """,
                (schema_name,),
            )
            have = [row[0] for row in cur.fetchall()]
        print(f'Tables with a "Trustee Name" column now: {len(have)}')
        for t in have:
            print(f"  - {t}")
    except Exception as exc:  # noqa: BLE001
        conn.rollback()
        print(f"ERROR: migration failed, transaction rolled back: {exc}")
        sys.exit(1)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
