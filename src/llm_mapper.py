"""
llm_mapper.py
-------------
Sends the extracted values + the live database schema to Amazon Bedrock and gets
back a JSON mapping (which value goes into which table/column).

  * This project uses Qwen3 235B A22B 2507 on Amazon Bedrock.
  * The model is used ONLY for table/column mapping.
  * The model must return JSON only. It never generates SQL.
  * We do NOT trust the output here: the returned JSON is validated by
    mapping_validator.py before anything is inserted into Aurora.
  * Nothing the model returns is ever executed. It is treated as data only.

All Bedrock-specific request/response handling lives in this file, so if the
exact model request/response shape needs adjusting later, only this file changes.
"""

import json
import os

import boto3
from botocore.config import Config as BotoConfig

from src import config as config_module
from src import schema_reader


def load_prompt_template() -> str:
    """Read the strict prompt text from the prompts folder."""
    here = os.path.dirname(os.path.abspath(__file__))
    prompt_path = os.path.join(here, "..", "prompts", "llm_table_mapping_prompt.txt")
    with open(os.path.abspath(prompt_path), "r", encoding="utf-8") as f:
        return f.read()


def build_user_message(extracted: dict, schema_text: str, source_metadata: dict = None) -> str:
    """
    Combine the prompt rules with this file's extracted values, the source file
    metadata, and the allowed schema. The result is the single text prompt we
    send to the model.
    """
    template = load_prompt_template()
    extracted_json = json.dumps(extracted.get("extracted_values", {}), indent=2, default=str)
    metadata_json = json.dumps(source_metadata or {}, indent=2, default=str)
    return (
        f"{template}\n\n"
        f"SOURCE_METADATA:\n{metadata_json}\n\n"
        f"EXTRACTED_VALUES:\n{extracted_json}\n\n"
        f"DATABASE_SCHEMA (only these tables/columns are allowed):\n{schema_text}\n"
    )


def _bedrock_client(cfg):
    """
    Build a Bedrock Runtime client with a request timeout.
    Region and timeout come from Config so they stay fully configurable.
    """
    boto_cfg = BotoConfig(
        read_timeout=cfg.llm_timeout_seconds,
        connect_timeout=cfg.llm_timeout_seconds,
        retries={"max_attempts": 2},
    )
    return boto3.client("bedrock-runtime", region_name=cfg.llm_region, config=boto_cfg)


def _call_bedrock(cfg, message: str) -> str:
    """
    Call Amazon Bedrock (Qwen3 235B A22B 2507) and return the raw text output.

    Uses the modern Bedrock Runtime "converse" API, which gives one consistent
    request/response shape across models. Sampling settings (temperature, top_p,
    max tokens) all come from Config.
    """
    client = _bedrock_client(cfg)
    response = client.converse(
        modelId=cfg.llm_model_id,
        messages=[{"role": "user", "content": [{"text": message}]}],
        inferenceConfig={
            "temperature": cfg.llm_temperature,
            "topP": cfg.llm_top_p,
            "maxTokens": cfg.llm_max_tokens,
        },
    )
    # The converse response nests the text a few levels deep.
    return response["output"]["message"]["content"][0]["text"]


def _extract_json(raw_text: str):
    """
    Be forgiving: pull the first JSON value (array or object) out of the model's
    text, even if it wrapped it in prose or ```code fences```. Returns the parsed
    Python object (usually a list). Raises ValueError if no valid JSON is found.
    """
    text = raw_text.strip()
    # Strip common markdown fences if present.
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:]

    # Prefer a JSON array (our expected shape); fall back to an object.
    start_arr, end_arr = text.find("["), text.rfind("]")
    start_obj, end_obj = text.find("{"), text.rfind("}")

    if start_arr != -1 and end_arr > start_arr:
        return json.loads(text[start_arr : end_arr + 1])
    if start_obj != -1 and end_obj > start_obj:
        return json.loads(text[start_obj : end_obj + 1])

    raise ValueError("LLM response did not contain valid JSON")


# Backwards-compatible alias used by older callers/tests.
def _extract_json_array(raw_text: str):
    """Same as _extract_json, kept for readability where an array is expected."""
    return _extract_json(raw_text)


def get_mapping(cfg, extracted: dict, schema_text: str) -> list:
    """
    Pipeline entry point used by the Glue job. Returns the parsed JSON mapping
    (a Python list). `cfg` is the Config object; provider/model/region/sampling
    all come from it.
    """
    # Pull the non-value fields of `extracted` as source metadata for the model.
    source_metadata = {
        k: v for k, v in extracted.items() if k != "extracted_values"
    }
    message = build_user_message(extracted, schema_text, source_metadata)

    if cfg.llm_provider == "bedrock":
        raw = _call_bedrock(cfg, message)
    else:
        raise ValueError(f"Unsupported llm_provider: {cfg.llm_provider}")

    return _extract_json(raw)


def map_extracted_values_to_schema(
    extracted_values: dict,
    database_schema: dict,
    source_metadata: dict,
    cfg=None,
):
    """
    Public, self-contained mapping function.

    Inputs:
      extracted_values : {column-ish key: value} pulled from one raw file
      database_schema  : {table_name: {column_name: data_type}} (allowed targets)
      source_metadata  : {source_file_name, source_s3_key, source_system, ...}
      cfg              : optional Config; if None, one is built from env defaults
                         (Amazon Bedrock + Qwen3 235B A22B 2507).

    Returns:
      The parsed model mapping (a Python list/dict). This is ONLY a suggestion;
      it must be validated with mapping_validator.validate_mapping before any
      database insert. Nothing returned here is ever executed.

    Raises:
      ValueError if the model does not return valid JSON.
    """
    if cfg is None:
        cfg = config_module.build_config({})

    schema_text = schema_reader.schema_for_prompt(database_schema)
    extracted = {"extracted_values": extracted_values}
    message = build_user_message(extracted, schema_text, source_metadata)

    if cfg.llm_provider == "bedrock":
        raw = _call_bedrock(cfg, message)
    else:
        raise ValueError(f"Unsupported llm_provider: {cfg.llm_provider}")

    return _extract_json(raw)
