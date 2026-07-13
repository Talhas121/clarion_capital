"""
db_setup.py
-----------
Creates the brz_webtrustee schema and tables by running the idempotent
SQL file db/schema/WebTrusteeReports.sql.

This is ADDITIVE and SAFE to run repeatedly (all statements use IF NOT EXISTS).
It never drops anything.

Run it once before the first ingest, and again whenever the schema file changes.

Usage (locally or as a Glue Python Shell job). Settings come from either Glue
job arguments (--db_host ... etc.) or environment variables (DB_HOST ...):

    python glue_jobs/db_setup.py
"""

import os
import sys

# Make the src/ package importable whether run locally or in Glue.
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from src.config import build_config  # noqa: E402
from src.db_utils import connect     # noqa: E402


def _resolve_args() -> dict:
    """
    Read settings. In real Glue we would use getResolvedOptions; for a small
    setup script we accept plain environment variables so it is easy to run.
    """
    keys = ["db_host", "db_port", "db_name", "db_schema", "db_secret_arn"]
    return {k: os.environ.get(k.upper(), "") for k in keys}


def _schema_sql_path() -> str:
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.abspath(os.path.join(here, "..", "db", "schema", "WebTrusteeReports.sql"))


def main() -> None:
    config = build_config(_resolve_args())

    sql_path = _schema_sql_path()
    with open(sql_path, "r", encoding="utf-8") as f:
        sql = f.read()

    print(f"Connecting to {config.db_host}:{config.db_port}/{config.db_name} ...")
    conn = connect(config, region=config.llm_region or None)
    try:
        with conn.cursor() as cur:
            # The file is idempotent; run it as a single script.
            cur.execute(sql)
        conn.commit()
        print(f'Schema "{config.db_schema}" is ready (created or already existed).')
    except Exception as exc:  # noqa: BLE001
        conn.rollback()
        print(f"Schema setup failed: {exc}")
        raise
    finally:
        conn.close()


if __name__ == "__main__":
    main()
