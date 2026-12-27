import pytest

from sibyl_core.audit import (
    audit_event_action,
    audit_event_details,
    audit_event_matches_resource,
    audit_event_resource,
)
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.services.memory_identity import reflection_entity_id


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
            "source_ids": ["2f1c0a52-8a51-4a4e-9d3e-0f6f5f0f7a11"],
            "details": {"task_id": "task_0123456789ab"},
        },
    }

    assert audit_event_matches_resource(row, "task_0123456789ab") is True
    assert audit_event_matches_resource(row, "missing") is False


def test_the_words_of_a_corrector_can_neither_be_read_nor_searched() -> None:
    row = {
        "action": "memory.correction.redact",
        "details": {
            "policy_allowed": True,
            "policy_reason": "Names the salary",
            "source_ids": ["raw_memory:2f1c0a52-8a51-4a4e-9d3e-0f6f5f0f7a11"],
        },
    }

    assert audit_event_details(row) == {
        "policy_allowed": True,
        "source_ids": ["raw_memory:2f1c0a52-8a51-4a4e-9d3e-0f6f5f0f7a11"],
    }
    assert audit_event_matches_resource(row, "salary") is False
    assert audit_event_matches_resource(row, "2f1c0a52") is True


def test_a_refused_correction_still_says_which_rule_refused_it() -> None:
    details = {"policy_allowed": False, "policy_reason": "project_maintainer_required"}
    row = {"action": "memory.correction.redact", "details": details}

    assert audit_event_details(row) == details


@pytest.mark.parametrize(
    "words",
    [
        "reflection:Salary talks",
        "cli:manual",
        "salary",
        # A phone number is made of hex digits too.
        "491701234567",
        "person:491701234567",
        "salary_0123456789ab",
        "person_4917012345",
        "2f1c0a52-8a51-4a4e-9d3e-0f6f5f0f7a11 salary",
    ],
)
def test_an_event_shows_nothing_in_place_of_an_id(words: str) -> None:
    details = {
        "source_ids": [words],
        "derived_ids": [words],
        "scope_key": words,
        "project_id": words,
        "memory_scope": words,
        "details": {"task_id": words, "count": 1},
    }
    row = {"action": "memory.promote", "details": details}

    assert audit_event_details(row) == {"details": {"count": 1}}
    assert audit_event_matches_resource(row, words) is False


@pytest.mark.parametrize(
    ("name", "shown"),
    [
        ("agent:codex", True),
        ("Night-Shift_2", True),
        ("a" * 100, True),
        ("a" * 101, False),
        ("the helper of Ada", False),
        ("line\nbreak", False),
        ("", False),
    ],
)
@pytest.mark.parametrize("who", ["agent_id", "target_principal_id"])
def test_who_asked_goes_by_one_word(who: str, name: str, shown: bool) -> None:
    row = {"action": "memory.access.preview", "details": {"details": {who: name, "limit": 5}}}

    details = {who: name, "limit": 5} if shown else {"limit": 5}
    assert audit_event_details(row) == {"details": details}
    assert audit_event_matches_resource(row, name or who) is shown


@pytest.mark.parametrize("action", ["blame", "context_pack", "inspect", "recall", "remember"])
def test_the_name_of_a_source_is_no_id(action: str) -> None:
    session = Entity(id="", entity_type=EntityType.SESSION, name="Queue", content="One worker.")
    made = ["2f1c0a52-8a51-4a4e-9d3e-0f6f5f0f7a11", reflection_entity_id(session)]
    row = {"action": f"memory.{action}", "details": {"source_ids": ["person_491701234567", *made]}}

    assert audit_event_details(row) == {"source_ids": made}


def test_a_correction_without_a_known_name_is_unknown() -> None:
    assert audit_event_action({"action": "memory.correction.hide.preview"}) == (
        "memory.correction.hide.preview"
    )
    assert audit_event_action({"action": "memory.correction.salary"}) == "memory.correction.unknown"
    assert audit_event_action({"action": "auth.login"}) == "auth.login"
