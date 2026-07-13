"""
config.py
---------
Reads all settings the pipeline needs and holds them in one small object.

In AWS Glue the settings arrive as job arguments (--key value). When running
locally for testing they can come from environment variables instead. This
module hides that difference so the rest of the code just reads `Config`.
"""

import os
from dataclasses import dataclass


# The one and only PostgreSQL schema this pipeline is allowed to use.
# This is the default; the real value is read from the SCHEMA_NAME Glue argument
# (or env var) in build_config() below, so it stays configurable.
DB_SCHEMA = "brz_webtrustee"

# ---- LLM defaults (Amazon Bedrock - Qwen3 235B A22B 2507) ------------------
# The mapping step uses Amazon Bedrock with the Qwen model below. These are the
# default placeholder values; real values arrive via Glue job arguments / env.
LLM_PROVIDER = "bedrock"
LLM_MODEL_ID = "qwen.qwen3-235b-a22b-2507-v1:0"
LLM_REGION = "us-east-2"          # placeholder; use a region where Qwen is enabled
LLM_TEMPERATURE = 0.0
LLM_MAX_TOKENS = 4096
LLM_TOP_P = 0.1
LLM_TIMEOUT_SECONDS = 120


@dataclass
class Config:
    """All the values the pipeline needs, in one place."""

    raw_files_bucket: str
    raw_files_prefix: str
    metadata_output_s3_path: str

    db_host: str
    db_port: int
    db_name: str
    db_schema: str
    db_secret_arn: str

    llm_provider: str
    llm_model_id: str
    llm_region: str
    llm_temperature: float
    llm_max_tokens: int
    llm_top_p: float
    llm_timeout_seconds: int
    llm_secret_arn: str

    job_name: str
    glue_job_run_id: str


def _get(args: dict, key: str, default: str = "") -> str:
    """
    Look up a value from parsed Glue args first, then environment variables.

    Glue arguments may arrive as lowercase (--llm_model_id) or UPPERCASE
    (--LLM_MODEL_ID), so we check both spellings in the args dict.
    """
    for candidate in (key, key.upper()):
        if candidate in args and args[candidate] not in (None, ""):
            return args[candidate]
    return os.environ.get(key.upper(), default)


def build_config(args: dict) -> Config:
    """
    Build a Config from a dict of resolved job arguments.

    `args` is what Glue's getResolvedOptions() returns (keys without the --).
    """
    return Config(
        # New Glue args use SOURCE_BUCKET / SOURCE_BASE_PREFIX / SCHEMA_NAME.
        # We still accept the older raw_files_* / db_schema names for local runs.
        raw_files_bucket=_get(args, "raw_files_bucket") or _get(args, "source_bucket"),
        raw_files_prefix=(_get(args, "raw_files_prefix") or _get(args, "source_base_prefix") or "raw/"),
        metadata_output_s3_path=_get(args, "metadata_output_s3_path"),
        db_host=_get(args, "db_host"),
        db_port=int(_get(args, "db_port", "5432")),
        db_name=_get(args, "db_name"),
        db_schema=(_get(args, "db_schema") or _get(args, "schema_name") or DB_SCHEMA),
        # Credentials are referenced by Secrets Manager ARN (main). DB_SECRET_NAME
        # is an optional simple fallback only; DB_SECRET_ARN is the supported path.
        db_secret_arn=(_get(args, "db_secret_arn") or _get(args, "db_secret_name")),
        llm_provider=_get(args, "llm_provider", LLM_PROVIDER),
        llm_model_id=_get(args, "llm_model_id", LLM_MODEL_ID),
        llm_region=_get(args, "llm_region", LLM_REGION),
        llm_temperature=float(_get(args, "llm_temperature", str(LLM_TEMPERATURE))),
        llm_max_tokens=int(_get(args, "llm_max_tokens", str(LLM_MAX_TOKENS))),
        llm_top_p=float(_get(args, "llm_top_p", str(LLM_TOP_P))),
        llm_timeout_seconds=int(_get(args, "llm_timeout_seconds", str(LLM_TIMEOUT_SECONDS))),
        llm_secret_arn=_get(args, "llm_secret_arn"),
        job_name=_get(args, "JOB_NAME", "webtrustee-ingest-extract-load"),
        glue_job_run_id=_get(args, "JOB_RUN_ID", "local-run"),
    )
