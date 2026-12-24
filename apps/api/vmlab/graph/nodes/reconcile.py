"""Stage 3.5: no two agents may make the same point.

The client's requirement, from the October meeting, is absolute: every agent
gives feedback unique to its specialism, and agent A may never repeat agent B or
C. The earlier version of this stage only made repetition less likely. It
removed duplicates an embedding rule caught, kept a duplicate whenever removing
it would have left a section short, and under-removed by design. This version
makes it a guarantee.

Why repetition happens at all: the three specialists reason over one shared
`VisualEvidence`, and the domains overlap on the same physical facts. A weak
focal point is a composition fault, an attention fault and a hero-visibility
fault at once. `prompts.SPECIALIST_BRIEFS` asks each specialist to stay on its
own ground, but they run in parallel and cannot see what the others are about to
say. The issue planner (`reasoning.plan_issues`) now divides the display's
issues between them before they start, which prevents most repetition; but only
a stage after the fan-in can see the whole set, so this is where the guarantee
is enforced -- the planner prevents, this makes it true, as with citations.

Four steps:

1. **Find.** An LLM judge reads every item from every specialist and groups the
   ones that make the same point, however differently they are worded. If the
   judge is unavailable, the embedding rule that preceded it is the fallback.
2. **Drop.** In each group the item from the perspective the user weighted
   highest survives; every other perspective's copy is removed. Always -- there
   is no longer a floor that keeps a duplicate to protect a section's length.
   The survivor records who else raised it, because several specialists reaching
   one finding independently is a severity signal worth keeping.
3. **Backfill.** A perspective left below its band's minimum is asked once, in
   parallel with any others, for new points -- shown everything already in the
   review and told to repeat none of it.
4. **Check.** Replacements are judged against everything else, and any that
   still repeat a point are dropped. Replacements always lose that comparison,
   which is what guarantees the stage terminates.

A section that ends short is shown short, and the shortfall is recorded. An
honest shorter section is the right trade for a guarantee of no repetition.
"""

from __future__ import annotations

import asyncio
import logging
import math
import statistics
import time
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, Field

from vmlab.config import get_settings
from vmlab.graph.nodes.reasoning import _reasoning_for, answer_budget, generate_replacements
from vmlab.graph.priorities import balanced_weights, band_for, lead_perspective
from vmlab.graph.schemas import Perspective, SpecialistFinding, SpecialistItem
from vmlab.graph.state import AnalysisState
from vmlab.models.openrouter import OpenRouterClient, strict_schema

logger = logging.getLogger(__name__)

# The embedding fallback needs enough vectors for mean-centring to mean
# something. Below this it passes through rather than guess.
MIN_ITEMS_TO_COMPARE = 6

_CODES = {
    Perspective.CREATIVE_VM: "CVM",
    Perspective.RETAIL_PSYCHOLOGY: "RP",
    Perspective.COMMERCIAL: "COM",
}
_LABELS = {
    Perspective.CREATIVE_VM: "Creative / Visual Merchandising",
    Perspective.RETAIL_PSYCHOLOGY: "Retail Psychology",
    Perspective.COMMERCIAL: "Commercial",
}

Coord = tuple[int, int]  # (finding index, item index)


# ----------------------------------------------------------- the judge ------


class _Group(BaseModel):
    # Reason before items, deliberately. With items last-but-one, one provider's
    # constrained decoder let the model emit blank lines after the array until
    # it ran out of tokens -- half the judge calls on the benchmark set came back
    # as truncated JSON and fell back to the weaker embedding rule.
    reason: str = Field(description="One short sentence on what they share")
    items: list[str] = Field(description="Labels of items that make the same point")


class _Verdict(BaseModel):
    groups: list[_Group]


JUDGE_SYSTEM = """\
You check a retail display review for repetition between three specialist
reviewers: Creative / Visual Merchandising, Retail Psychology and Commercial.
Each item below is labelled with its reviewer.

Two items make THE SAME POINT when they identify the same problem or opportunity
in the display, or when carrying out one recommendation would largely carry out
the other -- even when one is phrased as composition, another as shopper
attention and the third as sales.

They are DIFFERENT points when they concern the same object but a different
problem, or when the actions they recommend are different things to do: the hero
product's lighting and the hero product's price label are two points, not one,
and adding an accent colour is a different action from adding accent lighting
even when both aim at contrast. Sharing a goal such as "draw the eye" does not
make two points the same.

Return every group of items that make the same point. A group must contain items
from at least two different reviewers. Items that appear in no group are unique;
do not list them. If nothing repeats, return an empty list.

Respond with a single JSON object matching the schema. No prose."""


def _label(findings: list[SpecialistFinding], coord: Coord) -> str:
    finding = findings[coord[0]]
    return f"{_CODES[finding.perspective]}-{coord[1] + 1}"


def _render(findings: list[SpecialistFinding], coords: list[Coord]) -> str:
    lines = []
    for coord in coords:
        finding = findings[coord[0]]
        item = finding.items[coord[1]]
        lines.append(
            f"[{_label(findings, coord)}] ({_LABELS[finding.perspective]}) "
            f"{item.observation} -> {item.recommendation}"
        )
    return "\n".join(lines)


@dataclass
class _Spend:
    """What this stage cost, so the per-analysis figure stays a measurement."""

    cost_usd: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    models: dict[str, str] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)

    def add(self, completion: Any, stage: str) -> None:
        self.cost_usd += getattr(completion, "cost_usd", 0.0) or 0.0
        self.prompt_tokens += getattr(completion, "prompt_tokens", 0) or 0
        self.completion_tokens += getattr(completion, "completion_tokens", 0) or 0
        model = getattr(completion, "model", "")
        if model:
            self.models[stage] = model

    def telemetry(self) -> dict:
        out: dict[str, Any] = {
            "cost_usd": self.cost_usd,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
        }
        if self.models:
            out["model_versions"] = dict(self.models)
        if self.errors:
            out["errors"] = list(self.errors)
        return out


async def _judge(
    client: OpenRouterClient,
    findings: list[SpecialistFinding],
    coords: list[Coord],
    spend: _Spend,
) -> list[list[Coord]] | None:
    """Groups of items making the same point, or None if the judge could not answer.

    None means "fall back", not "no duplicates" -- the two must never be confused,
    or an outage would silently switch the guarantee off.
    """
    settings = get_settings()
    by_label = {_label(findings, coord): coord for coord in coords}
    messages = [
        {"role": "system", "content": JUDGE_SYSTEM},
        {"role": "user", "content": _render(findings, coords)},
    ]
    async def ask() -> _Verdict:
        # Two attempts inside one deadline: a malformed answer is usually a
        # provider's decoder misbehaving, and a second call often lands on a
        # different provider. Every attempt's cost is counted.
        last: Exception | None = None
        for _ in range(2):
            completion = await client.complete(
                model=settings.reasoning_model,
                messages=messages,
                max_tokens=answer_budget(settings.reasoning_model, 2000),
                temperature=0.0,
                json_schema=strict_schema(_Verdict.model_json_schema()),
                schema_name="duplicates",
                reasoning=_reasoning_for(settings.reasoning_effort),
            )
            spend.add(completion, "duplicate_judge")
            try:
                return _Verdict.model_validate(completion.as_json())
            except Exception as exc:  # noqa: BLE001 - retried, then reported
                last = exc
        raise last  # type: ignore[misc]

    try:
        verdict = await asyncio.wait_for(ask(), timeout=settings.duplicate_judge_timeout_seconds)
    except Exception as exc:  # noqa: BLE001 - the fallback exists for exactly this
        reason = "timed out" if isinstance(exc, TimeoutError) else f"{type(exc).__name__}: {str(exc)[:200]}"
        logger.warning("duplicate judge unavailable (%s); using the embedding rule", reason)
        return None

    groups: list[list[Coord]] = []
    for group in verdict.groups:
        members = [by_label[label] for label in group.items if label in by_label]
        # Unknown labels are ignored rather than trusted; a group the judge
        # padded with an invented label still counts for the real ones.
        if len({findings[c[0]].perspective for c in members}) >= 2:
            groups.append(members)
    return groups


# ------------------------------------------------ the embedding fallback ----


def _cosine(left: list[float], right: list[float]) -> float:
    """Cosine similarity, with a zero vector treated as similar to nothing."""
    left_norm = math.sqrt(sum(value * value for value in left))
    right_norm = math.sqrt(sum(value * value for value in right))
    if left_norm == 0.0 or right_norm == 0.0:
        return 0.0
    return sum(a * b for a, b in zip(left, right, strict=True)) / (left_norm * right_norm)


def _centre(vectors: list[list[float]]) -> list[list[float]]:
    """Subtract the mean vector, so similarity measures what *differs*.

    Every finding describes the same photograph, so they share a large common
    component and raw cosine mostly measures that. Removing the mean leaves the
    part that distinguishes them.
    """
    count = len(vectors)
    width = len(vectors[0])
    mean = [sum(vector[i] for vector in vectors) / count for i in range(width)]
    return [[value - mean[i] for i, value in enumerate(vector)] for vector in vectors]


_MAD_TO_SIGMA = 1.4826


def _duplicate_threshold(scores: list[float]) -> float:
    """Where this analysis's own distribution stops being ordinary (see config.py)."""
    settings = get_settings()
    median = statistics.median(scores)
    deviation = statistics.median([abs(score - median) for score in scores])
    relative = median + settings.duplicate_sigma * _MAD_TO_SIGMA * deviation
    return max(relative, settings.duplicate_similarity_floor)


async def _embedding_groups(
    client: OpenRouterClient, findings: list[SpecialistFinding], coords: list[Coord]
) -> list[list[Coord]] | None:
    """The pre-judge rule: pairs far outside this analysis's own similarity spread."""
    texts = [
        f"{findings[f].items[i].observation} {findings[f].items[i].recommendation}"
        for f, i in coords
    ]
    try:
        vectors = await asyncio.wait_for(
            client.embed(texts), timeout=get_settings().reconcile_embed_timeout_seconds
        )
    except Exception as exc:  # noqa: BLE001
        reason = "timed out" if isinstance(exc, TimeoutError) else str(exc)
        logger.warning("could not embed findings for reconciliation: %s", reason)
        return None
    if len(vectors) != len(texts) or len(vectors) < MIN_ITEMS_TO_COMPARE:
        return []

    vectors = _centre(vectors)
    scored: dict[tuple[int, int], float] = {}
    for left in range(len(coords)):
        for right in range(left + 1, len(coords)):
            if coords[left][0] != coords[right][0]:
                scored[(left, right)] = _cosine(vectors[left], vectors[right])
    if not scored:
        return []
    threshold = _duplicate_threshold(list(scored.values()))
    return [
        [coords[left], coords[right]]
        for (left, right), score in scored.items()
        if score >= threshold
    ]


# ------------------------------------------------------------- the stage ----


def _rank(weights: dict[str, int]) -> dict[Perspective, tuple[int, int]]:
    """Heaviest first, declaration order breaking ties, so reruns agree."""
    order = list(Perspective)
    return {p: (-weights.get(p.value, 0), order.index(p)) for p in order}


def _credit(item: SpecialistItem, perspective: Perspective) -> None:
    """Record that another perspective independently made this point."""
    if perspective not in item.also_raised_by:
        item.also_raised_by.append(perspective)


async def _find(
    client: OpenRouterClient,
    findings: list[SpecialistFinding],
    coords: list[Coord],
    spend: _Spend,
) -> list[list[Coord]]:
    """Judge first, embedding rule if the judge cannot answer."""
    groups = await _judge(client, findings, coords, spend)
    if groups is not None:
        return groups
    spend.errors.append("duplicate judge unavailable; the embedding rule was used instead")
    groups = await _embedding_groups(client, findings, coords)
    if groups is None:
        spend.errors.append("duplicate findings were not reconciled: no judge and no embeddings")
        return []
    return groups


async def reconcile_findings(state: AnalysisState, client: OpenRouterClient) -> dict:
    """Guarantee that no two perspectives make the same point.

    Returns `reconciled` -- a separate key from `findings`, which the three
    specialists write concurrently through an `operator.add` reducer and so
    cannot be rewritten in place.
    """
    started = time.monotonic()
    original: list[SpecialistFinding] = list(state.get("findings") or [])
    spend = _Spend()

    def done(reconciled: list[SpecialistFinding]) -> dict:
        return {
            "reconciled": reconciled,
            "stage_timings_ms": {"reconcile": int((time.monotonic() - started) * 1000)},
            **spend.telemetry(),
        }

    if len(original) < 2:
        return done(original)

    weights = state.get("priorities") or balanced_weights()
    rank = _rank(weights)

    # Work on copies: another node's state must not be edited in place, or a
    # retry or checkpoint would replay against already-changed data.
    findings = [
        SpecialistFinding(
            perspective=f.perspective, items=[item.model_copy(deep=True) for item in f.items]
        )
        for f in original
    ]
    removed: set[Coord] = set()

    def coords_of(include_removed: bool = False) -> list[Coord]:
        return [
            (f, i)
            for f, finding in enumerate(findings)
            for i in range(len(finding.items))
            if include_removed or (f, i) not in removed
        ]

    lead = lead_perspective(weights)

    def surviving(f: int) -> int:
        return sum(1 for i in range(len(findings[f].items)) if (f, i) not in removed)

    def keeper_key(c: Coord) -> tuple:
        # With a clear lead from the sliders, the lead keeps every point it
        # shares. Without one, the copy stays in whichever section has the
        # fewest points left, so the loss is spread rather than landing on one
        # perspective. Ranking by weight alone, a balanced 34/33/33 gave every
        # contested point to the same side: on the benchmark set Retail
        # Psychology lost on all ten photos and once lost its whole section.
        perspective = findings[c[0]].perspective
        if lead is not None:
            return (perspective is not lead, rank[perspective], c[1])
        return (surviving(c[0]), rank[perspective], c[1])

    # -- 1 and 2: find duplicates; keep one copy, drop the others
    for group in await _find(client, findings, coords_of(), spend):
        live = [c for c in group if c not in removed]
        if len({findings[c[0]].perspective for c in live}) < 2:
            continue
        winner = min(live, key=keeper_key)
        winner_perspective = findings[winner[0]].perspective
        for coord in live:
            loser_perspective = findings[coord[0]].perspective
            if loser_perspective == winner_perspective:
                continue  # a specialist repeating itself is not this stage's to fix
            removed.add(coord)
            _credit(findings[winner[0]].items[winner[1]], loser_perspective)
            # The copy that stays now stands for the confirmed mistake.
            if findings[coord[0]].items[coord[1]].mistake and not findings[winner[0]].items[winner[1]].mistake:
                findings[winner[0]].items[winner[1]].mistake = findings[coord[0]].items[coord[1]].mistake
            logger.info(
                "dropped duplicate from %s (kept in %s): %s",
                loser_perspective.value, winner_perspective.value,
                findings[coord[0]].items[coord[1]].recommendation[:120],
            )

    # -- 3: backfill any perspective now below its band's minimum
    shortfall: dict[int, int] = {}
    for f, finding in enumerate(findings):
        surviving = sum(1 for i in range(len(finding.items)) if (f, i) not in removed)
        minimum = band_for(weights.get(finding.perspective.value, 0)).min_items
        if surviving < minimum and surviving < len(finding.items):
            # Only perspectives that *lost* items are backfilled. One that came
            # back short from the specialist itself is a different failure, and
            # the specialist stage has already recorded it.
            shortfall[f] = minimum - surviving

    if shortfall and get_settings().duplicate_backfill_enabled:
        everything = [(findings[f].perspective, findings[f].items[i]) for f, i in coords_of()]

        async def backfill(f: int, need: int) -> tuple[int, list[SpecialistItem]]:
            perspective = findings[f].perspective
            # Its own dropped items are excluded too, so it cannot simply hand
            # back the point it just lost.
            own_dropped = [
                (perspective, findings[f].items[i])
                for ff, i in removed if ff == f
            ]
            try:
                items, outcome = await generate_replacements(
                    state, client, perspective, count=need, exclude=everything + own_dropped
                )
            except Exception as exc:  # noqa: BLE001 - a short section beats a failed run
                logger.warning("backfill for %s failed: %s", perspective.value, exc)
                return f, []
            if outcome is not None:
                spend.cost_usd += outcome.cost_usd
                spend.prompt_tokens += outcome.prompt_tokens
                spend.completion_tokens += outcome.completion_tokens
                if outcome.completion is not None:
                    spend.models[f"{perspective.value}_backfill"] = outcome.completion.model
            return f, items

        results = await asyncio.gather(*(backfill(f, need) for f, need in shortfall.items()))

        new: set[Coord] = set()
        for f, items in results:
            for item in items:
                findings[f].items.append(item)
                new.add((f, len(findings[f].items) - 1))

        # -- 4: the replacements must not repeat anything either
        if new:
            for group in await _find(client, findings, coords_of(), spend):
                live = [c for c in group if c not in removed]
                if len({findings[c[0]].perspective for c in live}) < 2:
                    continue
                fresh = [c for c in live if c in new]
                established = [c for c in live if c not in new]
                # A replacement always loses to something already in the review.
                # If a group is made only of replacements, the heaviest keeps it.
                keeper = (
                    min(established, key=lambda c: (rank[findings[c[0]].perspective], c[1]))
                    if established
                    else min(fresh, key=lambda c: (rank[findings[c[0]].perspective], c[1]))
                )
                for coord in fresh:
                    if coord != keeper and findings[coord[0]].perspective != findings[keeper[0]].perspective:
                        removed.add(coord)
                        logger.info("dropped a backfilled item that still repeated a point")

    reconciled: list[SpecialistFinding] = []
    for f, finding in enumerate(findings):
        items = [item for i, item in enumerate(finding.items) if (f, i) not in removed]
        minimum = band_for(weights.get(finding.perspective.value, 0)).min_items
        if len(items) < minimum and f in shortfall:
            spend.errors.append(
                f"{finding.perspective.value} shows {len(items)} "
                f"{'item' if len(items) == 1 else 'items'} against a floor of "
                f"{minimum}: the rest repeated points other perspectives made"
            )
        # SpecialistFinding requires at least one item, so a perspective left
        # with none is omitted rather than constructed empty; synthesis already
        # discloses a missing perspective in its uncertainty note.
        if items:
            reconciled.append(SpecialistFinding(perspective=finding.perspective, items=items))

    if removed:
        logger.info("reconciliation removed %d duplicate finding(s)", len(removed))
    return done(reconciled)
