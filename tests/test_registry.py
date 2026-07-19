import pytest
from jsonschema import ValidationError

from wbz.registry import built_in_spec, validate_agent_spec, validate_review


def test_built_in_agent_spec_is_valid() -> None:
    spec = built_in_spec("builder", [])
    validate_agent_spec(spec.to_dict())


def test_unknown_review_field_is_rejected() -> None:
    with pytest.raises(ValidationError):
        validate_review(
            {
                "decision": "pass",
                "critical_issues": [],
                "evidence": [],
                "required_actions": [],
                "residual_risks": [],
                "self_approved": True,
            }
        )
