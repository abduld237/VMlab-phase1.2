"""KNOWLEDGE_STRICT_PLAN: the votes on what is a mistake, no confirmed mistake lost, and
changes that must end their problem. Built on the stand-in models of test_multimodal.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

from test_multimodal import PHOTO, ModelStub, finding, jpeg, library, pictures_in, point, review, text_of  # noqa: E402

from vmlab.config import get_settings  # noqa: E402
from vmlab.graph.nodes import votes  # noqa: E402
from vmlab.graph.nodes.reasoning import _after_check, missing_mistakes  # noqa: E402
from vmlab.graph.nodes.reconcile import reconcile_findings  # noqa: E402
from vmlab.graph.schemas import Perspective, StrictCheckedPoint  # noqa: E402
from vmlab.models.openrouter import Completion, OpenRouterError  # noqa: E402

# The stand-in's quick look notices, in this order: 1. "One box on the second shelf is
# turned side-on."  2. "A gap in the top row."
BRIEFS = {
    "creative_vm": "You are the Visual Merchandising", "retail_psychology": "You are the Retail Psychology",
    "commercial": "You are the Commercial",
}


@pytest.fixture(autouse=True)
def switched_on(monkeypatch):
    monkeypatch.setattr(get_settings(), "knowledge_strict_plan", True)


class StrictStub(ModelStub):
    """`ballots`: the lines each voter calls a mistake, None for a voter that fails. `covers`: the
    issue numbers each specialist writes up; by default all of its issues."""

    def __init__(self, *, ballots=([1], [1], [1]), covers=None, slow_votes=0.0, **kwargs):
        super().__init__(**kwargs)
        self.ballots, self.covers, self.slow_votes = list(ballots), covers or {}, slow_votes
        self.voted = 0

    async def complete(self, *, model, messages, **kwargs):
        name = kwargs.get("schema_name")
        text = text_of(messages)
        if name == "ballot":
            self.asked.append(("vote", messages))
            chosen = self.ballots[self.voted]
            self.voted += 1
            await asyncio.sleep(self.slow_votes)
            if chosen is None:
                raise OpenRouterError("stubbed: no vote")
            answer = {"lines": [
                {"line": n, "sure": 3 if n in chosen else 1, "seen": "as noted"} for n in (1, 2, 99)]}
        elif name == "strictteamanswer" and "YOUR TASK: PLAN THE REVIEW" in text:
            self.asked.append(("planner", messages))
            # It gives the second line to retail_psychology, as its third issue.
            answer = {"faults": self.faults, "first_look": [], "checks": [], "strength": "", "items": [],
                      "issues": [{"issue": f"{p.value} issue {n}", "owner": p.value, "objects": [], "pages": [],
                                  "lines": [2] if p is Perspective.RETAIL_PSYCHOLOGY and n == 3 else []}
                                 for p in Perspective for n in range(1, 5)]}
        elif name == "strictteamanswer":
            one = "Write exactly 1 item, for the one issue below." in text
            self.asked.append(("late" if one else "specialist", messages))
            if one and "late" in self.broken:
                raise OpenRouterError("stubbed failure: late")
            owner = next(p for p, brief in BRIEFS.items() if brief in text)
            numbers = [1] if one else self.covers.get(owner, [1, 2, 3])
            answer = {"faults": [], "first_look": [], "checks": [], "strength": "", "issues": [], "items": [
                {"issue": n, "observation": f"{'late ' if one else ''}{owner} finding {n}", "after": "It faces front",
                 "recommendation": f"Turn box {n}", "reason": "so it is seen", "confidence": 0.9,
                 "severity": "medium", "supporting_rule_ids": []} for n in numbers]}
        elif name == "strictcheckedsynthesis":
            return await super().complete(model=model, messages=messages, **{**kwargs, "schema_name": "checkedsynthesis"})
        else:
            return await super().complete(model=model, messages=messages, **kwargs)
        return Completion(text=json.dumps(answer), model="stub", provider="stub", prompt_tokens=10,
                          completion_tokens=5, cost_usd=0.001)

    def steps(self, step: str) -> list[list[dict]]:
        return [messages for name, messages in self.asked if name == step]


def sections(result) -> dict[str, list[str]]:
    return {f.perspective.value: [item.observation for item in f.items] for f in result.findings}


# ---------------------------------------------------------------- votes ----


def test_two_of_three_confirm_a_line():
    lines, grades = votes.confirmed([{1: 3, 2: 2, 3: 1}, {1: 1, 2: 2, 3: 1}, {1: 0, 2: 0, 3: 0, 4: 0}])
    assert lines == [2], "a 3 from one voter alone is not enough"
    assert grades == {1: [3, 1, 0], 2: [2, 2, 0], 3: [1, 1, 0]}
    assert votes.confirmed([{4: 2}, {4: 3}]) == ([4], {4: [2, 3]}), "two voters are enough"
    assert votes.confirmed([{1: 3}]) == (None, {}), "one voter is no vote"
    assert votes.confirmed([{}, {}]) == ([], {})
    ballots = [{1: 2, 2: 2, 3: 3, 4: 3, 5: 3}, {1: 2, 2: 2, 3: 2, 4: 3, 5: 3}, {1: 3, 2: 2, 3: 0, 4: 3, 5: 2}]
    assert votes.confirmed(ballots)[0] == [1, 4, 5], "three at most, those with the highest grades"


async def test_the_third_voter_is_asked_only_when_two_disagree():
    agreed = StrictStub(ballots=([1], [1]))
    _, telemetry = await review(agreed, library())
    assert agreed.voted == 2 and telemetry["votes"] == {1: [3, 3], 2: [1, 1]}
    assert telemetry["faults"] == ["One box on the second shelf is turned side-on."]
    split = StrictStub(ballots=([1], [1, 2], [2]))
    _, telemetry = await review(split, library())
    assert split.voted == 3 and telemetry["faults"] == [
        "One box on the second shelf is turned side-on.", "A gap in the top row."]
    lone = StrictStub(ballots=([1], None, [1]))
    _, telemetry = await review(lone, library())
    assert lone.voted == 3 and telemetry["votes"] == {1: [3, 3], 2: [1, 1]}, "or when one fails"


async def test_the_voters_see_the_halves_and_each_another_order():
    client = StrictStub(ballots=([1], [2], [1]))
    await review(client, library(), image_bytes=jpeg("white", (1600, 1200)))
    ballots = client.steps("vote")
    assert [pictures_in(messages) for messages in ballots] == [3, 3, 3], "the whole photo, small, and both halves"
    orders = [text_of(m).split("WHAT STANDS OUT\n")[1].splitlines() for m in ballots]
    assert len(set(map(tuple, orders))) == 2 and all(len(o) == 2 for o in orders)


async def test_the_votes_decide_what_is_a_mistake_and_the_planner_does_not():
    client = StrictStub(ballots=([1], [1, 2], [1]), faults=[2])
    _, telemetry = await review(client, library())
    assert telemetry["faults"] == ["One box on the second shelf is turned side-on."]
    assert telemetry["votes"] == {1: [3, 3, 3], 2: [1, 3, 1]}, "and an invented line is ignored"
    planner = text_of(client.steps("planner")[0])
    assert "are mistakes: 1. Give exactly these numbers." in planner
    assert "is anything here plainly wrong" not in planner
    plan = [issue for own in telemetry["assignments"].values() for issue in own]
    assert len(plan) == 12 and "One box on the second shelf is turned side-on." in plan
    assert not any("CONFIRMED" in issue for issue in plan), "the mark is for the prompt, not for the record"


async def test_nothing_voted_in_means_no_mistakes():
    client = StrictStub(ballots=([], [2], []), faults=[2])  # the third voter settles it
    _, telemetry = await review(client, library())
    assert telemetry["faults"] == [] and telemetry["written_mistakes"] == []
    assert "found no\nmistake in it. Leave faults empty." in text_of(client.steps("planner")[0])


@pytest.mark.parametrize("trouble", [dict(ballots=([1], None, None)), dict(slow_votes=0.3)])
async def test_without_enough_votes_the_planner_decides_as_before(trouble, monkeypatch):
    monkeypatch.setattr(get_settings(), "knowledge_vote_timeout_seconds", 0.05)
    client = StrictStub(faults=[2], **trouble)
    result, telemetry = await review(client, library())
    assert "faults: is anything here plainly wrong" in text_of(client.steps("planner")[0])
    assert telemetry["faults"] == ["A gap in the top row."]
    assert "the votes on mistakes were unavailable; the planner decided" in telemetry["errors"]
    assert telemetry["pages"] and len(result.findings) == 3, "the search is not affected"


async def test_a_failed_search_still_falls_back_to_the_old_one():
    client = StrictStub(broken=("questions", "sweep"))
    _, telemetry = await review(client, library())
    assert not telemetry["multimodal"] and not client.steps("vote")
    assert "multimodal search failed; the earlier search was used" in telemetry["errors"]


async def test_a_quick_look_made_earlier_is_not_made_again():
    from vmlab.graph.schemas import VisualEvidence

    from test_pipeline import EVIDENCE

    client = StrictStub()
    await review(client, library(), prepared={
        "evidence": VisualEvidence.model_validate(EVIDENCE), "objects": [],
        "lookup": {"display": "", "stands_out": ["A cone lies on its side."], "questions": ["one item lying down"]},
    })
    assert not client.steps("sweep") and "1. A cone lies on its side." in text_of(client.steps("vote")[0])


# ------------------------------------------------------ nothing is lost ----


async def test_a_mistake_nobody_wrote_up_is_written_and_comes_first():
    # Line 2 is retail_psychology's third issue; it writes only its first two.
    client = StrictStub(ballots=([2], [2], [2]), covers={"retail_psychology": [1, 2]},
                        checked=[{"point": n, "verdict": "trivial", "why": "small", "change": "", "solves": True}
                                 for n in range(1, 10)])
    result, telemetry = await review(client, library())
    assert telemetry["written_mistakes"] == [("retail_psychology", 3)]
    late = client.steps("late")
    assert len(late) == 1
    assert "retail_psychology issue 3 (CONFIRMED MISTAKE: always write this one)" in text_of(late[0])
    assert "retail_psychology issue 1" in text_of(late[0]).split("COVERED BY THE OTHER REVIEWERS")[1]
    psychology = sections(result)["retail_psychology"]
    assert psychology[0] == "late retail_psychology finding 1", "and 'trivial' cannot take it out"
    assert len(psychology) == 2
    closing = text_of(client.steps("closing")[0])
    assert "(CONFIRMED MISTAKE) late retail_psychology finding 1" in closing


async def test_a_mistake_that_was_written_up_is_not_written_again():
    client = StrictStub(ballots=([2], [2], [2]))
    result, telemetry = await review(client, library())
    assert telemetry["written_mistakes"] == [] and not client.steps("late")
    specialists = [text_of(m) for m in client.steps("specialist")]
    assert sum("CONFIRMED MISTAKE: always write this one" in text for text in specialists) == 1
    assert all("- after: before you write the recommendation" in text for text in specialists)
    assert "retail_psychology finding 3" in sections(result)["retail_psychology"]


async def test_a_mistake_that_cannot_be_written_leaves_a_note():
    client = StrictStub(ballots=([2], [2], [2]), covers={"retail_psychology": [1, 2]}, broken=("late",))
    result, telemetry = await review(client, library())
    assert "a confirmed mistake was left out of retail_psychology" in telemetry["errors"]
    assert len(result.findings) == 3


def test_what_is_missing_is_counted_per_issue():
    items = finding(Perspective.COMMERCIAL, 2)
    items.items[0].mistake = 4
    state = {"mistakes": {"commercial": [1, 4], "creative_vm": []}, "findings": [items]}
    assert missing_mistakes(state) == [("commercial", 1)]


async def test_a_repeated_mistake_keeps_its_mark():
    class Repeats:
        async def complete(self, **kwargs):
            return Completion(text=json.dumps({"groups": [{"items": ["CVM-1", "COM-1"], "reason": "same"}]}),
                              model="judge")

        async def embed(self, texts, **kwargs):
            return [[1.0, 0.0] for _ in texts]

    creative, commercial = finding(Perspective.CREATIVE_VM, 3), finding(Perspective.COMMERCIAL, 3)
    for f in (creative, commercial):
        f.items[0].observation, f.items[0].recommendation = "A can lies on its side.", "Stand the can upright."
    commercial.items[0].mistake = 1
    out = await reconcile_findings({"findings": [creative, commercial]}, Repeats())
    items = [(f.perspective, i.observation, i.mistake) for f in out["reconciled"] for i in f.items]
    copies = [(owner, mark) for owner, observation, mark in items if observation == "A can lies on its side."]
    # The copy without the mark is the one that stays (equal sections: the first).
    assert len(items) == 5 and copies == [(Perspective.CREATIVE_VM, 1)]


# -------------------------------------------- a change ends the problem ----


def fix(number: int, change: str, solves: bool) -> StrictCheckedPoint:
    return StrictCheckedPoint(point=number, verdict="fix", why="no room", change=change, solves=solves)


def test_a_rewrite_that_leaves_the_problem_costs_the_finding_its_place():
    out = _after_check([finding(Perspective.CREATIVE_VM, 3), finding(Perspective.COMMERCIAL, 2)], [
        fix(1, "Push it back", solves=False), fix(2, "Add a riser", solves=True), fix(4, "Swap them", solves=False),
    ])
    creative, commercial = out
    assert [(i.observation, i.recommendation) for i in creative.items] == [
        ("creative_vm 2", "Add a riser"), ("creative_vm 3", "Move it")]
    assert [i.recommendation for i in commercial.items] == ["Move it", "Move it"], "two stay, with the first advice"


def test_what_the_check_finds_wrong_goes_before_a_weak_rewrite():
    [creative] = _after_check([finding(Perspective.CREATIVE_VM, 3)], [fix(1, "Push it back", False), point(3, "wrong")])
    assert [i.observation for i in creative.items] == ["creative_vm 1", "creative_vm 2"]


def test_a_confirmed_mistake_only_goes_as_wrong():
    f = finding(Perspective.CREATIVE_VM, 4)
    f.items[0].mistake = f.items[1].mistake = 1
    [kept] = _after_check([f], [point(1, "trivial"), point(2, "wrong"), fix(3, "Push it back", False)])
    assert [i.observation for i in kept.items] == ["creative_vm 1", "creative_vm 4"]


async def test_switched_off_there_are_no_votes_and_no_new_fields(monkeypatch):
    monkeypatch.setattr(get_settings(), "knowledge_strict_plan", False)
    client = StrictStub()
    result, telemetry = await review(client, library(), image_bytes=PHOTO)
    assert not client.steps("vote") and telemetry["votes"] == {} and telemetry["written_mistakes"] == []
    text = "\n".join(text_of(messages) for _, messages in client.asked)
    assert "CONFIRMED MISTAKE" not in text and "- after:" not in text and "`solves`" not in text
    assert "faults: is anything here plainly wrong" in text
    assert len(result.findings) == 3


async def test_the_mark_is_not_part_of_the_result():
    client = StrictStub(ballots=([2], [2], [2]))
    result, _ = await review(client, library())
    assert any(item.mistake for f in result.findings for item in f.items)
    assert "mistake" not in result.model_dump_json()
