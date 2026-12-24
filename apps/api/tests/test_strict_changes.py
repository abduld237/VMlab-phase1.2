"""KNOWLEDGE_STRICT_CHANGES: a change must end the problem it is written for (protocol, round
five). Built on the stand-in models of test_multimodal.
"""

from __future__ import annotations

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

from test_multimodal import PHOTO, ModelStub, finding, library, point, review, text_of  # noqa: E402

from vmlab.config import get_settings  # noqa: E402
from vmlab.graph.nodes.reasoning import _after_check  # noqa: E402
from vmlab.graph.schemas import Perspective, StrictCheckedPoint  # noqa: E402
from vmlab.models.openrouter import Completion  # noqa: E402


@pytest.fixture(autouse=True)
def switched_on(monkeypatch):
    monkeypatch.setattr(get_settings(), "knowledge_strict_changes", True)


class StrictStub(ModelStub):
    """Answers in the strict formats, and keeps the format each call asked for."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.formats: list[str] = []

    async def complete(self, *, model, messages, **kwargs):
        name = kwargs.get("schema_name")
        self.formats.append(name)
        text = text_of(messages)
        if name == "strictteamanswer" and "YOUR TASK: PLAN THE REVIEW" not in text:
            self.asked.append(("specialist", messages))
            answer = {"faults": [], "first_look": [], "checks": [], "strength": "", "issues": [], "items": [
                {"observation": f"observation {n}", "after": "It faces front", "recommendation": f"Turn box {n}",
                 "reason": "so it is seen", "confidence": 0.9, "severity": "medium",
                 "supporting_rule_ids": ["VM-001-04"]} for n in range(3)]}
            return Completion(text=json.dumps(answer), model="stub", provider="stub", prompt_tokens=10,
                              completion_tokens=5, cost_usd=0.001)
        plain = {"strictteamanswer": "teamanswer", "strictcheckedsynthesis": "checkedsynthesis"}.get(name, name)
        return await super().complete(model=model, messages=messages, **{**kwargs, "schema_name": plain})


def fix(number: int, change: str, solves: bool) -> StrictCheckedPoint:
    return StrictCheckedPoint(point=number, verdict="fix", why="no room", change=change, solves=solves)


async def test_the_specialists_picture_the_change_and_the_closing_check_says_if_it_works():
    client = StrictStub(checked=[{"point": 1, "verdict": "fix", "why": "no room", "change": "Push it back",
                                  "solves": False}])
    result, telemetry = await review(client, library())
    specialists = [text_of(m) for step, m in client.asked if step == "specialist"]
    closing = next(text_of(m) for step, m in client.asked if step == "closing")
    assert len(specialists) == 3 and all("- after: before you write the recommendation" in t for t in specialists)
    assert "In `solves`, say whether your" in closing
    # The planner and the specialists must share one format, or OpenAI stores nothing for them.
    assert client.formats.count("strictteamanswer") == 4 and "teamanswer" not in client.formats
    assert telemetry["corrections"][0]["solves"] is False
    items = [item for f in result.findings for item in f.items]
    assert len(items) == 8 and not any(item.recommendation == "Push it back" for item in items)
    assert items[0].supporting_rule_ids == ["VM-001-04"] and "after" not in result.model_dump_json()


def test_a_rewrite_that_leaves_the_problem_costs_the_finding_its_place():
    creative, commercial = _after_check(
        [finding(Perspective.CREATIVE_VM, 3), finding(Perspective.COMMERCIAL, 2)],
        [fix(1, "Push it back", False), fix(2, "Add a riser", True), fix(4, "Swap them", False)],
    )
    assert [(i.observation, i.recommendation) for i in creative.items] == [
        ("creative_vm 2", "Add a riser"), ("creative_vm 3", "Move it")]
    assert [i.recommendation for i in commercial.items] == ["Move it", "Move it"], "two stay, with the first advice"


def test_what_the_check_finds_wrong_goes_before_a_weak_rewrite():
    [creative] = _after_check([finding(Perspective.CREATIVE_VM, 3)], [fix(1, "Push it back", False), point(3, "wrong")])
    assert [i.observation for i in creative.items] == ["creative_vm 1", "creative_vm 2"]


async def test_switched_off_nothing_changes(monkeypatch):
    monkeypatch.setattr(get_settings(), "knowledge_strict_changes", False)
    client = StrictStub()
    result, _ = await review(client, library(), image_bytes=PHOTO)
    text = "\n".join(text_of(messages) for _, messages in client.asked)
    assert "- after:" not in text and "`solves`" not in text
    assert not any(name.startswith("strict") for name in client.formats if name) and len(result.findings) == 3
