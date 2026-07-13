"""
test_db_secret_arn.py
---------------------
Checks the existing-DB-by-Secrets-Manager-ARN wiring in Python:
  * config reads DB_SECRET_ARN (and does not require DB_SECRET_NAME)
  * config maps the new SOURCE_* / SCHEMA_NAME Glue args
  * db_utils fetches the secret by ARN and connects with host/port/db/user/pass
  * raw files are discovered dynamically under source_base_prefix

Secrets Manager and psycopg2 are mocked, so no real AWS or DB is touched.
"""

import json
import types

from src import db_utils, s3_utils
from src.config import build_config

REAL_ARN = "arn:aws:secretsmanager:us-east-1:059314539891:secret:rds!cluster-131e1fca-8d88-4f53-8fbb-86040240d155-FBQACJ"


# ---- config ---------------------------------------------------------------

def test_config_reads_db_secret_arn():
    # The Glue arg --DB_SECRET_ARN (uppercase) must land in config.db_secret_arn.
    cfg = build_config({"DB_SECRET_ARN": REAL_ARN})
    assert cfg.db_secret_arn == REAL_ARN


def test_config_does_not_require_db_secret_name():
    # Providing only DB_SECRET_ARN is enough; DB_SECRET_NAME is not needed.
    cfg = build_config({"DB_SECRET_ARN": "arn:aws:secretsmanager:us-east-1:1:secret:x"})
    assert cfg.db_secret_arn == "arn:aws:secretsmanager:us-east-1:1:secret:x"


def test_config_maps_source_and_schema_args():
    # New Glue args map onto the pipeline's bucket/prefix/schema fields.
    cfg = build_config({
        "SOURCE_BUCKET": "clarion-raw-ingestion-059314539891",
        "SOURCE_BASE_PREFIX": "raw/WebTrusteeReports/",
        "SCHEMA_NAME": "brz_webtrustee",
        "DB_HOST": "clo-automation.cluster-cbu6zhlkffil.us-east-1.rds.amazonaws.com",
        "DB_PORT": "5432",
        "DB_NAME": "clo_automation_bronze",
    })
    assert cfg.raw_files_bucket == "clarion-raw-ingestion-059314539891"
    assert cfg.raw_files_prefix == "raw/WebTrusteeReports/"
    assert cfg.db_schema == "brz_webtrustee"
    assert cfg.db_name == "clo_automation_bronze"
    assert cfg.db_port == 5432


# ---- db_utils: fetch secret by ARN ----------------------------------------

def test_get_db_credentials_uses_arn_and_region(monkeypatch):
    # get_db_credentials must call get_secret_value(SecretId=<the ARN>) and build
    # the client in the region parsed from the ARN (us-east-1 here).
    captured = {}

    class FakeSecrets:
        def get_secret_value(self, SecretId):
            captured["SecretId"] = SecretId
            return {"SecretString": json.dumps({"username": "clarion_admin", "password": "s3cret"})}

    def fake_client(service, region_name=None):
        captured["service"] = service
        captured["region"] = region_name
        return FakeSecrets()

    monkeypatch.setattr(db_utils.boto3, "client", fake_client)

    creds = db_utils.get_db_credentials(REAL_ARN)

    assert captured["service"] == "secretsmanager"
    assert captured["SecretId"] == REAL_ARN       # looked up by ARN, not name
    assert captured["region"] == "us-east-1"      # region parsed from the ARN
    assert creds["username"] == "clarion_admin"
    assert creds["password"] == "s3cret"


# ---- db_utils: connect using host/port/db + secret user/pass --------------

def test_connect_uses_config_and_secret(monkeypatch, config):
    # connect() should use host/port/db from Config and user/pass from the secret.
    monkeypatch.setattr(
        db_utils, "get_db_credentials",
        lambda arn, region=None: {"username": "clarion_admin", "password": "s3cret"},
    )

    captured = {}

    def fake_pg_connect(**kwargs):
        captured.update(kwargs)
        return types.SimpleNamespace(autocommit=None)

    monkeypatch.setattr(db_utils.psycopg2, "connect", fake_pg_connect)

    config.db_host = "clo-automation.cluster-cbu6zhlkffil.us-east-1.rds.amazonaws.com"
    config.db_port = 5432
    config.db_name = "clo_automation_bronze"
    config.db_secret_arn = REAL_ARN

    db_utils.connect(config)

    assert captured["host"] == config.db_host
    assert captured["port"] == 5432
    assert captured["dbname"] == "clo_automation_bronze"
    assert captured["user"] == "clarion_admin"
    assert captured["password"] == "s3cret"


# ---- dynamic source-system folder discovery -------------------------------

def test_list_raw_files_discovers_under_base_prefix(monkeypatch):
    # Files are discovered dynamically under raw/WebTrusteeReports/, including
    # nested source-system folders (BNY/, DB/). Folder markers are skipped.
    class FakePaginator:
        def paginate(self, Bucket, Prefix):
            assert Prefix == "raw/WebTrusteeReports/"
            return [{
                "Contents": [
                    {"Key": "raw/WebTrusteeReports/BNY/report1.csv", "Size": 10},
                    {"Key": "raw/WebTrusteeReports/", "Size": 0},          # folder marker
                    {"Key": "raw/WebTrusteeReports/DB/report2.xlsx", "Size": 20},
                ]
            }]

    class FakeS3:
        def get_paginator(self, _name):
            return FakePaginator()

    monkeypatch.setattr(s3_utils.boto3, "client", lambda *a, **k: FakeS3())

    files = s3_utils.list_raw_files("clarion-raw-ingestion-059314539891", "raw/WebTrusteeReports/")
    keys = [f["key"] for f in files]

    assert "raw/WebTrusteeReports/BNY/report1.csv" in keys
    assert "raw/WebTrusteeReports/DB/report2.xlsx" in keys
    assert "raw/WebTrusteeReports/" not in keys
