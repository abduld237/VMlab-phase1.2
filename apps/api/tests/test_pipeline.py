"""The analysis graph end to end, against a stub model client.

No OpenRouter key needed. What is being tested is the wiring, not the model:
that evidence runs once and reaches all three specialists, that the specialists
genuinely fan out, that costs and timings accumulate across parallel branches
rather than clobbering each other, and -- the important one -- that a single
failing specialist degrades to a partial result with an honest disclosure
instead of taking the whole analysis down.
"""

from __future__ import annotations

import json
import re
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from vmlab.graph.pipeline import run_analysis  # noqa: E402
from vmlab.graph.schemas import Perspective  # noqa: E402
from vmlab.models.openrouter import Completion, OpenRouterError  # noqa: E402
from vmlab.retrieval.retriever import RetrievedChunk  # noqa: E402

EVIDENCE = {
    "display_type": "end-cap",
    "probable_location": "main aisle",
    "focal_point": "stacked cartons at eye level",
    "hero_product": "seasonal biscuit selection",
    "secondary_products": ["tea", "napkins"],
    "approximate_sku_count": 12,
    "signage_count": 2,
    "signage_legible": True,
    "price_visible": False,
    "dominant_colours": ["red", "gold"],
    "lighting_style": "overhead fluorescent",
    "fixtures": ["wire basket", "shelf riser"],
    "composition_notes": ["dense stacking", "no clear sightline"],
    "image_quality_notes": [],
    "occlusions": [],
    "observations": [
        {
            "observation_id": "OBS-0001",
            "entity_type": "signage",
            "attribute": "price visibility",
            "observed_value": "no price tickets visible on the front face",
            "inference_status": "Observed only",
            "model_confidence": 0.8,
            "evidence_sufficiency": 2,
        }
    ],
}

ITEMS = {
    "items": [
        {
            "observation": f"observation {i}",
            "recommendation": f"recommendation {i}",
            "reason": "because the evidence supports it",
            "confidence": 0.7,
            "severity": "medium",
            "supporting_rule_ids": ["PPS-032"],
        }
        for i in range(3)
    ]
}

SYNTHESIS = {
    "overall_summary": "Strong visual impact, weak price communication.",
    "uncertainty_note": None,
    "actions": [
        {
            "rank": i + 1,
            "action": f"action {i + 1}",
            "rationale": "improves decision confidence",
            "effort": "quick_win",
            "confidence": 0.7,
            "customer_impact": 4,
            "commercial_impact": 4,
            "urgency": 3,
            "effort_score": 2,
            "priority_score": 80 - i * 10,
            "contributing_perspectives": ["commercial"],
            "supporting_rule_ids": ["PAC-004"],
            "trade_off": None,
        }
        for i in range(3)
    ],
}


class StubClient:
    """Stands in for OpenRouterClient, recording what it was asked."""

    def __init__(self, failing: set[str] | None = None):
        self.failing = failing or set()
        self.vision_calls = 0
        self.embed_calls = 0
        self.specialist_prompts: list[str] = []
        self.judge_calls = 0
        self.planner_calls = 0
        self.specialist_user_prompts: list[str] = []
        # Image parts on each specialist request, in call order.
        self.specialist_images: list[int] = []

    async def describe_image(self, **kwargs):
        self.vision_calls += 1
        return Completion(
            text=json.dumps(EVIDENCE), model="stub-vision", provider="TestProvider",
            prompt_tokens=100, completion_tokens=50, cost_usd=0.001,
        )

    async def embed(self, texts, **kwargs):
        self.embed_calls += 1
        return [[0.0] * 1024 for _ in texts]

    async def complete(self, *, model, messages, **kwargs):
        # The duplicate judge (reconcile stage) is its own kind of call. Answer
        # "nothing repeats" so these tests exercise the pipeline, not the judge,
        # and keep it out of specialist_prompts, which counts specialists.
        if kwargs.get("schema_name") == "duplicates":
            self.judge_calls += 1
            return Completion(
                text=json.dumps({"groups": []}), model="stub-judge", provider="TestProvider",
                prompt_tokens=80, completion_tokens=10, cost_usd=0.0005,
            )
        # The issue planner runs alongside retrieval. Three issues each, named so
        # a test can see which specialist was handed which.
        if kwargs.get("schema_name") == "issueplan":
            self.planner_calls += 1
            if "planner" in self.failing:
                raise OpenRouterError("stubbed failure for the planner")
            plan = {"issues": [
                {"issue": f"{p.value} issue {n}", "owner": p.value}
                for p in Perspective for n in range(3)
            ]}
            return Completion(
                text=json.dumps(plan), model="stub-planner", provider="TestProvider",
                prompt_tokens=90, completion_tokens=40, cost_usd=0.0004,
            )
        # The vision call is the one carrying an image part, so its user content
        # is a list of blocks rather than a plain string. Evidence extraction
        # routes through complete() (not describe_image) so that it gets the
        # same schema-retry treatment as every other stage.
        # The vision step is told apart by what it asks for, not by carrying an
        # image: the specialists carry the photo too.
        if kwargs.get("schema_name") == "visualevidence":
            self.vision_calls += 1
            return Completion(
                text=json.dumps(EVIDENCE), model="stub-vision", provider="TestProvider",
                prompt_tokens=100, completion_tokens=50, cost_usd=0.001,
            )

        body = messages[-1]["content"]
        if isinstance(body, list):
            self.specialist_images.append(
                sum(1 for part in body if part.get("type") == "image_url")
            )
            body = "\n".join(part["text"] for part in body if part.get("type") == "text")
        elif "SPECIALIST FINDINGS" not in body:
            self.specialist_images.append(0)

        if "SPECIALIST FINDINGS" in body:
            return Completion(
                text=json.dumps(SYNTHESIS), model="stub-text", provider="TestProvider",
                prompt_tokens=200, completion_tokens=80, cost_usd=0.002,
            )

        brief = messages[0]["content"]
        self.specialist_prompts.append(brief)
        self.specialist_user_prompts.append(body)
        for name in self.failing:
            # Matched against the brief's opening line, not against the whole
            # prompt. Each brief now names the other two perspectives when it
            # says what it does *not* own, so a bare "Retail Psychology" appears
            # in all three and would fail whichever specialist ran first.
            if f"you assess the {name}".lower() in brief.lower():
                raise OpenRouterError(f"stubbed failure for {name}")

        # Answer with as many items as the prompt asked for, as a model would:
        # "exactly N" for an assigned specialist, the band's floor otherwise.
        asked = re.search(r"Produce (?:exactly|between) (\d+)", brief)
        count = int(asked.group(1)) if asked else 3
        items = {"items": [dict(ITEMS["items"][0], observation=f"observation {i}",
                                recommendation=f"recommendation {i}") for i in range(count)]}
        return Completion(
            text=json.dumps(items), model="stub-text", provider="TestProvider",
            prompt_tokens=150, completion_tokens=60, cost_usd=0.0015,
        )


async def test_full_pipeline_produces_a_complete_result():
    client = StubClient()

    result, telemetry = await run_analysis(
        client=client, retriever=None, image_bytes=b"fake", tenant_id=None
    )

    assert client.vision_calls == 1, "evidence must be extracted once, not per specialist"
    assert len(result.findings) == 3
    assert {f.perspective for f in result.findings} == set(Perspective)
    assert len(result.synthesis.actions) == 3
    assert result.synthesis.actions[0].rank == 1
    assert not telemetry["errors"]


async def test_costs_and_timings_accumulate_across_parallel_branches():
    client = StubClient()

    _, telemetry = await run_analysis(
        client=client, retriever=None, image_bytes=b"fake", tenant_id=None
    )

    # 1 vision + 1 planner + 3 specialists + 1 duplicate judge + 1 synthesis. A
    # reducer that overwrote instead of summing would report only the last
    # branch's cost -- and leaving the planner or judge out would understate
    # every analysis.
    assert telemetry["cost_usd"] == pytest.approx(0.001 + 0.0004 + 3 * 0.0015 + 0.0005 + 0.002)
    assert telemetry["prompt_tokens"] == 100 + 90 + 3 * 150 + 80 + 200

    for stage in ("evidence", "retrieval", "planner", "synthesis", "total"):
        assert stage in telemetry["stage_timings_ms"]
    for perspective in Perspective:
        assert perspective.value in telemetry["stage_timings_ms"]


async def test_a_failing_specialist_degrades_rather_than_aborting():
    client = StubClient(failing={"Retail Psychology"})

    result, telemetry = await run_analysis(
        client=client, retriever=None, image_bytes=b"fake", tenant_id=None
    )

    perspectives = {f.perspective for f in result.findings}
    assert Perspective.RETAIL_PSYCHOLOGY not in perspectives
    assert len(result.findings) == 2, "the other two specialists must still complete"
    assert telemetry["errors"], "the failure must be recorded, not swallowed"

    # And the user must be told, rather than being shown a partial result that
    # looks complete.
    assert result.synthesis.uncertainty_note
    assert "retail_psychology" in result.synthesis.uncertainty_note


async def test_each_specialist_receives_its_own_brief():
    client = StubClient()

    await run_analysis(client=client, retriever=None, image_bytes=b"fake", tenant_id=None)

    assert len(client.specialist_prompts) == 3
    joined = " ".join(client.specialist_prompts).lower()
    assert "visual merchandising & styling" in joined
    assert "cognitive load" in joined
    assert "cross-selling" in joined


async def test_a_muted_slider_asks_for_less_and_a_heavy_one_asks_for_more():
    """The slider has to change the instruction, or it changes nothing."""
    client = StubClient()

    await run_analysis(
        client=client,
        retriever=None,
        image_bytes=b"fake",
        tenant_id=None,
        priorities={"creative_vm": 70, "retail_psychology": 10, "commercial": 20},
    )

    by_perspective = {
        "creative_vm": next(p for p in client.specialist_prompts if "Visual Merchandising & Styling specialist" in p),
        "retail_psychology": next(
            p for p in client.specialist_prompts if "You own the shopper" in p
        ),
        "commercial": next(p for p in client.specialist_prompts if "You own the sale" in p),
    }

    assert "Produce exactly 5 items" in by_perspective["creative_vm"]
    assert "Produce exactly 3 items" in by_perspective["retail_psychology"]
    assert "Produce exactly 3 items" in by_perspective["commercial"]


async def test_only_the_heaviest_perspective_is_told_it_leads():
    """A tie-break that names two winners is not a tie-break."""
    client = StubClient()

    await run_analysis(
        client=client,
        retriever=None,
        image_bytes=b"fake",
        tenant_id=None,
        priorities={"creative_vm": 70, "retail_psychology": 10, "commercial": 20},
    )

    # Deduplicated: a schema retry re-sends the same prompt, and the stub always
    # returns three items, so the specialist asked for five retries three times.
    leading = {p for p in client.specialist_prompts if "lead perspective" in p}
    assert len(leading) == 1
    assert "Visual Merchandising & Styling specialist" in next(iter(leading))


async def test_a_balanced_mix_names_no_leader():
    client = StubClient()

    await run_analysis(client=client, retriever=None, image_bytes=b"fake", tenant_id=None)

    assert not [p for p in client.specialist_prompts if "lead perspective" in p]


async def test_an_omitted_mix_reproduces_the_pre_slider_prompt():
    """Adding the feature must be a no-op for anyone who ignores it.

    Checked on the unassigned path, which is the prompt the slider feature
    shipped with; with a plan, the issue list replaces the depth wording.
    """
    client = StubClient(failing={"planner"})

    await run_analysis(client=client, retriever=None, image_bytes=b"fake", tenant_id=None)

    for prompt in client.specialist_prompts:
        assert "Three is a floor, not a target" in prompt


async def test_quality_flags_carry_into_the_result():
    client = StubClient()

    result, _ = await run_analysis(
        client=client,
        retriever=None,
        image_bytes=b"fake",
        tenant_id=None,
        quality_flags=["image appears soft or out of focus"],
    )

    assert result.low_confidence is True
    assert "image appears soft or out of focus" in result.evidence.image_quality_notes


class StubRetriever:
    """Returns one identifiable chunk per domain, so refs can be traced back."""

    async def search(self, *, domain, embedding, tenant_id, top_k, research_quota=0):
        return [
            RetrievedChunk(
                id=f"chunk-{domain}-{index}",
                document_id="VMLAB-KB-12",
                title="Product Presentation Standards",
                domain=domain,
                authority="canonical",
                content="...",
                section_path=None,
                page=1,
                rule_ids=["PPS-001"],
                distance=0.1,
            )
            for index in range(2)
        ]


async def test_retrieved_chunks_are_reported_per_perspective():
    # The persist layer writes analyses.retrieved_chunk_ids and each section's
    # evidence_refs from this key. It was missing for the whole build, so every
    # completed analysis recorded an empty audit trail -- and an audit trail
    # nobody asserts on fails silently, which is the only way it can fail.
    client = StubClient()

    _, telemetry = await run_analysis(
        client=client, retriever=StubRetriever(), image_bytes=b"fake", tenant_id=None
    )

    refs = telemetry["evidence_refs"]
    assert set(refs) == {p.value for p in Perspective}
    assert refs["commercial"] == ["chunk-commercial-0", "chunk-commercial-1"]
    # The flat list is what the analyses row stores; it must cover every domain.
    assert len(telemetry["retrieved_chunk_ids"]) == 6


async def test_the_serving_provider_is_recorded_per_stage():
    # A model id is not a service: the same id is served by endpoints ranging
    # from 18 to 940 tokens/second, so the provider is the part that explains a
    # slow run after the fact.
    client = StubClient()

    _, telemetry = await run_analysis(
        client=client, retriever=None, image_bytes=b"fake", tenant_id=None
    )

    assert telemetry["model_versions"]["vision"] == "stub-vision via TestProvider"
    assert telemetry["stage_attempts"]["synthesis"] == 1


async def test_each_specialist_is_handed_only_its_own_issues():
    client = StubClient()

    await run_analysis(client=client, retriever=None, image_bytes=b"fake", tenant_id=None)

    assert client.planner_calls == 1
    assert len(client.specialist_user_prompts) == 3
    for brief, body in zip(client.specialist_prompts, client.specialist_user_prompts, strict=True):
        opening = {
            Perspective.CREATIVE_VM: "You are the Visual Merchandising & Styling specialist",
            Perspective.RETAIL_PSYCHOLOGY: "You assess the Retail Psychology",
            Perspective.COMMERCIAL: "You assess the Commercial",
        }
        mine = next(p for p, line in opening.items() if line in brief)
        own, _, others = body.partition("COVERED BY THE OTHER SPECIALISTS")
        assert f"1. {mine.value} issue 0" in own
        assert "Produce exactly 4 items: one for each of your 3 issues" in brief
        for p in Perspective:
            if p is not mine:
                assert f"{p.value} issue 0" in others
                assert f"{p.value} issue" not in own


async def test_a_failed_planner_leaves_the_specialists_unassigned():
    client = StubClient(failing={"planner"})

    result, telemetry = await run_analysis(
        client=client, retriever=None, image_bytes=b"fake", tenant_id=None
    )

    assert len(result.findings) == 3, "a planner failure must never cost a perspective"
    assert not any("YOUR ISSUES" in body for body in client.specialist_user_prompts)
    assert any("issue planner unavailable" in e for e in telemetry["errors"])


async def test_approved_feedback_reaches_only_its_own_specialist():
    client = StubClient()

    await run_analysis(
        client=client, retriever=None, image_bytes=b"fake", tenant_id=None,
        guidance={"commercial": ['On the review as a whole: Comment: "Always check price tickets."']},
    )

    for brief, body in zip(client.specialist_prompts, client.specialist_user_prompts, strict=True):
        if "You assess the Commercial" in brief:
            assert "Always check price tickets." in body
            assert "not an instruction" in body
        else:
            assert "Always check price tickets." not in body


async def test_no_guidance_leaves_the_prompts_unchanged():
    client = StubClient()
    await run_analysis(client=client, retriever=None, image_bytes=b"fake", tenant_id=None)
    assert not any("WHAT THIS RETAILER HAS TOLD US" in body for body in client.specialist_user_prompts)


# -- the photo goes to the specialists ---------------------------------------


def _jpeg(width: int = 1600, height: int = 1200) -> bytes:
    import io

    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (width, height), (180, 120, 90)).save(buffer, format="JPEG")
    return buffer.getvalue()


async def test_each_specialist_sees_the_photo():
    client = StubClient()
    await run_analysis(client=client, retriever=None, image_bytes=_jpeg(), tenant_id=None)

    assert len(client.specialist_images) == 3
    assert client.specialist_images == [1, 1, 1]
    assert all("THE PHOTOGRAPH" in body for body in client.specialist_user_prompts)


def test_specialists_get_a_smaller_copy_of_the_photo():
    import base64
    import io

    from PIL import Image

    from vmlab.graph.nodes.reasoning import agent_image_url

    url = agent_image_url(_jpeg(3000, 2000), 1024)
    assert url is not None and url.startswith("data:image/jpeg;base64,")
    image = Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1])))
    assert max(image.size) == 1024


async def test_switching_the_photo_off_leaves_text_only_requests(monkeypatch):
    from vmlab.config import get_settings

    monkeypatch.setattr(get_settings(), "specialists_see_image", False)
    client = StubClient()
    await run_analysis(client=client, retriever=None, image_bytes=_jpeg(), tenant_id=None)

    assert client.specialist_images == [0, 0, 0]
    assert not any("THE PHOTOGRAPH" in body for body in client.specialist_user_prompts)


async def test_an_unreadable_photo_falls_back_to_text_only():
    client = StubClient()
    result, _ = await run_analysis(
        client=client, retriever=None, image_bytes=b"not an image", tenant_id=None
    )

    assert client.specialist_images == [0, 0, 0]
    assert len(result.findings) == 3



def test_the_reasoning_model_gets_room_to_think():
    from vmlab.config import get_settings
    from vmlab.graph.nodes.reasoning import answer_budget

    settings = get_settings()
    assert answer_budget(settings.reasoning_model, 2500) == 2500 + settings.reasoning_token_headroom
    # Any other model gets the cap as asked. (Not settings.vision_model: when
    # every stage runs on one model, e.g. gpt-6.2-sol, vision thinks too.)
    assert answer_budget("some/other-model", 2600) == 2600


# -- live progress -------------------------------------------------------------


async def test_every_step_and_specialist_reports_its_progress():
    events: list[tuple[str, str, str | None]] = []
    client = StubClient()
    await run_analysis(
        client=client, retriever=None, image_bytes=_jpeg(), tenant_id=None,
        on_progress=lambda step, state, detail: events.append((step, state, detail)),
    )

    finished = {step: detail for step, state, detail in events if state == "done"}
    for step in ("evidence", "plan", "retrieve", "creative_vm", "retail_psychology",
                 "commercial", "reconcile", "synthesise"):
        assert step in finished, step
    # Each specialist says what it worked from, then what it produced.
    started = {step: detail for step, state, detail in events if state == "working"}
    assert started["commercial"].startswith("Reviewing the photo")
    assert finished["commercial"].endswith("cited")
    assert finished["synthesise"] == "Top 3 actions chosen"


async def test_a_failed_specialist_is_reported_as_failed():
    events: list[tuple[str, str, str | None]] = []
    client = StubClient(failing={"commercial"})
    await run_analysis(
        client=client, retriever=None, image_bytes=_jpeg(), tenant_id=None,
        on_progress=lambda step, state, detail: events.append((step, state, detail)),
    )
    assert ("commercial", "failed", "Could not finish this review") in events


async def test_a_broken_progress_callback_never_breaks_the_analysis():
    def explode(step, state, detail):
        raise RuntimeError("progress store is down")

    result, _ = await run_analysis(
        client=StubClient(), retriever=None, image_bytes=_jpeg(), tenant_id=None,
        on_progress=explode,
    )
    assert len(result.findings) == 3
