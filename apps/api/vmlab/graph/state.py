"""The state threaded through the analysis graph.

The three specialists run in parallel and all write to the same `findings` key,
so it needs a reducer -- without one, LangGraph raises on the concurrent update
and the fan-out silently becomes a fan-in of one. `operator.add` on a list is
the whole mechanism.

Costs and timings accumulate the same way, which is what makes the per-analysis
figure reported to the client a measurement rather than an estimate.
"""

from __future__ import annotations

import operator
from typing import Annotated, TypedDict

from vmlab.graph.schemas import SpecialistFinding, Synthesis, VisualEvidence
from vmlab.retrieval.retriever import RetrievedChunk


def merge_dicts(left: dict, right: dict) -> dict:
    return {**left, **right}


class AnalysisState(TypedDict, total=False):
    # --- inputs ------------------------------------------------------------
    analysis_id: str
    tenant_id: str
    image_bytes: bytes
    mime_type: str
    quality_flags: list[str]
    # Optional context the user supplied before submitting (FR-04).
    display_type: str | None
    campaign_objective: str | None
    hero_product: str | None
    # The active tenant's brand profile. Only ever this tenant's (FR-20).
    brand_context: dict | None
    # How the user weighted the three specialists for this run, keyed by
    # perspective value and summing to 100. Set once before the graph starts and
    # read by the specialists and the reconcile stage; never written by a node,
    # so it needs no reducer.
    priorities: dict[str, int]
    # This workspace's approved feedback, keyed by perspective value, each a
    # short line ready for the prompt. Read once before the graph starts; empty
    # for a workspace with none, which leaves the prompts exactly as before.
    guidance: dict[str, list[str]]

    # --- stage outputs -----------------------------------------------------
    evidence: VisualEvidence
    # True when this review uses the multimodal knowledge: new prompts, reference pages
    # with their pictures, an object list. False is the review as it was before. Set at
    # the start, and turned off by the retrieval stage if the new search fails.
    multimodal: bool
    # The short object list (inventory.list_objects), green/amber/red. Empty without it.
    objects: list[dict]
    # What to look up for this display (retrieval.multimodal.LookUp, as a dict).
    lookup: dict
    # Only with KNOWLEDGE_STRICT_PLAN. `voted` is the look-up's lines that the votes call a
    # mistake (nodes/votes.py), None when they gave no answer; `votes` is every line's grades.
    # `mistakes` is where the plan put them: issue numbers per perspective. `missing` is what
    # no specialist wrote, as (perspective, issue number), and `late` the findings written
    # for those, which join the review at the closing step.
    voted: list[int] | None
    votes: dict[int, list[int]]
    mistakes: dict[str, list[int]]
    missing: list[tuple[str, int]]
    late: Annotated[list[SpecialistFinding], operator.add]
    # From the planner: one sentence on what the display does well, for the summary; which
    # lines of the look-up it confirmed as faults; what else it saw; and the reference
    # pages the display breaks, as {source, seen}.
    strength: str
    faults: list[str]
    first_look: list[str]
    checks: list[dict]
    retrieved: Annotated[dict[str, list[RetrievedChunk]], merge_dicts]
    # The planner's division of the display's issues, keyed by perspective value.
    # Empty when the planner failed, which leaves the specialists unassigned and
    # reconcile as the only guard -- slower and more lossy, but complete.
    assignments: dict[str, list[str]]
    findings: Annotated[list[SpecialistFinding], operator.add]
    # The same findings with cross-perspective duplicates removed. A separate
    # key rather than a rewrite of `findings`: that one accumulates through
    # `operator.add`, so a node returning a shorter list would append it instead
    # of replacing it. Written by one node only, hence no reducer here either.
    reconciled: list[SpecialistFinding]
    # What the synthesis took out or rewrote after holding the findings against the photo.
    corrections: list[dict]
    synthesis: Synthesis

    # --- observability -----------------------------------------------------
    stage_timings_ms: Annotated[dict[str, int], merge_dicts]
    # How many model calls each stage actually took. A stage that needed three
    # attempts paid three times over in latency, and without this the only
    # symptom is a slow run with no explanation.
    stage_attempts: Annotated[dict[str, int], merge_dicts]
    model_versions: Annotated[dict[str, str], merge_dicts]
    cost_usd: Annotated[float, operator.add]
    prompt_tokens: Annotated[int, operator.add]
    completion_tokens: Annotated[int, operator.add]
    errors: Annotated[list[str], operator.add]
