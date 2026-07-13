"""
test_llm_mapper.py
------------------
Checks the LLM mapper WITHOUT calling real Amazon Bedrock. We mock the Bedrock
call (or the boto3 client) so no network/AWS is touched, and confirm:
  * the configured Qwen model id and region are used
  * different response shapes (clean / fenced / prose / garbage) are handled
  * the model output is only ever DATA (never executed SQL)

The model used is Amazon Bedrock Qwen3 235B A22B 2507
(qwen.qwen3-235b-a22b-2507-v1:0).
"""

import pytest

from src import llm_mapper, mapping_validator
from src.config import build_config


# A config that uses the real placeholder defaults (Bedrock + Qwen, us-east-2).
def _qwen_config():
    return build_config({})


def test_defaults_are_bedrock_qwen():
    # Sanity check: the project's default LLM is Bedrock Qwen3 235B A22B 2507.
    cfg = _qwen_config()
    assert cfg.llm_provider == "bedrock"
    assert cfg.llm_model_id == "qwen.qwen3-235b-a22b-2507-v1:0"
    assert cfg.llm_region == "us-east-2"


def test_call_bedrock_uses_configured_model_and_region(monkeypatch):
    # _call_bedrock should build a bedrock-runtime client in the configured
    # region and call converse() with the configured model id + sampling params.
    captured = {}

    class FakeBedrock:
        def converse(self, modelId, messages, inferenceConfig):
            captured["modelId"] = modelId
            captured["inferenceConfig"] = inferenceConfig
            return {"output": {"message": {"content": [{"text": "[]"}]}}}

    def fake_client(name, region_name=None, config=None):
        captured["client_name"] = name
        captured["region"] = region_name
        return FakeBedrock()

    monkeypatch.setattr(llm_mapper.boto3, "client", fake_client)

    cfg = _qwen_config()
    llm_mapper._call_bedrock(cfg, "some message")

    assert captured["client_name"] == "bedrock-runtime"
    assert captured["region"] == "us-east-2"
    assert captured["modelId"] == "qwen.qwen3-235b-a22b-2507-v1:0"
    # Sampling settings come from Config.
    assert captured["inferenceConfig"]["temperature"] == 0.0
    assert captured["inferenceConfig"]["topP"] == 0.1
    assert captured["inferenceConfig"]["maxTokens"] == 4096


def test_parse_plain_json_array():
    # A clean JSON array parses into a Python list.
    raw = '[{"target_table": "deal", "fields": {"deal_name": "X"}}]'
    parsed = llm_mapper._extract_json(raw)
    assert isinstance(parsed, list)
    assert parsed[0]["target_table"] == "deal"


def test_parse_json_wrapped_in_code_fences():
    # Models often wrap JSON in ```json ... ``` fences; we should still parse it.
    raw = '```json\n[{"target_table": "deal", "fields": {}}]\n```'
    parsed = llm_mapper._extract_json(raw)
    assert parsed[0]["target_table"] == "deal"


def test_parse_json_with_surrounding_prose():
    # Even if the model adds prose, we extract the first JSON array.
    raw = 'Here is your mapping:\n[{"target_table": "deal"}]\nHope that helps!'
    parsed = llm_mapper._extract_json(raw)
    assert parsed[0]["target_table"] == "deal"


def test_invalid_json_raises_valueerror():
    # Garbage with no JSON must raise, so the caller can reject the file.
    with pytest.raises(ValueError):
        llm_mapper._extract_json("this is not json at all")


def test_get_mapping_uses_mocked_bedrock(monkeypatch):
    # get_mapping should call Bedrock and return parsed JSON. We replace the real
    # Bedrock call with a fake so no network/AWS is touched.
    fake_response = '[{"target_schema": "brz_webtrustee", "target_table": "deal", "fields": {"deal_name": "X"}}]'
    monkeypatch.setattr(llm_mapper, "_call_bedrock", lambda cfg, message: fake_response)

    extracted = {"extracted_values": {"deal_name": "X"}, "source_file_name": "a.csv"}
    result = llm_mapper.get_mapping(_qwen_config(), extracted, "deal: deal_name(text)")

    assert result[0]["target_table"] == "deal"


def test_get_mapping_unsupported_provider_raises(monkeypatch):
    # Only Bedrock is supported; anything else must raise.
    cfg = _qwen_config()
    cfg.llm_provider = "some-unknown-provider"
    with pytest.raises(ValueError):
        llm_mapper.get_mapping(cfg, {"extracted_values": {}}, "deal: deal_name(text)")


def test_map_extracted_values_to_schema_parses_response(monkeypatch):
    # The public mapping function should return the parsed model JSON.
    fake_response = '[{"target_schema": "brz_webtrustee", "target_table": "deal", "fields": {"deal_name": "X"}}]'
    monkeypatch.setattr(llm_mapper, "_call_bedrock", lambda cfg, message: fake_response)

    result = llm_mapper.map_extracted_values_to_schema(
        extracted_values={"deal_name": "X"},
        database_schema={"deal": {"deal_name": "text"}},
        source_metadata={"source_file_name": "a.csv"},
        cfg=_qwen_config(),
    )
    assert result[0]["target_table"] == "deal"


def test_map_extracted_values_to_schema_invalid_json_raises(monkeypatch):
    # If Bedrock returns non-JSON, the function raises a clear error.
    monkeypatch.setattr(llm_mapper, "_call_bedrock", lambda cfg, message: "sorry, no json here")
    with pytest.raises(ValueError):
        llm_mapper.map_extracted_values_to_schema(
            extracted_values={"deal_name": "X"},
            database_schema={"deal": {"deal_name": "text"}},
            source_metadata={},
            cfg=_qwen_config(),
        )


def test_llm_output_containing_sql_is_treated_as_data_only(monkeypatch):
    # Even if the model sneaks SQL into a value, it is just a string, not run.
    sql_like = "'; DROP TABLE deal; --"
    fake_response = (
        '[{"target_schema": "brz_webtrustee", "target_table": "deal", '
        f'"fields": {{"deal_name": "{sql_like}"}}}}]'
    )
    monkeypatch.setattr(llm_mapper, "_call_bedrock", lambda cfg, message: fake_response)

    result = llm_mapper.get_mapping(_qwen_config(), {"extracted_values": {}}, "deal: deal_name(text)")
    assert result[0]["fields"]["deal_name"] == sql_like


def test_fake_table_from_model_is_rejected_by_validator(monkeypatch):
    # A model inventing a table is caught by the validation layer.
    fake_response = '[{"target_schema": "brz_webtrustee", "target_table": "evil_table", "fields": {"x": 1}}]'
    monkeypatch.setattr(llm_mapper, "_call_bedrock", lambda cfg, message: fake_response)

    mapping = llm_mapper.get_mapping(_qwen_config(), {"extracted_values": {}}, "deal: deal_name(text)")
    result = mapping_validator.validate_mapping(mapping, {"deal": {"deal_name": "text"}})

    assert result["accepted"] == []
    assert result["rejected"][0]["target_table"] == "evil_table"


def test_fake_column_from_model_is_rejected_by_validator(monkeypatch):
    # A model inventing a column is caught by the validation layer.
    fake_response = (
        '[{"target_schema": "brz_webtrustee", "target_table": "deal", '
        '"fields": {"deal_name": "X", "ghost_col": "Y"}}]'
    )
    monkeypatch.setattr(llm_mapper, "_call_bedrock", lambda cfg, message: fake_response)

    mapping = llm_mapper.get_mapping(_qwen_config(), {"extracted_values": {}}, "deal: deal_name(text)")
    result = mapping_validator.validate_mapping(mapping, {"deal": {"deal_name": "text"}})

    assert result["accepted"][0]["fields"] == {"deal_name": "X"}
    assert "ghost_col" in result["rejected"][0]["fields"]


def test_build_user_message_includes_schema_values_and_metadata():
    # The message sent to the model must include the schema, the values, the
    # source metadata, and the strict rules from the prompt file.
    extracted = {"extracted_values": {"deal_name": "Example"}}
    message = llm_mapper.build_user_message(
        extracted, "deal: deal_name(text)", {"source_file_name": "a.csv"}
    )
    assert "deal_name" in message
    assert "DATABASE_SCHEMA" in message
    assert "EXTRACTED_VALUES" in message
    assert "SOURCE_METADATA" in message
    assert "a.csv" in message
