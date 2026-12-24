"""The home layout: what a language model may answer, through the real extractor."""

from __future__ import annotations

import json
from typing import Any

import pytest
from pydantic import ValidationError
from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from sibyl_core.ai.home_layout import (
    HOME_LAYOUT_SYSTEM_PROMPT,
    HomeLayout,
    build_home_layout_prompt,
    home_layout_composer,
)

INBOX = {"part": "inbox", "title": "waiting on you", "width": "full", "why": "sent_to_them"}
TEAM = {"part": "team", "title": "who is around", "width": "half", "why": "team"}


def test_a_title_cannot_carry_a_number() -> None:
    with pytest.raises(ValidationError):
        HomeLayout.model_validate({"sections": [{**TEAM, "title": "3 people are around"}]})


def test_the_same_section_cannot_show_twice() -> None:
    with pytest.raises(ValidationError, match="same thing"):
        HomeLayout.model_validate({"sections": [INBOX, {**INBOX, "title": "your inbox"}]})


def test_content_has_nowhere_to_go() -> None:
    with pytest.raises(ValidationError):
        HomeLayout.model_validate({"sections": [{**INBOX, "text": "Grace needs you"}]})


async def test_the_composer_returns_the_layout_the_model_chose() -> None:
    asked: list[str] = []

    async def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        asked.append(str(messages))
        answer: dict[str, Any] = {"sections": [INBOX, TEAM]}
        return ModelResponse(
            parts=[ToolCallPart(tool_name=info.output_tools[0].name, args=json.dumps(answer))]
        )

    agent = Agent(
        FunctionModel(respond), output_type=HomeLayout, system_prompt=HOME_LAYOUT_SYSTEM_PROMPT
    )
    layout = await home_layout_composer(agent=agent).extract(
        build_home_layout_prompt("sent to them:\n- Grace: can it wait?")
    )

    assert [section.part for section in layout.sections] == ["inbox", "team"]
    assert "can it wait?" in asked[0]
