"""
conftest.py (project root)
--------------------------
Shared pytest setup and fixtures for the whole test suite.

Why this file exists:
  * It sits at the project root so pytest puts the root on sys.path, which lets
    the tests do `from src import ...` and import the Glue job.
  * It provides small, reusable fixtures: a FAKE database connection (so no real
    Aurora is ever touched) and a ready-made Config object.

No test in this suite ever calls real AWS, real Aurora, or a real LLM.
"""

import os
import sys
from unittest.mock import MagicMock

import pytest

# Make `src` and the `glue_jobs` scripts importable in tests.
ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "glue_jobs"))

from src.config import build_config  # noqa: E402


def make_fake_conn(fetchone=None, fetchall=None):
    """
    Build a FAKE psycopg2-style connection.

    The real code uses:  `with conn.cursor() as cur: cur.execute(...)`
    so we wire a MagicMock cursor into the context manager and let the test
    control what fetchone()/fetchall() return.

    Returns (conn, cursor) so a test can inspect cursor.execute calls.
    """
    conn = MagicMock(name="fake_conn")
    cursor = MagicMock(name="fake_cursor")
    cursor.fetchone.return_value = fetchone
    cursor.fetchall.return_value = fetchall if fetchall is not None else []
    # `with conn.cursor() as cur` -> cur is this cursor mock
    conn.cursor.return_value.__enter__.return_value = cursor
    conn.cursor.return_value.__exit__.return_value = False
    return conn, cursor


@pytest.fixture
def fake_conn():
    """Factory fixture: call fake_conn(fetchone=..., fetchall=...) inside a test."""
    return make_fake_conn


@pytest.fixture
def config():
    """A simple Config with test-only placeholder values (no real endpoints)."""
    return build_config(
        {
            "raw_files_bucket": "test-raw-bucket",
            "raw_files_prefix": "raw/",
            "metadata_output_s3_path": "s3://clarion-raw-ingestion-059314539891/audit/",
            "db_host": "test-host",
            "db_port": "5432",
            "db_name": "test_db",
            "db_schema": "brz_webtrustee",
            "db_secret_arn": "arn:aws:secretsmanager:us-east-1:000000000000:secret:test",
            "llm_provider": "bedrock",
            "llm_model_id": "test-model",
            "llm_region": "us-east-1",
            "llm_secret_arn": "",
            "JOB_NAME": "test-job",
            "JOB_RUN_ID": "test-run-1",
        }
    )
