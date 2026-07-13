"""
db_utils.py
-----------
Everything about connecting to Aurora PostgreSQL:
  * read the DB username/password from Secrets Manager (by ARN)
  * open a psycopg2 connection

We keep credentials in Secrets Manager and NEVER hardcode a username/password.
The pipeline references the secret only by its Secrets Manager ARN, for example:
  arn:aws:secretsmanager:us-east-1:059314539891:secret:rds!cluster-...-FBQACJ
"""

import json

import boto3
import psycopg2


def _region_from_arn(secret_arn: str):
    """
    Pull the region out of a Secrets Manager ARN so we call the right endpoint.

    ARN shape: arn:aws:secretsmanager:<region>:<account>:secret:<name>
    Returns the region (e.g. "us-east-1"), or None if this is not an ARN.
    """
    if not secret_arn or not secret_arn.startswith("arn:"):
        return None
    parts = secret_arn.split(":")
    return parts[3] if len(parts) > 3 else None


def get_db_credentials(secret_arn: str, region: str = None) -> dict:
    """
    Read a DB secret from Secrets Manager using its ARN.

    We build the client in the secret's own region (parsed from the ARN) so the
    lookup works even if the rest of the job runs in a different region.

    Supports common RDS secret formats, e.g.:
        {"username": "...", "password": "..."}
    Returns a dict that always has "username" and "password".
    """
    client_region = _region_from_arn(secret_arn) or region
    client = (
        boto3.client("secretsmanager", region_name=client_region)
        if client_region
        else boto3.client("secretsmanager")
    )

    response = client.get_secret_value(SecretId=secret_arn)
    secret = json.loads(response["SecretString"])

    # Different RDS secret formats use slightly different key names.
    username = secret.get("username") or secret.get("user")
    password = secret.get("password")
    return {"username": username, "password": password, "raw": secret}


def connect(config, region: str = None):
    """
    Open a psycopg2 connection to Aurora using:
      host     = config.db_host
      port     = config.db_port
      database = config.db_name
      username = secret["username"]   (from Secrets Manager)
      password = secret["password"]   (from Secrets Manager)

    `config` is the Config object from config.py. `region` is only a fallback if
    the secret id is not a full ARN.
    """
    creds = get_db_credentials(config.db_secret_arn, region=region)
    conn = psycopg2.connect(
        host=config.db_host,
        port=config.db_port,
        dbname=config.db_name,
        user=creds["username"],
        password=creds["password"],
        connect_timeout=15,
    )
    conn.autocommit = False
    return conn
