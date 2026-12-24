from sibyl_core.audit import (
    audit_event_details,
    audit_event_matches_resource,
    audit_event_resource,
)


def test_audit_event_resource_prefers_explicit_resource() -> None:
    row = {
        "action": "api_key.create",
        "details": {
            "resource": "api_key:abc",
            "project_id": "project-1",
        },
    }

    assert audit_event_resource(row) == "api_key:abc"


def test_audit_event_matches_nested_resource_details() -> None:
    row = {
        "uuid": "audit-1",
        "action": "memory.remember",
        "details": {
            "source_ids": ["memory-source-1"],
            "details": {"task_id": "task-123"},
        },
    }

    assert audit_event_matches_resource(row, "task-123") is True
    assert audit_event_matches_resource(row, "missing") is False


def test_the_words_of_a_corrector_can_neither_be_read_nor_searched() -> None:
    row = {
        "action": "memory.correction.redact",
        "details": {
            "policy_allowed": True,
            "policy_reason": "Names the salary",
            "source_ids": ["raw-1"],
        },
    }

    assert audit_event_details(row) == {
        "policy_allowed": True,
        "policy_reason": None,
        "source_ids": ["raw-1"],
    }
    assert audit_event_matches_resource(row, "salary") is False
    assert audit_event_matches_resource(row, "raw-1") is True


def test_a_refused_correction_still_says_which_rule_refused_it() -> None:
    details = {"policy_allowed": False, "policy_reason": "project_maintainer_required"}
    row = {"action": "memory.correction.redact", "details": details}

    assert audit_event_details(row) == details
