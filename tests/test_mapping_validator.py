"""
test_mapping_validator.py
-------------------------
Checks that the LLM's JSON mapping is validated against the REAL schema before
anything is inserted. The validator is the safety gate: bad tables, bad columns,
wrong schema, and bad value types must be rejected.
"""

from src import mapping_validator

# A pretend "real" schema, like schema_reader.read_schema would return.
SCHEMA = {
    "deal": {"deal_name": "text", "currency": "text", "report_date": "date"},
    "collateral_holding": {"asset_id": "text", "current_balance": "numeric"},
}


def test_valid_mapping_is_accepted():
    # A clean mapping into a real table with real columns should be accepted.
    mapping = [
        {
            "target_schema": "brz_webtrustee",
            "target_table": "deal",
            "operation": "insert",
            "confidence": 0.9,
            "fields": {"deal_name": "Example Deal", "currency": "USD"},
        }
    ]
    result = mapping_validator.validate_mapping(mapping, SCHEMA)

    assert len(result["accepted"]) == 1
    assert result["accepted"][0]["table"] == "deal"
    assert result["accepted"][0]["fields"]["deal_name"] == "Example Deal"
    assert result["rejected"] == []


def test_wrong_schema_is_rejected():
    # target_schema must be exactly "brz_webtrustee".
    mapping = [
        {"target_schema": "core", "target_table": "deal", "fields": {"deal_name": "X"}}
    ]
    result = mapping_validator.validate_mapping(mapping, SCHEMA)

    assert result["accepted"] == []
    assert len(result["rejected"]) == 1
    assert "schema" in result["rejected"][0]["reason"].lower()


def test_old_webtrustee_schema_is_rejected():
    # The old "WebTrusteeReports" schema name must NOT be accepted anymore.
    mapping = [
        {"target_schema": "WebTrusteeReports", "target_table": "deal", "fields": {"deal_name": "X"}}
    ]
    result = mapping_validator.validate_mapping(mapping, SCHEMA)

    assert result["accepted"] == []
    assert len(result["rejected"]) == 1
    assert "schema" in result["rejected"][0]["reason"].lower()


def test_brz_webtrustee_schema_is_accepted():
    # The new schema name is the only allowed target_schema.
    mapping = [
        {"target_schema": "brz_webtrustee", "target_table": "deal", "fields": {"deal_name": "X"}}
    ]
    result = mapping_validator.validate_mapping(mapping, SCHEMA)

    assert len(result["accepted"]) == 1
    assert result["accepted"][0]["table"] == "deal"


def test_fake_table_name_is_rejected():
    # A table that does not exist in the provided schema must be rejected.
    mapping = [
        {
            "target_schema": "brz_webtrustee",
            "target_table": "made_up_table",
            "fields": {"deal_name": "X"},
        }
    ]
    result = mapping_validator.validate_mapping(mapping, SCHEMA)

    assert result["accepted"] == []
    assert result["rejected"][0]["target_table"] == "made_up_table"


def test_fake_column_name_is_rejected():
    # Real table but a column that does not exist -> that column is rejected.
    mapping = [
        {
            "target_schema": "brz_webtrustee",
            "target_table": "deal",
            "fields": {"deal_name": "Example", "not_a_real_column": "oops"},
        }
    ]
    result = mapping_validator.validate_mapping(mapping, SCHEMA)

    # The good column is accepted, the bad one is reported as rejected.
    assert result["accepted"][0]["fields"] == {"deal_name": "Example"}
    assert "not_a_real_column" in result["rejected"][0]["fields"]


def test_bad_value_type_for_numeric_column_is_rejected():
    # current_balance is numeric; a clearly non-numeric string must be rejected.
    mapping = [
        {
            "target_schema": "brz_webtrustee",
            "target_table": "collateral_holding",
            "fields": {"asset_id": "ABC", "current_balance": "not-a-number"},
        }
    ]
    result = mapping_validator.validate_mapping(mapping, SCHEMA)

    assert result["accepted"][0]["fields"] == {"asset_id": "ABC"}
    assert "current_balance" in result["rejected"][0]["fields"]


def test_numeric_string_is_allowed():
    # "1,000000" style numeric strings should pass the numeric check.
    mapping = [
        {
            "target_schema": "brz_webtrustee",
            "target_table": "collateral_holding",
            "fields": {"current_balance": "1000000"},
        }
    ]
    result = mapping_validator.validate_mapping(mapping, SCHEMA)
    assert result["accepted"][0]["fields"]["current_balance"] == "1000000"


def test_accepts_mappings_into_expanded_tables():
    # The validator must accept mappings into any real table in the expanded set.
    big_schema = {
        "note_distribution": {"payment_date": "date", "total_distribution_amount": "numeric"},
        "security_rating": {"credit_rating_code": "text"},
        "trade": {"price": "numeric"},
        "account_balance": {"principal_balance": "numeric"},
        "deal_parameter": {"parameter_code": "text", "parameter_value": "numeric"},
    }
    mapping = [
        {"target_schema": "brz_webtrustee", "target_table": "note_distribution", "fields": {"total_distribution_amount": "1000"}},
        {"target_schema": "brz_webtrustee", "target_table": "security_rating", "fields": {"credit_rating_code": "AAA"}},
        {"target_schema": "brz_webtrustee", "target_table": "trade", "fields": {"price": "99.5"}},
        {"target_schema": "brz_webtrustee", "target_table": "account_balance", "fields": {"principal_balance": "500"}},
        {"target_schema": "brz_webtrustee", "target_table": "deal_parameter", "fields": {"parameter_code": "X"}},
    ]
    result = mapping_validator.validate_mapping(mapping, big_schema)

    accepted_tables = {a["table"] for a in result["accepted"]}
    assert {"note_distribution", "security_rating", "trade", "account_balance", "deal_parameter"} <= accepted_tables
    assert result["rejected"] == []


def test_unmapped_fields_are_collected():
    # The LLM can report values it could not place; these go to "unmapped".
    mapping = [
        {"unmapped_fields": {"mystery": "value"}, "reason": "no matching column"}
    ]
    result = mapping_validator.validate_mapping(mapping, SCHEMA)

    assert result["accepted"] == []
    assert result["unmapped"][0]["unmapped_fields"] == {"mystery": "value"}


def test_non_list_mapping_is_rejected():
    # If the LLM returns something that is not a list, nothing is inserted.
    result = mapping_validator.validate_mapping({"not": "a list"}, SCHEMA)
    assert result["accepted"] == []
    assert len(result["rejected"]) == 1


# ---- surrogate primary-key guard (deal_id auto-generated, Deal_ID -> source_deal_id) ----

# Schema as read_schema now returns it: the surrogate PK "deal_id" is NOT present
# (it is hidden), but the business id column "source_deal_id" is.
SCHEMA_WITH_SRC_ID = {
    "deal": {"deal_name": "text", "source_deal_id": "text", "currency": "text"},
    "tranche": {"tranche_name": "text", "deal_id": "bigint"},  # deal_id here is a FK, mappable
}


def test_surrogate_pk_value_is_redirected_to_source_id():
    # If the LLM maps the file's identifier into the surrogate PK deal_id, the
    # value is kept in source_deal_id (never inserted into deal_id) and it's a
    # clean accept, not a rejection.
    mapping = [{
        "target_schema": "brz_webtrustee", "target_table": "deal",
        "fields": {"deal_id": "935", "deal_name": "CIFC Funding 2015-IV"},
    }]
    result = mapping_validator.validate_mapping(mapping, SCHEMA_WITH_SRC_ID)

    fields = result["accepted"][0]["fields"]
    assert "deal_id" not in fields                    # never write the surrogate PK
    assert fields["source_deal_id"] == "935"          # kept as the business id
    assert fields["deal_name"] == "CIFC Funding 2015-IV"
    assert result["rejected"] == []                   # not an error


def test_surrogate_pk_integer_value_is_stringified_for_text_column():
    mapping = [{"target_schema": "brz_webtrustee", "target_table": "deal",
                "fields": {"deal_id": 935}}]
    result = mapping_validator.validate_mapping(mapping, SCHEMA_WITH_SRC_ID)
    assert result["accepted"][0]["fields"]["source_deal_id"] == "935"


def test_surrogate_pk_dropped_when_no_source_id_column():
    # A table without a source_<table>_id column: the PK value is dropped silently
    # (Postgres will auto-generate the key), and it is not a rejection.
    schema = {"deal": {"deal_name": "text"}}   # no source_deal_id
    mapping = [{"target_schema": "brz_webtrustee", "target_table": "deal",
                "fields": {"deal_id": "935", "deal_name": "X"}}]
    result = mapping_validator.validate_mapping(mapping, schema)

    assert result["accepted"][0]["fields"] == {"deal_name": "X"}
    assert result["rejected"] == []


def test_llm_provided_source_id_is_not_overwritten_by_pk_redirect():
    # If the LLM already mapped source_deal_id, a stray deal_id is just dropped and
    # the explicit source_deal_id value wins.
    mapping = [{"target_schema": "brz_webtrustee", "target_table": "deal",
                "fields": {"deal_id": "999", "source_deal_id": "935", "deal_name": "X"}}]
    result = mapping_validator.validate_mapping(mapping, SCHEMA_WITH_SRC_ID)

    fields = result["accepted"][0]["fields"]
    assert fields["source_deal_id"] == "935"          # LLM's value kept
    assert "deal_id" not in fields


def test_fk_style_id_on_other_table_is_still_mappable():
    # deal_id on the `tranche` table is a FK column, NOT tranche's surrogate PK,
    # so it must still be accepted (the guard is table-scoped to <table>_id).
    mapping = [{"target_schema": "brz_webtrustee", "target_table": "tranche",
                "fields": {"tranche_name": "A-1", "deal_id": "5"}}]
    result = mapping_validator.validate_mapping(mapping, SCHEMA_WITH_SRC_ID)

    fields = result["accepted"][0]["fields"]
    assert fields["deal_id"] == "5"
    assert fields["tranche_name"] == "A-1"
