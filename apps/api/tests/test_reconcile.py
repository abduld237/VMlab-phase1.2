"""The cross-perspective duplicate guard.

The client's report was that the three sections say the same thing. They did,
and for a structural reason: all three specialists reason over one shared
`VisualEvidence`, and the domains genuinely overlap on the same physical facts.
`prompts.SPECIALIST_BRIEFS` asks each of them to stay off the others' ground;
this stage is what makes that true, because three specialists running in
parallel cannot see what they are about to duplicate.

The vectors below are built rather than hand-written. The rule compares each
pair against the spread of that analysis's *own* pairs, on mean-centred
embeddings, so a few tidy axis-aligned vectors produce a degenerate distribution
that tests nothing. Seeded gaussians reproduce the shape of real embeddings and
stay deterministic.

Most tests here drive the **embedding fallback**: `VectorStub` has no judge, so
the judge call fails and the stage falls back, exactly as it does in production
when the judge times out. The judge itself, backfill and the no-repetition
guarantee are tested further down with `JudgeStub`.
"""

import asyncio
import math
import random
from unittest.mock import patch

import pytest

from vmlab.config import get_settings

from vmlab.graph.nodes.reconcile import reconcile_findings
from vmlab.graph.schemas import Perspective, SpecialistFinding, SpecialistItem

DIM = 32


def unit(seed: int) -> list[float]:
    """A deterministic direction, far from every other seed's."""
    rng = random.Random(seed)
    values = [rng.gauss(0, 1) for _ in range(DIM)]
    length = math.sqrt(sum(value * value for value in values))
    return [value / length for value in values]


def near(vector: list[float], seed: int) -> list[float]:
    """Almost the same direction: two ways of saying one finding."""
    rng = random.Random(seed)
    values = [value + rng.gauss(0, 0.06) for value in vector]
    length = math.sqrt(sum(value * value for value in values))
    return [value / length for value in values]


class VectorStub:
    """Returns a pre-set vector per text, so similarity is decided by the test."""

    def __init__(self, vectors: dict[str, list[float]], fail: bool = False):
        self.vectors = vectors
        self.fail = fail
        self.embed_calls = 0

    async def embed(self, texts, **kwargs):
        self.embed_calls += 1
        if self.fail:
            raise RuntimeError("embeddings endpoint is down")
        return [self.vectors[text] for text in texts]


def item(observation: str) -> SpecialistItem:
    return SpecialistItem(
        observation=observation,
        recommendation="do the thing",
        reason="because the evidence supports it",
        confidence=0.7,
    )


def finding(perspective: Perspective, *observations: str) -> SpecialistFinding:
    return SpecialistFinding(
        perspective=perspective, items=[item(text) for text in observations]
    )


def key(observation: str) -> str:
    """The text reconcile embeds, so a stub can be keyed by it."""
    return f"{observation} do the thing"


def observations(findings, perspective) -> list[str]:
    section = next(f for f in findings if f.perspective is perspective)
    return [entry.observation for entry in section.items]


HEAVY_ON_CREATIVE = {"creative_vm": 60, "retail_psychology": 10, "commercial": 30}


def two_sections(duplicates: int = 1, size: int = 4):
    """Creative and commercial sections whose first `duplicates` items pair up."""
    creative = [f"cvm {n}" for n in range(size)]
    commercial = [f"com {n}" for n in range(size)]
    vectors = {key(text): unit(index) for index, text in enumerate(creative)}
    for index, text in enumerate(commercial):
        vectors[key(text)] = (
            near(vectors[key(creative[index])], 900 + index)
            if index < duplicates
            else unit(100 + index)
        )
    findings = [
        finding(Perspective.CREATIVE_VM, *creative),
        finding(Perspective.COMMERCIAL, *commercial),
    ]
    return findings, VectorStub(vectors)


async def test_a_duplicate_is_dropped_from_the_lower_weighted_perspective():
    findings, client = two_sections()

    result = await reconcile_findings(
        {"findings": findings, "priorities": HEAVY_ON_CREATIVE}, client
    )

    # The heavier slider keeps the contested point; that is what makes the
    # sliders decide ownership rather than only length.
    assert "cvm 0" in observations(result["reconciled"], Perspective.CREATIVE_VM)
    assert "com 0" not in observations(result["reconciled"], Perspective.COMMERCIAL)


async def test_the_lighter_slider_loses_the_point_whichever_way_round_it_is():
    findings, client = two_sections()

    result = await reconcile_findings(
        {
            "findings": findings,
            "priorities": {"creative_vm": 20, "retail_psychology": 10, "commercial": 70},
        },
        client,
    )

    assert "com 0" in observations(result["reconciled"], Perspective.COMMERCIAL)
    assert "cvm 0" not in observations(result["reconciled"], Perspective.CREATIVE_VM)


async def test_the_survivor_credits_the_perspective_that_lost_the_point():
    """The repetition goes, the corroboration signal stays.

    Three specialists independently reaching one finding is a severity signal.
    Deleting the duplicate without recording it would throw that away with the
    noise, and the reader would never know two perspectives had agreed.
    """
    findings, client = two_sections()

    result = await reconcile_findings(
        {"findings": findings, "priorities": HEAVY_ON_CREATIVE}, client
    )

    survivor = next(
        entry
        for entry in next(
            f for f in result["reconciled"] if f.perspective is Perspective.CREATIVE_VM
        ).items
        if entry.observation == "cvm 0"
    )
    assert survivor.also_raised_by == [Perspective.COMMERCIAL]


async def test_distinct_findings_are_left_alone():
    """The rule is relative, so it must not manufacture a duplicate.

    Two standard deviations above the mean always exists. Without the absolute
    floor this analysis -- where no two findings resemble each other -- would
    still have its most similar pair struck out.
    """
    findings, client = two_sections(duplicates=0)

    result = await reconcile_findings(
        {"findings": findings, "priorities": HEAVY_ON_CREATIVE}, client
    )

    assert [len(f.items) for f in result["reconciled"]] == [4, 4]
    assert not any(
        entry.also_raised_by for f in result["reconciled"] for entry in f.items
    )


async def test_a_specialist_repeating_itself_is_left_alone():
    """That is a different fault, and not this stage's to fix.

    Removing it would silently shorten a section the user asked to be long.
    """
    creative = ["cvm 0", "cvm 1", "cvm 2", "cvm 3"]
    commercial = ["com 0", "com 1", "com 2", "com 3"]
    vectors = {key(text): unit(index) for index, text in enumerate(creative)}
    # cvm 1 restates cvm 0 -- inside one perspective.
    vectors[key("cvm 1")] = near(vectors[key("cvm 0")], 901)
    vectors.update({key(text): unit(100 + index) for index, text in enumerate(commercial)})

    result = await reconcile_findings(
        {
            "findings": [
                finding(Perspective.CREATIVE_VM, *creative),
                finding(Perspective.COMMERCIAL, *commercial),
            ],
            "priorities": HEAVY_ON_CREATIVE,
        },
        VectorStub(vectors),
    )

    assert len(observations(result["reconciled"], Perspective.CREATIVE_VM)) == 4


async def test_a_duplicate_is_removed_even_when_it_leaves_a_section_short():
    """No more keeping a duplicate to protect a section's length.

    The client's rule is absolute: one agent may never repeat another. The old
    floor kept a repeated point whenever dropping it left fewer than two items;
    now it is always dropped, and the shortfall is recorded honestly.
    """
    findings, client = two_sections(duplicates=4, size=4)

    result = await reconcile_findings(
        {"findings": findings, "priorities": HEAVY_ON_CREATIVE}, client
    )

    perspectives = {f.perspective for f in result["reconciled"]}
    assert Perspective.COMMERCIAL not in perspectives, "every repeated point was removed"
    creative = next(f for f in result["reconciled"] if f.perspective is Perspective.CREATIVE_VM)
    assert sum(1 for entry in creative.items if entry.also_raised_by) == 4


async def test_a_slow_embedding_call_is_abandoned_rather_than_waited_out():
    """A rate-limited endpoint once backed off for 21s: a third of the budget.

    Here the judge is absent too, so this is the last line of defence: with
    neither, the findings pass through untouched and the failure is recorded.
    """

    class Slow:
        async def embed(self, texts, **kwargs):
            await asyncio.sleep(5)
            raise AssertionError("should have been abandoned before this")

    findings, _ = two_sections()
    with patch.object(get_settings(), "reconcile_embed_timeout_seconds", 0.01):
        result = await reconcile_findings({"findings": findings}, Slow())

    assert [len(f.items) for f in result["reconciled"]] == [4, 4]
    assert any("no judge and no embeddings" in e for e in result["errors"])


async def test_a_failed_embedding_call_costs_the_dedup_and_nothing_else():
    findings, _ = two_sections()
    client = VectorStub({}, fail=True)

    result = await reconcile_findings({"findings": findings}, client)

    assert [len(f.items) for f in result["reconciled"]] == [4, 4]
    assert any("not reconciled" in e for e in result["errors"])


async def test_zero_vectors_are_similar_to_nothing():
    """A degraded embedding endpoint must not collapse the whole report.

    Zero-norm vectors are what a stub and a broken endpoint both return, and the
    naive cosine divides by zero on them. Answering "not similar" means a bad
    embedding costs the deduplication and leaves the findings intact.
    """
    findings, client = two_sections()
    client.vectors = {text: [0.0] * DIM for text in client.vectors}

    result = await reconcile_findings({"findings": findings}, client)

    assert [len(f.items) for f in result["reconciled"]] == [4, 4]


async def test_too_few_findings_to_compare_are_passed_through():
    """Mean-centring needs enough vectors for the mean to describe anything."""
    findings, client = two_sections(size=2)

    result = await reconcile_findings(
        {"findings": findings, "priorities": HEAVY_ON_CREATIVE}, client
    )

    assert [len(f.items) for f in result["reconciled"]] == [2, 2]


async def test_a_single_perspective_needs_no_embedding_call():
    findings = [finding(Perspective.CREATIVE_VM, "cvm 0", "cvm 1", "cvm 2")]
    client = VectorStub({})

    result = await reconcile_findings({"findings": findings}, client)

    assert result["reconciled"] == findings
    assert client.embed_calls == 0


async def test_the_original_findings_are_not_mutated():
    """State written by another node must survive a replay unedited."""
    findings, client = two_sections()

    await reconcile_findings(
        {"findings": findings, "priorities": HEAVY_ON_CREATIVE}, client
    )

    assert [len(f.items) for f in findings] == [4, 4]
    assert all(not entry.also_raised_by for f in findings for entry in f.items)


@pytest.mark.parametrize("state", [{}, {"findings": []}])
async def test_no_findings_is_not_an_error(state):
    result = await reconcile_findings(state, VectorStub({}))
    assert result["reconciled"] == []


# -- the judge, backfill and the guarantee ----------------------------------

import json  # noqa: E402
import re  # noqa: E402

from vmlab.graph.nodes import reconcile as reconcile_module  # noqa: E402
from vmlab.models.openrouter import Completion  # noqa: E402

BALANCED = {"creative_vm": 34, "retail_psychology": 33, "commercial": 33}
HEAVY_ON_COMMERCIAL = {"creative_vm": 20, "retail_psychology": 20, "commercial": 60}


class JudgeStub:
    """The duplicate judge, answering each call from a scripted list of groups.

    Embeddings are deliberately unavailable: when the judge answers, the
    fallback must not be touched.
    """

    def __init__(self, *rounds):
        self.rounds = list(rounds)
        self.calls = 0

    async def complete(self, **kwargs):
        self.calls += 1
        groups = self.rounds.pop(0) if self.rounds else []
        payload = {"groups": [{"items": g, "reason": "same point"} for g in groups]}
        return Completion(text=json.dumps(payload), model="judge-stub", cost_usd=0.001)

    async def embed(self, texts, **kwargs):
        raise AssertionError("the judge answered; the embedding fallback must not run")


class TopicJudge:
    """A judge that groups items by a topic tag hidden in their observation.

    Stands in for a model that recognises the same point in different words:
    "topic:lighting the spots are harsh" and "topic:lighting shoppers squint"
    are one point, whoever made them.
    """

    calls = 0

    async def complete(self, *, messages, **kwargs):
        TopicJudge.calls += 1
        by_topic: dict[str, list[tuple[str, str]]] = {}
        for line in messages[-1]["content"].splitlines():
            match = re.match(r"\[(\S+)\] \(([^)]+)\) topic:(\w+)", line)
            if match:
                label, owner, topic = match.groups()
                by_topic.setdefault(topic, []).append((label, owner))
        groups = [
            [label for label, _ in members]
            for members in by_topic.values()
            if len({owner for _, owner in members}) >= 2
        ]
        payload = {"groups": [{"items": g, "reason": "same topic"} for g in groups]}
        return Completion(text=json.dumps(payload), model="topic-judge")

    async def embed(self, texts, **kwargs):
        raise AssertionError("not needed")


def topical(perspective, *topics):
    return SpecialistFinding(
        perspective=perspective,
        items=[item(f"topic:{t} point {n}") for n, t in enumerate(topics)],
    )


def topics_by_perspective(findings):
    return {
        f.perspective: {entry.observation.split()[0] for entry in f.items} for f in findings
    }


async def test_the_judge_catches_a_paraphrase_the_embeddings_would_miss():
    """Embeddings see wording; the judge sees the point.

    These two items are far apart as vectors -- they would sail through the old
    rule -- but say the same thing, and the judge groups them.
    """
    findings = [
        finding(Perspective.CREATIVE_VM, "cvm 0", "cvm 1", "cvm 2", "cvm 3"),
        finding(Perspective.COMMERCIAL, "com 0", "com 1", "com 2"),
    ]
    client = JudgeStub([["CVM-1", "COM-1"]])

    result = await reconcile_findings(
        {"findings": findings, "priorities": HEAVY_ON_CREATIVE}, client
    )

    assert "com 0" not in observations(result["reconciled"], Perspective.COMMERCIAL)
    survivor = result["reconciled"][0].items[0]
    assert survivor.observation == "cvm 0"
    assert survivor.also_raised_by == [Perspective.COMMERCIAL]


async def test_when_the_judge_finds_nothing_nothing_is_dropped():
    findings = [
        finding(Perspective.CREATIVE_VM, "a", "b", "c"),
        finding(Perspective.COMMERCIAL, "d", "e", "f"),
    ]
    result = await reconcile_findings({"findings": findings, "priorities": BALANCED}, JudgeStub([]))
    assert [len(f.items) for f in result["reconciled"]] == [3, 3]


async def test_a_judged_group_within_one_perspective_is_ignored():
    """A specialist repeating itself is a different fault, not this stage's."""
    findings = [
        finding(Perspective.CREATIVE_VM, "a", "b", "c"),
        finding(Perspective.COMMERCIAL, "d", "e", "f"),
    ]
    client = JudgeStub([["CVM-1", "CVM-2"]])
    result = await reconcile_findings({"findings": findings, "priorities": BALANCED}, client)
    assert [len(f.items) for f in result["reconciled"]] == [3, 3]


async def test_labels_the_judge_invented_are_ignored():
    findings = [
        finding(Perspective.CREATIVE_VM, "a", "b", "c"),
        finding(Perspective.COMMERCIAL, "d", "e", "f"),
    ]
    client = JudgeStub([["CVM-1", "XYZ-9"]])
    result = await reconcile_findings({"findings": findings, "priorities": BALANCED}, client)
    assert [len(f.items) for f in result["reconciled"]] == [3, 3]


async def test_a_three_way_repeat_keeps_only_the_heaviest_perspectives_copy():
    findings = [
        finding(Perspective.CREATIVE_VM, "cvm a", "cvm b", "cvm c", "cvm d"),
        finding(Perspective.RETAIL_PSYCHOLOGY, "rp a", "rp b", "rp c", "rp d"),
        finding(Perspective.COMMERCIAL, "com a", "com b", "com c", "com d", "com e"),
    ]
    client = JudgeStub([["CVM-1", "RP-1", "COM-1"]])
    result = await reconcile_findings(
        {"findings": findings, "priorities": HEAVY_ON_COMMERCIAL}, client
    )
    by = {f.perspective: f for f in result["reconciled"]}
    assert by[Perspective.COMMERCIAL].items[0].observation == "com a"
    assert set(by[Perspective.COMMERCIAL].items[0].also_raised_by) == {
        Perspective.CREATIVE_VM, Perspective.RETAIL_PSYCHOLOGY,
    }
    assert "cvm a" not in [i.observation for i in by[Perspective.CREATIVE_VM].items]
    assert "rp a" not in [i.observation for i in by[Perspective.RETAIL_PSYCHOLOGY].items]


async def test_a_section_left_short_is_backfilled_with_new_points(monkeypatch):
    """Losing a duplicate should not cost the reader a point from that specialist.

    The specialist is asked again, shown everything already in the review --
    including the point it just lost -- and told to repeat none of it.
    """
    seen = {}

    async def fake_backfill(state, client, perspective, *, count, exclude):
        seen.update(perspective=perspective, count=count, exclude=[i.observation for _, i in exclude])
        return [item("com new")], None

    monkeypatch.setattr(reconcile_module, "generate_replacements", fake_backfill)

    monkeypatch.setattr(get_settings(), "duplicate_backfill_enabled", True)
    findings = [
        finding(Perspective.CREATIVE_VM, "cvm 0", "cvm 1", "cvm 2", "cvm 3"),
        finding(Perspective.COMMERCIAL, "com 0", "com 1", "com 2"),  # min 3 at 30%
    ]
    client = JudgeStub([["CVM-1", "COM-1"]], [])  # second round: the check finds nothing

    result = await reconcile_findings(
        {"findings": findings, "priorities": HEAVY_ON_CREATIVE}, client
    )

    assert seen["perspective"] is Perspective.COMMERCIAL and seen["count"] == 1
    assert "com 0" in seen["exclude"], "it must not hand back the point it just lost"
    assert {"cvm 0", "cvm 1", "com 1"} <= set(seen["exclude"])
    assert observations(result["reconciled"], Perspective.COMMERCIAL) == ["com 1", "com 2", "com new"]
    assert client.calls == 2, "the replacements are checked too"


async def test_a_replacement_that_still_repeats_is_dropped(monkeypatch):
    async def fake_backfill(state, client, perspective, *, count, exclude):
        return [item("com new")], None

    monkeypatch.setattr(reconcile_module, "generate_replacements", fake_backfill)

    monkeypatch.setattr(get_settings(), "duplicate_backfill_enabled", True)
    findings = [
        finding(Perspective.CREATIVE_VM, "cvm 0", "cvm 1", "cvm 2", "cvm 3"),
        finding(Perspective.COMMERCIAL, "com 0", "com 1", "com 2"),
    ]
    # Round two: the replacement (now COM-4) repeats a Creative point.
    client = JudgeStub([["CVM-1", "COM-1"]], [["CVM-2", "COM-4"]])

    result = await reconcile_findings(
        {"findings": findings, "priorities": HEAVY_ON_CREATIVE}, client
    )

    assert observations(result["reconciled"], Perspective.COMMERCIAL) == ["com 1", "com 2"]
    assert any("commercial shows 2 items against a floor of 3" in e for e in result["errors"])


async def test_a_failed_backfill_leaves_a_short_section_not_a_broken_analysis(monkeypatch):
    async def broken(*args, **kwargs):
        raise RuntimeError("provider down")

    monkeypatch.setattr(reconcile_module, "generate_replacements", broken)

    monkeypatch.setattr(get_settings(), "duplicate_backfill_enabled", True)
    findings = [
        finding(Perspective.CREATIVE_VM, "cvm 0", "cvm 1", "cvm 2", "cvm 3"),
        finding(Perspective.COMMERCIAL, "com 0", "com 1", "com 2"),
    ]
    result = await reconcile_findings(
        {"findings": findings, "priorities": HEAVY_ON_CREATIVE}, JudgeStub([["CVM-1", "COM-1"]])
    )
    assert observations(result["reconciled"], Perspective.COMMERCIAL) == ["com 1", "com 2"]
    assert any("floor of 3" in e for e in result["errors"])


async def test_the_judges_cost_is_counted():
    findings = [
        finding(Perspective.CREATIVE_VM, "a", "b", "c"),
        finding(Perspective.COMMERCIAL, "d", "e", "f"),
    ]
    result = await reconcile_findings({"findings": findings, "priorities": BALANCED}, JudgeStub([]))
    assert result["cost_usd"] == pytest.approx(0.001)
    assert result["model_versions"]["duplicate_judge"] == "judge-stub"


class TruncatingJudge(JudgeStub):
    """Answers with cut-off JSON first, as one provider's decoder did in production."""

    async def complete(self, **kwargs):
        self.calls += 1
        if self.calls == 1:
            return Completion(text='{"groups": [{"reason": "x", "items": ["CVM-1"\n\n', model="judge-stub",
                              cost_usd=0.001)
        payload = {"groups": [{"reason": "same point", "items": ["CVM-1", "COM-1"]}]}
        return Completion(text=json.dumps(payload), model="judge-stub", cost_usd=0.001)


async def test_a_malformed_judge_answer_is_retried_not_abandoned():
    findings = [
        finding(Perspective.CREATIVE_VM, "cvm 0", "cvm 1", "cvm 2", "cvm 3"),
        finding(Perspective.COMMERCIAL, "com 0", "com 1", "com 2", "com 3"),
    ]
    client = TruncatingJudge()

    result = await reconcile_findings(
        {"findings": findings, "priorities": HEAVY_ON_CREATIVE}, client
    )

    assert client.calls == 2
    assert "com 0" not in observations(result["reconciled"], Perspective.COMMERCIAL)
    assert not any("embedding rule" in e for e in result.get("errors", []))
    assert result["cost_usd"] == pytest.approx(0.002), "both attempts were paid for"


@pytest.mark.parametrize(
    ("creative", "psychology", "commercial", "backfill_topics"),
    [
        # Heavy overlap: lighting and signage appear in every section.
        (["lighting", "signage", "spacing", "colour"],
         ["lighting", "signage", "eyeflow"],
         ["lighting", "signage", "price"],
         ["lighting", "bundle", "price"]),
        # Every replacement tries to repeat something already said.
        (["focal", "colour", "balance"],
         ["focal", "dwell", "navigation"],
         ["focal", "price", "hero"],
         ["colour", "dwell", "focal"]),
        # No overlap at all: nothing may be removed.
        (["a1", "a2", "a3"], ["b1", "b2", "b3"], ["c1", "c2", "c3"], []),
    ],
)
async def test_no_two_perspectives_ever_share_a_point(
    monkeypatch, creative, psychology, commercial, backfill_topics
):
    """The client's requirement, stated as a property of the final output.

    However much the specialists overlap, and even when every replacement tries
    to repeat a point already made, no topic survives in two perspectives.
    """
    pending = list(backfill_topics)

    async def repetitive_backfill(state, client, perspective, *, count, exclude):
        return [item(f"topic:{pending.pop(0)} backfill") for _ in range(count) if pending], None

    monkeypatch.setattr(reconcile_module, "generate_replacements", repetitive_backfill)

    monkeypatch.setattr(get_settings(), "duplicate_backfill_enabled", True)
    findings = [
        topical(Perspective.CREATIVE_VM, *creative),
        topical(Perspective.RETAIL_PSYCHOLOGY, *psychology),
        topical(Perspective.COMMERCIAL, *commercial),
    ]

    result = await reconcile_findings({"findings": findings, "priorities": BALANCED}, TopicJudge())

    owners: dict[str, set] = {}
    for perspective, topics in topics_by_perspective(result["reconciled"]).items():
        for topic in topics:
            owners.setdefault(topic, set()).add(perspective)
    repeated = {topic: who for topic, who in owners.items() if len(who) > 1}
    assert not repeated, f"points repeated across perspectives: {repeated}"
    if not backfill_topics:
        assert [len(f.items) for f in result["reconciled"]] == [3, 3, 3]


async def test_backfill_is_off_unless_switched_on(monkeypatch):
    async def must_not_run(*args, **kwargs):
        raise AssertionError("backfill ran while switched off")

    monkeypatch.setattr(reconcile_module, "generate_replacements", must_not_run)
    findings = [
        finding(Perspective.CREATIVE_VM, "cvm 0", "cvm 1", "cvm 2"),
        finding(Perspective.COMMERCIAL, "com 0", "com 1", "com 2"),
    ]
    result = await reconcile_findings(
        {"findings": findings, "priorities": HEAVY_ON_CREATIVE}, JudgeStub([["CVM-1", "COM-1"]])
    )

    assert observations(result["reconciled"], Perspective.COMMERCIAL) == ["com 1", "com 2"]
    assert any("commercial shows 2 items" in e for e in result["errors"])


async def test_without_a_lead_the_losses_are_spread_across_sections():
    """A balanced mix must not hand every contested point to the same side."""
    findings = [
        finding(Perspective.CREATIVE_VM, "cvm 0", "cvm 1", "cvm 2"),
        finding(Perspective.RETAIL_PSYCHOLOGY, "rp 0", "rp 1", "rp 2"),
    ]
    client = JudgeStub([["CVM-1", "RP-1"], ["CVM-2", "RP-2"]])

    result = await reconcile_findings({"findings": findings, "priorities": BALANCED}, client)

    counts = {f.perspective: len(f.items) for f in result["reconciled"]}
    assert counts == {Perspective.CREATIVE_VM: 2, Perspective.RETAIL_PSYCHOLOGY: 2}


async def test_without_a_lead_no_section_is_emptied():
    """Every point Retail Psychology made was also made elsewhere -- once each."""
    findings = [
        finding(Perspective.CREATIVE_VM, "cvm 0", "cvm 1", "cvm 2"),
        finding(Perspective.RETAIL_PSYCHOLOGY, "rp 0", "rp 1", "rp 2"),
        finding(Perspective.COMMERCIAL, "com 0", "com 1", "com 2"),
    ]
    client = JudgeStub([["CVM-1", "RP-1"], ["COM-1", "RP-2"], ["CVM-2", "RP-3"]])

    result = await reconcile_findings({"findings": findings, "priorities": BALANCED}, client)

    assert {f.perspective for f in result["reconciled"]} == set(Perspective)
    assert all(f.items for f in result["reconciled"])
