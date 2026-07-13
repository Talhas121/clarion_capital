"""
cleanup_tables.py
-----------------
Safely DELETE ALL ROWS from every application table in one schema of the Aurora
PostgreSQL database. It removes DATA ONLY -- it never drops, alters, renames,
recreates, or otherwise changes any table, schema, column, constraint, index,
view, sequence, function, or other database object.

Settings come from environment variables (same style as the other scripts):
  DB_HOST, DB_PORT, DB_NAME, DB_SECRET_ARN, SCHEMA_NAME (default brz_webtrustee)
  TARGET_ENVIRONMENT -> must be development/dev/test (production needs approval)
  ALLOW_PRODUCTION   -> "yes" to approve a production target explicitly
  APPLY              -> "yes" to actually delete; otherwise DRY RUN only

Safety guarantees:
  1. Prints host / database / schema (NEVER passwords or secrets).
  2. Refuses non-dev/test targets unless ALLOW_PRODUCTION=yes.
  3. Only touches BASE TABLES in the ONE target application schema; system
     schemas (pg_catalog, information_schema) are never in scope.
  4. Skips migration-history tables (alembic_version, schema_migrations,
     flyway_schema_history) unless you opt in.
  5. Lists every table and its current row count BEFORE deleting anything.
  6. Stops if host / database / schema cannot be confidently determined, or if
     no application tables are found.
  7. Deletes with DELETE FROM (never DROP/TRUNCATE), child tables before parent
     tables based on foreign-key dependencies, inside ONE transaction. Any error
     rolls the WHOLE thing back. Defaults to a DRY RUN unless APPLY=yes.
  8. Foreign-key constraints are left completely untouched (never disabled).
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

SAFE_ENVIRONMENTS = {"development", "dev", "test", "testing", "local"}

# Migration-history tables that must NOT be cleared (they are not app data).
MIGRATION_HISTORY_TABLES = {"alembic_version", "schema_migrations", "flyway_schema_history"}


def _require_env(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        print(f"ERROR: environment variable {name} is not set. Stopping.")
        sys.exit(1)
    return value


def discover_tables(cur, schema: str) -> list:
    """Return the BASE TABLE names in `schema` (views/system tables excluded)."""
    cur.execute(
        """
        SELECT table_name
        FROM information_schema.tables
        WHERE table_schema = %s
          AND table_type = 'BASE TABLE'
        ORDER BY table_name;
        """,
        (schema,),
    )
    return [row[0] for row in cur.fetchall()]


def fk_edges(cur, schema: str) -> list:
    """Return (child_table, parent_table) foreign-key edges within the schema."""
    cur.execute(
        """
        SELECT c.conrelid::regclass::text AS child,
               c.confrelid::regclass::text AS parent
        FROM pg_constraint c
        JOIN pg_namespace n ON n.oid = c.connamespace
        WHERE c.contype = 'f' AND n.nspname = %s;
        """,
        (schema,),
    )
    edges = []
    for child, parent in cur.fetchall():
        edges.append((child.split(".")[-1].strip('"'), parent.split(".")[-1].strip('"')))
    return edges


def delete_order(tables: list, edges: list) -> list:
    """
    Order tables so a child (referencing) table is deleted BEFORE the parent it
    references. Topological sort (Kahn) over edges child->parent. Falls back to
    the given order for any tables caught in an unexpected FK cycle.
    """
    table_set = set(tables)
    # in_degree[parent] counts how many children reference it.
    in_degree = {t: 0 for t in tables}
    children_of = {t: [] for t in tables}
    for child, parent in edges:
        if child in table_set and parent in table_set:
            in_degree[parent] += 1
            children_of[child].append(parent)

    queue = [t for t in tables if in_degree[t] == 0]  # not referenced by anyone
    ordered = []
    while queue:
        node = queue.pop(0)
        ordered.append(node)
        for parent in children_of[node]:
            in_degree[parent] -= 1
            if in_degree[parent] == 0:
                queue.append(parent)

    # Append any remaining (cycle) tables so nothing is silently skipped.
    for t in tables:
        if t not in ordered:
            ordered.append(t)
    return ordered


def main() -> None:
    db_host = _require_env("DB_HOST")
    db_port = int(os.environ.get("DB_PORT", "5432"))
    db_name = _require_env("DB_NAME")
    db_secret_arn = _require_env("DB_SECRET_ARN")
    schema = os.environ.get("SCHEMA_NAME", "brz_webtrustee").strip()
    environment = os.environ.get("TARGET_ENVIRONMENT", "").strip().lower()
    allow_production = os.environ.get("ALLOW_PRODUCTION", "").strip().lower() == "yes"
    apply_changes = os.environ.get("APPLY", "").strip().lower() == "yes"

    if not schema:
        print("ERROR: SCHEMA_NAME resolved to empty. Stopping.")
        sys.exit(1)

    print("=" * 70)
    print("TABLE CLEANUP PLAN (DATA ONLY -- no DROP/ALTER/TRUNCATE)")
    print(f"  Host        : {db_host}:{db_port}")
    print(f"  Database    : {db_name}")
    print(f"  Schema      : {schema}")
    print(f"  Environment : {environment or '(unset)'}")
    print(f"  Mode        : {'APPLY (rows will be deleted)' if apply_changes else 'DRY RUN (set APPLY=yes to delete)'}")
    print("=" * 70)

    # Environment gate BEFORE connecting.
    if environment not in SAFE_ENVIRONMENTS and not allow_production:
        print(
            f"STOP: target environment {environment or '(unset)'!r} is not one of "
            f"{sorted(SAFE_ENVIRONMENTS)}.\n"
            "Set TARGET_ENVIRONMENT to a dev/test value, or ALLOW_PRODUCTION=yes to "
            "approve a production run explicitly."
        )
        sys.exit(2)

    import psycopg2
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
            all_tables = discover_tables(cur, schema)
            if not all_tables:
                print(f"STOP: no application (BASE TABLE) objects found in schema {schema!r}.")
                sys.exit(1)

            # Decide which tables to clean vs skip.
            targets, skipped = [], []
            for t in all_tables:
                if t in MIGRATION_HISTORY_TABLES:
                    skipped.append((t, "migration-history table (excluded)"))
                else:
                    targets.append(t)

            edges = fk_edges(cur, schema)
            ordered = delete_order(targets, edges)

            # Current row counts (shown before any deletion).
            counts = {}
            for t in ordered:
                cur.execute(f'SELECT count(*) FROM "{schema}"."{t}";')
                counts[t] = cur.fetchone()[0]

            print(f"\nForeign-key edges found: {len(edges)}")
            print(f"Tables to clean ({len(ordered)}), in child->parent delete order:")
            for t in ordered:
                print(f"  - {schema}.{t}  (rows: {counts[t]})")
            if skipped:
                print("\nSkipped tables:")
                for t, why in skipped:
                    print(f"  - {schema}.{t}: {why}")
            print(f"\nTotal rows currently in scope: {sum(counts.values())}")

            if not apply_changes:
                print("\nDRY RUN complete. No rows were deleted. Set APPLY=yes to execute.")
                conn.rollback()
                return

            # ---- delete inside the open transaction ----
            deleted = {}
            for t in ordered:
                cur.execute(f'DELETE FROM "{schema}"."{t}";')
                deleted[t] = cur.rowcount

            # Verify every targeted table is now empty BEFORE committing.
            remaining = {}
            for t in ordered:
                cur.execute(f'SELECT count(*) FROM "{schema}"."{t}";')
                remaining[t] = cur.fetchone()[0]
            leftover = {t: n for t, n in remaining.items() if n != 0}
            if leftover:
                conn.rollback()
                print(f"ERROR: some tables still had rows after DELETE: {leftover}. Rolled back.")
                sys.exit(1)

        conn.commit()

        print("\nSUCCESS: all deletions committed in a single transaction.")
        print("Rows deleted per table:")
        for t in ordered:
            print(f"  - {schema}.{t}: {deleted[t]} deleted -> now {remaining[t]} rows")
        print(f"\nTotal rows deleted: {sum(deleted.values())}")
        print("Verification: every targeted table now contains 0 rows (checked pre-commit).")
        print("No tables or database objects were dropped or altered (DELETE FROM only).")
        if skipped:
            print("Skipped:")
            for t, why in skipped:
                print(f"  - {schema}.{t}: {why}")

    except Exception as exc:  # noqa: BLE001
        conn.rollback()
        print(f"ERROR: cleanup failed, transaction rolled back (no data changed): {exc}")
        sys.exit(1)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
