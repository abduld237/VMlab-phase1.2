"""The model-driven stages: evidence extraction, the specialists, and synthesis.

Every node here follows the same discipline. Call the model asking for JSON,
validate against the pydantic schema, retry once on a schema failure, and on a
second failure degrade rather than abort -- a partial analysis with two
specialists is worth more to the user than an error page, and the missing
perspective is recorded in state["errors"] so it surfaces honestly rather than
looking like a complete result.
"""

from __future__ import annotations

import asyncio
import base64
import io
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from PIL import Image, ImageOps
from pydantic import BaseModel, Field, ValidationError, create_model

from vmlab.config import get_settings
from vmlab.graph import prompts
from vmlab.graph.nodes import team
from vmlab.graph.priorities import Band, balanced_weights, band_for, lead_perspective
from vmlab.graph.schemas import (
    CheckedPoint,
    CheckedSynthesis,
    Perspective,
    SpecialistFinding,
    SpecialistItem,
    SpecialistItemDraft,
    StrictCheckedSynthesis,
    Synthesis,
    VisualEvidence,
)
from vmlab.graph.state import AnalysisState
from vmlab.models.openrouter import (
    Completion,
    OpenRouterClient,
    OpenRouterError,
    strict_schema,
)
from vmlab.retrieval.retriever import RetrievedChunk

logger = logging.getLogger(__name__)

# Rule-bearing chunks average 2,000-2,500 characters, so a 6,000 budget fit only
# two or three and routinely cut every citable rule out of the prompt. This holds
# roughly the full top-k without meaningfully moving cost: a measured analysis
# runs at $0.0024 and the prompt is a small part of that.
MAX_KNOWLEDGE_CHARS = 16000


class SpecialistItems(BaseModel):
    """The {"items": [...]} envelope the specialist prompt asks for.

    Models are markedly more reliable returning a named array inside an object
    than a bare top-level array, so the envelope is asked for and unwrapped here.

    This is the balanced-mix shape. A weighted analysis uses `items_envelope`
    below, which is the same model with the bounds moved.
    """

    # FR-07/08/09 require three to five. Asking pydantic to enforce the floor is
    # what turns a thin answer into a retry instead of into a section the client
    # can see is short. Retries cost about four seconds now, so the floor is
    # affordable in a way it was not when a specialist took seventy.
    items: list[SpecialistItemDraft] = Field(min_length=3)


@lru_cache(maxsize=16)
def items_envelope(
    min_items: int, max_items: int, item: type[BaseModel] = SpecialistItemDraft
) -> type[BaseModel]:
    """The envelope model for one priority band.

    Built per band rather than validated afterwards so the bounds reach the
    provider: `_schema_for` turns this into the strict JSON schema the decoder
    enforces, which means a muted specialist is *prevented* from returning five
    items rather than having two of them trimmed off after we paid for them.

    Cached because `_schema_for` keys its own cache on the type object -- a
    fresh class per call would rebuild the schema on every analysis and never
    hit either cache.
    """
    return create_model(
        f"SpecialistItems{min_items}To{max_items}",
        items=(list[item], Field(min_length=min_items, max_length=max_items)),
    )


# Keys a model plausibly uses for the items array when it ignores the envelope.
_ITEMS_ALIASES = ("items", "findings", "observations", "recommendations", "results")


def _coerce_items(payload: Any) -> Any:
    """Reshape near-miss specialist responses into the {"items": [...]} envelope.

    A reasoning model that narrates before answering returns things like
    {"analysis": "We need to ..."} or a bare top-level array. Both carry the
    content we asked for in a shape pydantic rejects. Repairing the envelope
    here costs nothing and avoids burning a retry -- and a burnt retry is how
    the creative_vm specialist dropped out of a real run entirely.
    """
    if isinstance(payload, list):
        return {"items": payload}
    if not isinstance(payload, dict):
        return payload
    if isinstance(payload.get("items"), list):
        return payload

    for alias in _ITEMS_ALIASES:
        if isinstance(payload.get(alias), list):
            return {"items": payload[alias]}

    # Last resort: exactly one list-of-objects value, whatever it is called.
    lists = [
        value
        for value in payload.values()
        if isinstance(value, list) and value and all(isinstance(item, dict) for item in value)
    ]
    if len(lists) == 1:
        return {"items": lists[0]}
    return payload


def _top_level_keys(schema: type) -> str:
    """The schema's own field names, for the retry instruction.

    Derived rather than written out: an earlier version hardcoded the
    specialist's keys into this shared helper, so a synthesis retry told the
    model to return specialist output -- and it obliged, failing all three
    attempts on a schema it had been instructed to violate.
    """
    fields = getattr(schema, "model_fields", None)
    if not fields:
        return "as described above"
    return ", ".join(f'"{name}"' for name in fields)


@dataclass
class CallOutcome:
    """What a validated call cost in total, not just on the attempt that worked.

    An earlier version returned only the successful `Completion`, so every retry
    a stage burned was invisible: its tokens and its cost vanished from the
    per-analysis figure reported to the client, and a stage that quietly cost
    three calls looked identical to one that cost a single call. Since a retry is
    a whole duplicate request, that is also where the latency hides.
    """

    completion: Completion | None
    attempts: int = 0
    cost_usd: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0

    def record(self, completion: Completion) -> None:
        self.completion = completion
        self.attempts += 1
        self.cost_usd += completion.cost_usd
        self.prompt_tokens += completion.prompt_tokens
        self.completion_tokens += completion.completion_tokens

    def telemetry(self, stage: str) -> dict[str, Any]:
        """The observability half of a node's return value."""
        model = self.completion.model if self.completion else "unknown"
        provider = self.completion.provider if self.completion else ""
        return {
            # "model via Provider" rather than the bare model id: one id is
            # served by many upstreams at wildly different speeds, so the
            # provider is the part that explains a slow run.
            "model_versions": {stage: f"{model} via {provider}" if provider else model},
            "stage_attempts": {stage: self.attempts},
            "cost_usd": self.cost_usd,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
        }


class SchemaCallFailed(OpenRouterError):
    """Validation failed on every attempt, carrying what those attempts cost."""

    def __init__(self, message: str, outcome: CallOutcome) -> None:
        super().__init__(message)
        self.outcome = outcome


def answer_budget(model: str, max_tokens: int) -> int:
    """max_tokens for a call, with room for the reasoning model's thinking.

    Hidden thinking counts against max_tokens. The caps in this module were set
    for the answer alone, so a model that thinks first needs headroom on top or
    its JSON is cut off partway (config.reasoning_token_headroom).
    """
    settings = get_settings()
    if model in {settings.reasoning_model, settings.planner_model}:
        return max_tokens + settings.reasoning_token_headroom
    return max_tokens


def _reasoning_for(effort: str) -> dict[str, Any] | None:
    """Translate the configured effort into OpenRouter's reasoning parameter.

    An empty setting means "leave the model at its own default", which is not
    the same as low -- so it sends nothing rather than a value.
    """
    return {"effort": effort} if effort else None


@lru_cache(maxsize=8)
def _schema_for(schema: type) -> dict[str, Any] | None:
    """The strict structured-output schema for a pydantic model, built once.

    Returns None when strict schemas are switched off, which falls the caller
    back to asking for a JSON object and validating afterwards.
    """
    if not get_settings().use_strict_schemas:
        return None
    return strict_schema(schema.model_json_schema())


async def _call_json(
    client: OpenRouterClient,
    *,
    model: str,
    messages: list[dict[str, Any]],
    schema: type,
    max_tokens: int = 2500,
    attempts: int = 3,
    coerce: Callable[[Any], Any] | None = None,
    retry_reminder: str = "",
    reasoning: dict[str, Any] | None = None,
    strict: bool = True,
    wire: type | None = None,
    hedge_after: float | None = None,
) -> tuple[Any, CallOutcome]:
    """Call the model and validate the response, retrying on bad shape.

    `coerce` gets a chance to repair a near-miss payload before validation, so
    a recoverable shape error does not consume an attempt.

    `wire` is the schema to ask for when it is not the one to validate with: calls
    that share a stored prompt must ask for the same answer format (graph/nodes/team).

    With strict schemas enabled the provider's decoder guarantees the shape and
    the retry loop should never run. It stays because the guarantee covers
    structure, not semantics: pydantic still enforces the bounds and the
    `Observed only` rule that strict mode cannot express.
    """
    last_error: Exception | None = None
    base_messages = messages
    outcome = CallOutcome(completion=None)
    asked = wire or schema
    json_schema = _schema_for(asked) if strict else None

    for attempt in range(attempts):
        completion = await client.complete(
            model=model,
            messages=messages,
            max_tokens=answer_budget(model, max_tokens),
            json_object=True,
            json_schema=json_schema,
            schema_name=asked.__name__.lower(),
            reasoning=reasoning,
            # A retry at the same temperature tends to reproduce the same
            # malformed output, so nudge it up.
            temperature=0.2 if attempt == 0 else 0.5,
            **({"hedge_after": hedge_after} if hedge_after else {}),
        )
        outcome.record(completion)
        try:
            payload = completion.as_json()
            if coerce is not None:
                payload = coerce(payload)
            return schema.model_validate(payload), outcome
        except (ValidationError, OpenRouterError) as exc:
            last_error = exc
            logger.warning("schema validation failed on attempt %d: %s", attempt + 1, exc)
            # Rebuild from the original messages rather than appending each
            # failure. Feeding a reasoning model its own narration back is what
            # makes it narrate again, and the transcript grows every round.
            messages = base_messages + [
                {"role": "assistant", "content": completion.text[:600]},
                {
                    "role": "user",
                    "content": (
                        f"That response did not match the required schema: "
                        f"{str(exc)[:400]}. Respond with a single JSON object and "
                        f"nothing else -- no prose, no explanation, no reasoning. "
                        f"Its top-level keys must be exactly: "
                        f"{_top_level_keys(asked)}." + retry_reminder
                    ),
                },
            ]

    raise SchemaCallFailed(
        f"model failed schema validation after {attempts} attempts: {last_error}", outcome
    )


def _salvage_items(outcome: CallOutcome | None, max_items: int = 5) -> list[SpecialistItem]:
    """Recover whatever valid items the last failed attempt did contain.

    The envelope demands a floor of items, so a specialist that can only find
    one below it fails validation on every attempt and would otherwise be
    dropped entirely. Two grounded findings are worth more to the reader than a
    missing perspective, and far more than a retry loop that ends in nothing --
    so the floor drives a retry, and this is what happens when the retry does
    not help.

    The cap follows the band rather than a fixed five: an over-long response
    from a muted specialist is trimmed to what the user actually asked for.
    """
    if outcome is None or outcome.completion is None:
        return []
    try:
        payload = _coerce_items(outcome.completion.as_json())
    except OpenRouterError:
        return []
    entries = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(entries, list):
        return []

    salvaged: list[SpecialistItem] = []
    for entry in entries:
        try:
            salvaged.append(SpecialistItem.model_validate(entry))
        except ValidationError:
            continue
    return salvaged[:max_items]


def _permitted_rule_ids(chunks: list[RetrievedChunk]) -> set[str]:
    """Every rule ID actually present in what was retrieved for this perspective."""
    return {rule_id for chunk in chunks for rule_id in chunk.rule_ids}


def _enforce_citations(items: list[SpecialistItem], permitted: set[str], label: str) -> None:
    """Drop cited rule IDs that are not in the retrieved evidence.

    Left unchecked the model invents citations that look exactly like the real
    scheme -- a run against a real photo produced V20-10.1, V16-19.3, V16-12.1
    and V19-18.1, none of which exist anywhere in the corpus. A fabricated
    citation is worse than no citation: it reads as authoritative and cannot be
    checked by the person reading the report. Only IDs the retrieval layer
    actually returned may be shown, so a claim can always be traced back to a
    real chunk of the client's own standards.
    """
    for item in items:
        kept = [rule_id for rule_id in item.supporting_rule_ids if rule_id in permitted]
        dropped = [rule_id for rule_id in item.supporting_rule_ids if rule_id not in permitted]
        if dropped:
            logger.warning("%s cited rule ids not in retrieved evidence: %s", label, dropped)
        item.supporting_rule_ids = kept


def _render_knowledge(chunks: list[RetrievedChunk]) -> tuple[str, list[RetrievedChunk]]:
    """Format retrieved chunks for a prompt, cheapest-to-drop last.

    Chunks arrive authority-first, so truncating from the end drops illustrative
    material before canonical -- the opposite order would silently discard the
    client's own standards when a bundle runs long.

    Returns the rendered text and the chunks that actually fit. Callers need the
    second value: a rule whose text was truncated away cannot honestly be cited,
    so the permitted-citation set has to follow what the model was shown rather
    than everything retrieval returned.
    """
    if not chunks:
        return "(no knowledge base excerpts were retrieved for this perspective)", []

    # Within an authority tier, a chunk carrying rule ids goes first. Doc 29 §13
    # is explicit that the governing rule matters more than the closest match,
    # and a chunk with no rule id cannot be cited at all -- so when space is
    # short, the citable one earns the room. Authority order itself is never
    # reordered; illustrative material must not overtake canonical.
    order = {"canonical": 0, "guidance": 1, "illustrative": 2, "historical": 3}
    ranked = sorted(
        enumerate(chunks),
        key=lambda pair: (
            order.get(pair[1].authority, 9),
            0 if pair[1].rule_ids else 1,
            pair[0],  # keep retrieval's ranking as the final tiebreak
        ),
    )

    rendered: list[str] = []
    used: list[RetrievedChunk] = []
    budget = MAX_KNOWLEDGE_CHARS
    for _, chunk in ranked:
        rules = f" [rules: {', '.join(chunk.rule_ids)}]" if chunk.rule_ids else ""
        block = f"--- {chunk.citation} ({chunk.authority}){rules}\n{chunk.content}"
        # Skip rather than stop: one oversized chunk should not shut out every
        # smaller one behind it.
        if len(block) > budget:
            continue
        rendered.append(block)
        used.append(chunk)
        budget -= len(block)
    return "\n\n".join(rendered), used


# ---------------------------------------------------------------------------


async def extract_evidence(state: AnalysisState, client: OpenRouterClient) -> dict:
    """Stage 1: one vision call producing the Document 25 shaped scene record."""
    settings = get_settings()
    started = time.monotonic()

    context = prompts.format_context(
        state.get("display_type"),
        state.get("campaign_objective"),
        state.get("hero_product"),
        state.get("brand_context"),
    )

    encoded = base64.b64encode(state["image_bytes"]).decode("ascii")
    mime_type = state.get("mime_type", "image/jpeg")
    messages = [
        {"role": "system", "content": prompts.EVIDENCE_SYSTEM},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": prompts.EVIDENCE_USER.format(context=context)},
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{mime_type};base64,{encoded}"},
                },
            ],
        },
    ]

    # Evidence goes through the same retrying validator as the specialists.
    # It cannot degrade -- there is nothing for the specialists to reason over
    # without it -- so a single malformed or truncated response must not be
    # fatal. The budget is deliberately generous: too low truncates the JSON
    # mid-object, which fails validation for a reason no retry can fix.
    try:
        evidence, outcome = await _call_json(
            client,
            model=settings.vision_model,
            messages=messages,
            schema=VisualEvidence,
            max_tokens=2600,
            # Default thinking took 12-17s of a 43-60s review on gpt-6.2-sol. The
            # fallback review is left exactly as it was.
            reasoning=(
                _reasoning_for(settings.evidence_reasoning_effort)
                if state.get("multimodal") else None
            ),
            hedge_after=settings.review_hedge_seconds if state.get("multimodal") else None,
        )
    except (ValidationError, OpenRouterError) as exc:
        raise OpenRouterError(f"evidence extraction failed: {exc}") from exc

    # Quality flags from validation belong with the model's own observations, so
    # the synthesiser sees the full picture when deciding on an uncertainty note.
    evidence.image_quality_notes = list(
        dict.fromkeys([*state.get("quality_flags", []), *evidence.image_quality_notes])
    )

    return {
        "evidence": evidence,
        "stage_timings_ms": {"evidence": int((time.monotonic() - started) * 1000)},
        **outcome.telemetry("vision"),
    }


class PlannedIssue(BaseModel):
    issue: str = Field(description="One short sentence: the thing in the display and its problem")
    owner: Perspective


class IssuePlan(BaseModel):
    issues: list[PlannedIssue]


def _issue_counts(state: AnalysisState) -> dict[Perspective, int]:
    """How many issues each specialist should be given: its band's floor.

    The floor, not the ceiling. Asking for the ceiling (four each on a balanced
    mix) was measured to leave room for a dropped point, but twelve issues from
    one photo overlap more than nine: more points were dropped, not fewer, and
    two reviews in ten went over the 60s target.
    """
    weights = state.get("priorities") or balanced_weights()
    return {p: band_for(weights.get(p.value, 0)).min_items for p in Perspective}


async def plan_issues(state: AnalysisState, client: OpenRouterClient) -> dict:
    """Stage 2b: divide the display's issues between the specialists.

    Runs alongside retrieval, since both need only the evidence. Its output is
    advisory in one direction only: a failure here leaves `assignments` empty and
    the specialists run exactly as they did before the planner existed, with
    reconcile catching what they repeat. A plan is never allowed to fail an
    analysis.

    In a multimodal review it runs after the search instead, and holds the photo
    against the reference pages before choosing (see `_plan_from_pages`).
    """
    if state.get("multimodal"):
        return await _plan_from_pages(state, client)
    settings = get_settings()
    started = time.monotonic()
    counts = _issue_counts(state)
    context = prompts.format_context(
        state.get("display_type"),
        state.get("campaign_objective"),
        state.get("hero_product"),
        state.get("brand_context"),
    )
    messages = [
        {"role": "system", "content": prompts.PLANNER_SYSTEM},
        {
            "role": "user",
            "content": prompts.PLANNER_USER.format(
                evidence=state["evidence"].model_dump_json(indent=2),
                context=context,
                **{p.value: n for p, n in counts.items()},
            ),
        },
    ]
    timing = lambda: {"planner": int((time.monotonic() - started) * 1000)}  # noqa: E731
    try:
        plan, outcome = await asyncio.wait_for(
            _call_json(
                client,
                model=settings.planner_model or settings.reasoning_model,
                messages=messages,
                schema=IssuePlan,
                max_tokens=2000,
                attempts=2,
                reasoning=_reasoning_for(settings.planner_reasoning_effort),
            ),
            timeout=settings.planner_timeout_seconds,
        )
    except Exception as exc:  # noqa: BLE001 - the unassigned path is the fallback
        reason = "timed out" if isinstance(exc, TimeoutError) else str(exc)[:200]
        logger.warning("issue planner unavailable (%s); specialists run unassigned", reason)
        spent = getattr(exc, "outcome", None)
        return {
            "assignments": {},
            "errors": ["issue planner unavailable; specialists ran unassigned"],
            "stage_timings_ms": timing(),
            **(spent.telemetry("planner") if spent else {}),
        }

    assignments: dict[str, list[str]] = {p.value: [] for p in Perspective}
    seen: set[str] = set()
    for planned in plan.issues:
        text = planned.issue.strip()
        if text and text.lower() not in seen:
            seen.add(text.lower())
            assignments[planned.owner.value].append(text)
    logger.info(
        "planned issues: %s",
        ", ".join(f"{k}={len(v)}" for k, v in assignments.items()),
    )
    return {"assignments": assignments, "stage_timings_ms": timing(), **outcome.telemetry("planner")}


# How many oddities the plan must deal with. With no limit the planner confirmed 8 to 12
# of them, which left no room for what matters more: the main product, prices, signs.
MAX_FAULTS = 3


def _add_forgotten(
    planned: dict[str, list[tuple[str, set[int]]]], faults: set[int], stands_out: list[str]
) -> list[str]:
    """Give every fault the planner confirmed a place in its plan.

    It can call a line a fault and then not write it up. Such a line takes the place of
    the last issue that is about no confirmed fault, from the section with the most of
    those. Returns the lines added.
    """
    covered = {n for points in planned.values() for _, lines in points for n in lines}
    added = []
    for number in sorted(faults - covered):
        spare = {
            name: [i for i, (_, lines) in enumerate(points) if not lines & faults]
            for name, points in planned.items()
        }
        section = max(spare, key=lambda name: len(spare[name]))
        if spare[section]:
            planned[section].pop(spare[section][-1])
        planned[section].insert(0, (stands_out[number - 1], {number}))
        added.append(stands_out[number - 1])
    return added


async def _plan_from_pages(state: AnalysisState, client: OpenRouterClient) -> dict:
    """The multimodal planner: check the display against each page, then choose.

    Also writes the prompt's shared part to OpenAI's store, which the specialists
    read back. Like the plan above, it may fail without failing the review.
    """
    settings = get_settings()
    started = time.monotonic()
    weights = state.get("priorities") or balanced_weights()
    messages = team.planner_messages(
        state, full_photo_url(state), _context(state),
        # One to spare for each: see run_specialist.
        counts={p: n + 1 for p, n in _issue_counts(state).items()}, lead=lead_perspective(weights),
    )
    timing = lambda: {"planner": int((time.monotonic() - started) * 1000)}  # noqa: E731
    try:
        plan, outcome = await asyncio.wait_for(
            _call_json(
                client,
                model=settings.planner_model or settings.reasoning_model,
                messages=messages,
                schema=team.answer_format(state),
                max_tokens=3500,
                attempts=2,
                hedge_after=settings.review_hedge_seconds,
                reasoning=_reasoning_for(settings.planner_reasoning_effort),
            ),
            timeout=settings.page_planner_timeout_seconds,
        )
    except Exception as exc:  # noqa: BLE001 - the unassigned path is the fallback
        reason = "timed out" if isinstance(exc, TimeoutError) else str(exc)[:200]
        logger.warning("issue planner unavailable (%s); specialists run unassigned", reason)
        spent = getattr(exc, "outcome", None)
        return {
            "assignments": {},
            "errors": ["issue planner unavailable; specialists ran unassigned"],
            "stage_timings_ms": timing(),
            **(spent.telemetry("planner") if spent else {}),
        }

    objects = state.get("objects") or []
    pages = team.pages_of(state)
    stands_out = (state.get("lookup") or {}).get("stands_out") or []
    planned: dict[str, list[tuple[str, set[int]]]] = {p.value: [] for p in Perspective}
    seen: set[str] = set()
    for point in plan.issues:
        text = point.issue.strip()
        if not text or text.lower() in seen:
            continue
        seen.add(text.lower())
        rated = [objects[n - 1]["status"] for n in point.objects if 1 <= n <= len(objects)]
        if rated and set(rated) == {"red"}:
            # Nothing it is about could be made out: that belongs in the note on what the
            # photo could not show, not in a finding.
            logger.info("dropped an issue about unrecognised objects only: %s", text)
            continue
        about = [f"PAGE {n}, {team.name_of(pages[n - 1])}" for n in point.pages if 1 <= n <= len(pages)]
        planned[point.owner.value].append(
            (f"{text} ({'; '.join(about)})" if about else text, set(point.lines))
        )
    # The votes decide what is a mistake; without them the planner does.
    voted = state.get("voted") if team.strict(state) else None
    confirmed = plan.faults[:MAX_FAULTS] if voted is None else voted
    faults = {n for n in confirmed if 1 <= n <= len(stands_out)}
    if forgotten := _add_forgotten(planned, faults, stands_out):
        logger.info("the plan had left out a fault it confirmed: %s", "; ".join(forgotten))
    assignments = {name: [text for text, _ in points] for name, points in planned.items()}
    checks = [
        {"source": team.name_of(pages[c.page - 1]), "seen": c.seen}
        for c in plan.checks if 1 <= c.page <= len(pages)
    ]
    logger.info(
        "planned issues: %s; pages broken: %d of %d",
        ", ".join(f"{k}={len(v)}" for k, v in assignments.items()), len(checks), len(pages),
    )
    return {
        "assignments": assignments,
        **({"mistakes": {
            name: [n for n, (_, lines) in enumerate(points, 1) if lines & faults]
            for name, points in planned.items()
        }} if team.strict(state) else {}),
        "faults": [stands_out[n - 1] for n in sorted(faults)],
        "first_look": plan.first_look,
        "strength": plan.strength,
        "checks": checks,
        "stage_timings_ms": timing(),
        **outcome.telemetry("planner"),
    }


def _assignment_directive(
    state: AnalysisState, perspective: Perspective, band: Band
) -> tuple[str, str, int, int] | None:
    """The depth directive, issue list and item bounds for an assigned specialist.

    None when there is no plan, which sends the specialist down the unassigned
    path. A specialist the planner under-served is asked to top itself up with
    points only it would see; one it over-served keeps up to its band's ceiling.
    """
    assignments = state.get("assignments") or {}
    if not any(assignments.values()):
        return None
    own = assignments.get(perspective.value, [])[: band.max_items]
    others = [
        f"- {issue}"
        for p in Perspective
        if p is not perspective
        for issue in assignments.get(p.value, [])
    ]
    # One point beyond the assigned issues where the band allows it, as a
    # reserve: the duplicate check can then take one point from a section and
    # leave it at its floor. Measured without it, most sections ended at two.
    count = min(max(len(own), band.min_items) + 1, band.max_items)
    count = max(count, len(own), band.min_items)
    extra_points = count - len(own)
    if extra_points <= 0:
        depth = f"Produce exactly {count} items, one for each of your issues below."
    else:
        depth = (
            f"Produce exactly {count} items: one for each of your {len(own)} issues "
            f"below, then {extra_points} more on "
            f"{'a point' if extra_points == 1 else 'points'} only your perspective "
            "would notice and none of the other specialists' issues touches."
        )
    depth += (
        " Padding with generic advice is not acceptable: where an issue is thinly "
        "supported, lower its confidence and say what is missing."
    )
    extra = prompts.ASSIGNED_ISSUES.format(
        own="\n".join(f"{n}. {issue}" for n, issue in enumerate(own, 1)) or "(none)",
        others="\n".join(others) or "(none)",
    )
    return depth, extra, count, count


def _band_and_ownership(state: AnalysisState, perspective: Perspective) -> tuple[Band, str]:
    """This specialist's depth band, and whether it leads the review.

    Weights are absent for anything started before the priority mix existed and
    for direct callers that do not care, so they fall back to balanced -- which
    resolves to the band carrying the pipeline's original wording verbatim.
    """
    weights = state.get("priorities") or balanced_weights()
    band = band_for(weights.get(perspective.value, 0))
    leads = lead_perspective(weights) is perspective
    return band, prompts.LEAD_PERSPECTIVE_RULE if leads else ""


def agent_image_url(image_bytes: bytes, max_px: int) -> str | None:
    """The photo as a data URL for the specialists, or None if it cannot be read.

    A smaller copy than the vision step gets: the same photo goes to three or
    more specialist calls per review, and the full upload would multiply the
    image tokens and the upload time by that many. Cached, so the three
    parallel specialists share one encode.
    """
    return _agent_image_url(image_bytes, max_px)


@lru_cache(maxsize=4)
def _agent_image_url(image_bytes: bytes, max_px: int) -> str | None:
    try:
        image = Image.open(io.BytesIO(image_bytes))
        image = ImageOps.exif_transpose(image)
        image.thumbnail((max_px, max_px))
        if image.mode != "RGB":
            image = image.convert("RGB")
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=80)
    except Exception as exc:  # noqa: BLE001 - a bad photo costs the photo, not the review
        logger.warning("could not prepare the photo for the specialists: %s", exc)
        return None
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def full_photo_url(state: AnalysisState) -> str | None:
    """The photo as uploaded (at most 1,600 px), for the multimodal review.

    It is sent once and read back from OpenAI's store after that, so the smaller copy
    the old specialists get would save little, and small price tickets are lost in it.
    """
    if not state.get("image_bytes") or not get_settings().specialists_see_image:
        return None
    encoded = base64.b64encode(state["image_bytes"]).decode("ascii")
    return f"data:{state.get('mime_type') or 'image/jpeg'};base64,{encoded}"


def _context(state: AnalysisState) -> str:
    return prompts.format_context(
        state.get("display_type"),
        state.get("campaign_objective"),
        state.get("hero_product"),
        state.get("brand_context"),
    )


def _guidance(state: AnalysisState, perspective: Perspective) -> str:
    lines = (state.get("guidance") or {}).get(perspective.value) or []
    return prompts.GUIDANCE.format(lines="\n".join(f"- {line}" for line in lines)) if lines else ""


def _wire(state: AnalysisState) -> type | None:
    """The one answer format a multimodal review asks for, or None for the old way."""
    return team.answer_format(state)


def _at_most(limit: int) -> Callable[[Any], Any]:
    """Unwrap a specialist's items and drop any beyond its issues, rather than retry."""

    def coerce(payload: Any) -> Any:
        payload = _coerce_items(payload)
        if isinstance(payload, dict) and isinstance(payload.get("items"), list):
            return {"items": payload["items"][:limit]}
        return payload

    return coerce


def _specialist_prompt(
    state: AnalysisState,
    perspective: Perspective,
    *,
    depth: str | None = None,
    extra: str = "",
) -> tuple[list[dict[str, Any]], set[str], str, Band]:
    """Build one specialist's messages; shared by the first pass and backfill.

    Returns the messages, the rule ids it may cite, the citation rule (which has
    to travel with any retry), and its depth band. A backfill call overrides the
    depth directive with an exact count and appends its exclusion list as
    `extra`, so it reasons over precisely the evidence and knowledge the first
    pass saw and differs only in what it is told not to repeat.
    """
    band, ownership = _band_and_ownership(state, perspective)
    if state.get("multimodal"):
        messages, permitted, rule = team.specialist_messages(
            state, full_photo_url(state), _context(state), perspective,
            band=band.name, count=depth or f"Write {band.min_items} items.",
            issues=extra, guidance=_guidance(state, perspective),
        )
        return messages, permitted, rule, band
    chunks = (state.get("retrieved") or {}).get(perspective.value, [])
    context = prompts.format_context(
        state.get("display_type"),
        state.get("campaign_objective"),
        state.get("hero_product"),
        state.get("brand_context"),
    )

    # Naming the legal identifiers inline is the cheap half of the citation
    # guard; _enforce_citations below is the half that actually holds.
    #
    # Permitted ids come from the chunks that survived truncation, not from
    # everything retrieved -- offering an id whose rule text was cut leaves the
    # model citing something it cannot see.
    knowledge, shown = _render_knowledge(chunks)
    permitted = _permitted_rule_ids(shown)
    if permitted:
        # Phrased as an expectation, not just a prohibition. An earlier version
        # ended on "if no listed rule supports a point, return an empty array"
        # and the model took that exit every time, trading fabricated citations
        # for no citations at all.
        citation_rule = (
            "CITATIONS: cite the rule identifiers that support your points. "
            "Valid identifiers, copied exactly: " + ", ".join(sorted(permitted))
            + ". Most points should carry at least one. Never invent an "
            "identifier, never reformat one, and never cite a document id such "
            "as VMLAB-KB-14A.3 -- only the rule ids listed above are valid."
        )
    else:
        citation_rule = (
            "CITATIONS: no rule identifiers were retrieved for this perspective, "
            "so supporting_rule_ids must be an empty array on every item."
        )

    lines = (state.get("guidance") or {}).get(perspective.value) or []
    guidance = (
        prompts.GUIDANCE.format(lines="\n".join(f"- {line}" for line in lines)) if lines else ""
    )

    settings = get_settings()
    photo = (
        agent_image_url(state["image_bytes"], settings.agent_image_max_px)
        if settings.specialists_see_image and state.get("image_bytes")
        else None
    )

    text = (
        prompts.SPECIALIST_USER.format(
            evidence=state["evidence"].model_dump_json(indent=2),
            knowledge=knowledge,
            context=context,
        )
        + "\n\n"
        + citation_rule
        + (f"\n\n{prompts.PHOTO_ATTACHED}" if photo else "")
        + (f"\n\n{guidance}" if guidance else "")
        + (f"\n\n{extra}" if extra else "")
    )
    content: str | list[dict[str, Any]] = (
        [{"type": "text", "text": text}, {"type": "image_url", "image_url": {"url": photo}}]
        if photo
        else text
    )

    messages = [
        {
            "role": "system",
            "content": prompts.SPECIALIST_SYSTEM.format(
                brief=prompts.SPECIALIST_BRIEFS[perspective],
                depth=depth or band.depth,
                ownership=ownership,
            ),
        },
        {"role": "user", "content": content},
    ]
    return messages, permitted, citation_rule, band


async def run_specialist(
    state: AnalysisState, client: OpenRouterClient, perspective: Perspective
) -> dict:
    """Stage 3: one specialist perspective over shared evidence and its own domain."""
    settings = get_settings()
    started = time.monotonic()
    band, _ = _band_and_ownership(state, perspective)
    multimodal = bool(state.get("multimodal"))
    assigned = None if multimodal else _assignment_directive(state, perspective, band)
    if multimodal:
        # The planner gives one issue more than the section needs, so that a second look
        # at the photo can leave out the weakest. A point it did not list is weaker still.
        given, extra = team.issue_lists(state, perspective, band.max_items + 1)
        wanted = band.min_items
        min_items, max_items = 1, max(given, wanted)
        if given > wanted:
            max_items = min(given, band.max_items)
            depth = (
                f"Your list holds {given} issues. Write {wanted} items, for the {wanted} whose "
                "change would do most for this display, and leave out the one that matters "
                "least or that the photograph does not clearly show. Never leave out something "
                "missing, damaged, unsafe or plainly out of place, however small the item. Only "
                "when all of them matter, write them all."
            )
        elif given:
            depth = (
                f"Write exactly {given} {'item' if given == 1 else 'items'}, one for each of "
                "your issues below, in the same order."
            )
        else:
            depth = f"Write {wanted} items, each on a different problem that your section owns."
        messages, permitted, citation_rule, band = _specialist_prompt(
            state, perspective, depth=depth, extra=extra
        )
    elif assigned is None:
        messages, permitted, citation_rule, band = _specialist_prompt(state, perspective)
        min_items, max_items = band.min_items, band.max_items
    else:
        depth, extra, min_items, max_items = assigned
        messages, permitted, citation_rule, band = _specialist_prompt(
            state, perspective, depth=depth, extra=extra
        )

    try:
        parsed, outcome = await _call_json(
            client,
            model=settings.reasoning_model,
            messages=messages,
            schema=items_envelope(min_items, max_items, *([team.StrictItem] if team.strict(state) else [])),
            coerce=_at_most(max_items) if multimodal else _coerce_items,
            wire=_wire(state),
            hedge_after=settings.review_hedge_seconds if multimodal else None,
            reasoning=_reasoning_for(settings.reasoning_effort),
            # The retry message becomes the last thing the model reads, so the
            # citation rule has to travel with it or a retried specialist
            # silently returns no citations at all.
            retry_reminder=" " + citation_rule,
        )
    except OpenRouterError as exc:
        logger.error("specialist %s failed: %s", perspective.value, exc)
        # A failed specialist still spent whatever its attempts cost. Reporting
        # zero there would understate the analysis by up to three calls.
        spent = getattr(exc, "outcome", None)
        timing = {perspective.value: int((time.monotonic() - started) * 1000)}
        telemetry = spent.telemetry(perspective.value) if spent else {}

        # Short of the three-item floor is not the same failure as unusable
        # output. Keep what was grounded and record that it came up short.
        salvaged = _salvage_items(spent, band.max_items)
        if salvaged:
            _enforce_citations(salvaged, permitted, perspective.value)
            return {
                "findings": [SpecialistFinding(perspective=perspective, items=salvaged)],
                "errors": [
                    f"{perspective.value} returned only {len(salvaged)} "
                    f"{'item' if len(salvaged) == 1 else 'items'} against a floor of "
                    f"{min_items}"
                ],
                "stage_timings_ms": timing,
                **telemetry,
            }

        # Degrade: two perspectives plus an honest note beats no result at all.
        return {
            "errors": [f"{perspective.value} specialist did not complete: {exc}"],
            "stage_timings_ms": timing,
            **telemetry,
        }

    # Drafts are the model's shape; SpecialistItem is ours. The lift happens
    # here so nothing downstream has to know the difference.
    items = [SpecialistItem.model_validate(draft.model_dump()) for draft in parsed.items]
    if mistakes := set((state.get("mistakes") or {}).get(perspective.value) or []):
        for draft, item in zip(parsed.items, items, strict=True):
            item.mistake = draft.issue if draft.issue in mistakes else None
    _enforce_citations(items, permitted, perspective.value)
    finding = SpecialistFinding(perspective=perspective, items=items)
    return {
        "findings": [finding],
        "stage_timings_ms": {perspective.value: int((time.monotonic() - started) * 1000)},
        **outcome.telemetry(perspective.value),
    }


def missing_mistakes(state: AnalysisState) -> list[tuple[str, int]]:
    """Confirmed mistakes that no specialist wrote up, as (perspective, issue number)."""
    written = {
        (f.perspective.value, item.mistake) for f in state.get("findings") or [] for item in f.items
    }
    return [
        (name, n) for name, numbers in (state.get("mistakes") or {}).items() for n in numbers
        if (name, n) not in written
    ]


async def write_mistake(
    state: AnalysisState, client: OpenRouterClient, perspective: Perspective, number: int
) -> dict:
    """Write the finding for a confirmed mistake that its specialist left out.

    The same prompt as the specialist's, with that one issue in its list. Never fails a
    review: without it the review is what it would have been.
    """
    settings = get_settings()
    started = time.monotonic()
    name = f"mistake_{perspective.value}_{number}"
    issue = state["assignments"][perspective.value][number - 1]
    others = [
        f"- {other}" for p in Perspective for n, other in enumerate(state["assignments"].get(p.value) or [], 1)
        if (p, n) != (perspective, number)
    ]
    messages, permitted, citation_rule, _ = _specialist_prompt(
        state, perspective, depth="Write exactly 1 item, for the one issue below.",
        extra=prompts.TEAM_ASSIGNED.format(
            own=f"1. {issue} (CONFIRMED MISTAKE: always write this one)", others="\n".join(others) or "(none)"
        ),
    )
    try:
        parsed, outcome = await _call_json(
            client,
            model=settings.reasoning_model,
            messages=messages,
            schema=items_envelope(1, 1, team.StrictItem),
            coerce=_at_most(1),
            wire=_wire(state),
            attempts=2,
            hedge_after=settings.review_hedge_seconds,
            reasoning=_reasoning_for(settings.reasoning_effort),
            retry_reminder=" " + citation_rule,
        )
    except Exception as exc:  # noqa: BLE001 - the review stands without it
        logger.warning("could not write up a confirmed mistake: %s", exc or type(exc).__name__)
        spent = getattr(exc, "outcome", None)
        return {
            "errors": [f"a confirmed mistake was left out of {perspective.value}"],
            "stage_timings_ms": {name: int((time.monotonic() - started) * 1000)},
            **(spent.telemetry(name) if spent else {}),
        }
    items = [SpecialistItem.model_validate(draft.model_dump()) for draft in parsed.items]
    items[0].mistake = number
    _enforce_citations(items, permitted, name)
    return {
        "late": [SpecialistFinding(perspective=perspective, items=items)],
        "stage_timings_ms": {name: int((time.monotonic() - started) * 1000)},
        **outcome.telemetry(name),
    }


def _with_late(
    findings: list[SpecialistFinding], late: list[SpecialistFinding]
) -> list[SpecialistFinding]:
    """The review with the late findings, each first in its section: they are the plainest."""
    merged = {f.perspective: list(f.items) for f in findings}
    for finding in late:
        merged[finding.perspective] = [*finding.items, *merged.get(finding.perspective, [])]
    return [SpecialistFinding(perspective=p, items=items) for p, items in merged.items()]


async def generate_replacements(
    state: AnalysisState,
    client: OpenRouterClient,
    perspective: Perspective,
    *,
    count: int,
    exclude: list[tuple[Perspective, SpecialistItem]],
) -> tuple[list[SpecialistItem], CallOutcome | None]:
    """New findings for a perspective that lost items to duplicates.

    Called by the reconcile stage, never by the graph directly. The specialist
    sees everything already in the review -- the other perspectives' points and
    its own -- and is told to repeat none of it, in any wording. It is allowed to
    return fewer than asked: a display that genuinely affords only two distinct
    points from this perspective should produce two, not a third that restates
    something already said.

    Citations are enforced exactly as on the first pass.
    """
    settings = get_settings()
    labels = {
        Perspective.CREATIVE_VM: "Creative / VM",
        Perspective.RETAIL_PSYCHOLOGY: "Retail Psychology",
        Perspective.COMMERCIAL: "Commercial",
    }
    covered = "\n".join(
        f"- [{labels[owner]}] {item.observation} -> {item.recommendation}"
        for owner, item in exclude
    )
    extra = (
        "ALREADY IN THIS REVIEW -- DO NOT REPEAT\n"
        "Every point below is already being shown to the reader, by you or by one "
        "of the other two specialists. Do not make any of them again, in any "
        "wording, and do not make a point whose recommendation would largely "
        "accomplish one of them.\n"
        f"{covered}\n\n"
        f"Report up to {count} new point(s) that only your perspective can see. "
        "If the display genuinely affords fewer distinct points, return fewer "
        "rather than restating one of the above."
    )
    depth = (
        f"Produce between 1 and {count} items, each one new. Lower the confidence "
        "on a weaker item and say what is missing."
    )
    messages, permitted, citation_rule, _ = _specialist_prompt(
        state, perspective, depth=depth, extra=extra
    )
    parsed, outcome = await _call_json(
        client,
        model=settings.reasoning_model,
        messages=messages,
        schema=items_envelope(1, count),
        coerce=_coerce_items,
        wire=_wire(state),
        reasoning=_reasoning_for(settings.reasoning_effort),
        retry_reminder=" " + citation_rule,
    )
    items = [SpecialistItem.model_validate(draft.model_dump()) for draft in parsed.items][:count]
    _enforce_citations(items, permitted, f"{perspective.value} backfill")
    return items, outcome


async def revise_section(
    state: AnalysisState,
    client: OpenRouterClient,
    perspective: Perspective,
    *,
    current: list[SpecialistItem],
    feedback: list[str],
    others: list[str],
) -> tuple[list[SpecialistItem], CallOutcome]:
    """One specialist's review of an analysis, revised after approved feedback.

    Called by `vmlab.feedback.revise`, never by the graph. The specialist sees
    exactly what its first pass saw -- the same evidence and the same knowledge
    chunks, recorded when the analysis was saved -- plus its current findings,
    the feedback, and the other two sections as off limits, so a revision cannot
    start repeating another agent.

    The item count may move within the band: feedback that a point was wrong
    can remove it, and feedback that something was missed can add one.
    """
    settings = get_settings()
    band, _ = _band_and_ownership(state, perspective)
    low = max(1, min(band.min_items, len(current)))
    high = max(band.max_items, low)
    extra = prompts.REVISION.format(
        current="\n".join(
            f"{n}. {item.observation} -> {item.recommendation} ({item.reason})"
            for n, item in enumerate(current, 1)
        ),
        feedback="\n".join(f"- {line}" for line in feedback),
        others="\n".join(f"- {line}" for line in others) or "(none)",
    )
    depth = (
        f"Produce between {low} and {high} items. Lower the confidence on a weaker "
        "item and say what is missing, rather than padding with generic advice."
    )
    messages, permitted, citation_rule, _ = _specialist_prompt(
        state, perspective, depth=depth, extra=extra
    )
    parsed, outcome = await _call_json(
        client,
        model=settings.reasoning_model,
        messages=messages,
        schema=items_envelope(low, high),
        coerce=_coerce_items,
        wire=_wire(state),
        reasoning=_reasoning_for(settings.reasoning_effort),
        retry_reminder=" " + citation_rule,
    )
    items = [SpecialistItem.model_validate(draft.model_dump()) for draft in parsed.items]
    _enforce_citations(items, permitted, f"{perspective.value} revision")
    return items, outcome


def _finding_lines(findings: list[SpecialistFinding]) -> str:
    """The findings as short text: what their JSON says, in fewer tokens.

    Numbered straight through, so the synthesis can point at one (see `_after_check`).
    """
    out, number = [], 0
    for finding in findings:
        out.append(f"## {finding.perspective.value}")
        for item in finding.items:
            number += 1
            sources = ", ".join(item.supporting_rule_ids) or "none"
            also = ", ".join(p.value for p in item.also_raised_by)
            marked = " (CONFIRMED MISTAKE)" if item.mistake else ""
            out.append(
                f"{number}.{marked} {item.observation}\n   Change: {item.recommendation}\n"
                f"   Why: {item.reason}\n   severity {item.severity.value}, confidence "
                f"{item.confidence:.2f}, supporting_rule_ids: {sources}"
                + (f", also raised by {also}" if also else "")
            )
    return "\n".join(out)


def _after_check(
    findings: list[SpecialistFinding], checked: list[CheckedPoint]
) -> list[SpecialistFinding]:
    """The findings after the closing check, by their number in `_finding_lines`.

    A section keeps its last two whatever the check says: the check can be wrong too,
    and a section with one point reads as a failure.

    With KNOWLEDGE_STRICT_PLAN a rewrite that does not end the problem counts as none, and
    its finding goes last of all; a confirmed mistake goes only as wrong.
    """
    items = dict(enumerate((item for finding in findings for item in finding.items), 1))
    unsolved = {c.point for c in checked if c.verdict == "fix" and not getattr(c, "solves", True)}
    order = {"wrong": 0, "trivial": 1, "fix": 2}
    goes = sorted(
        (c for c in checked if (c.verdict != "fix" or c.point in unsolved) and not (
            c.verdict != "wrong" and c.point in items and items[c.point].mistake)),
        key=lambda c: order[c.verdict],
    )
    gone = [c.point for c in goes]  # wrong ones first, as a section may keep some of these
    better = {
        c.point: c.change.strip() for c in checked
        if c.verdict == "fix" and c.change.strip() and c.point not in unsolved
    }
    kept, number = [], 0
    for finding in findings:
        numbered = list(enumerate(finding.items, number + 1))
        number += len(finding.items)
        own = {n for n, _ in numbered}
        out = [n for n in gone if n in own][: max(0, len(finding.items) - 2)]
        kept.append(finding.model_copy(update={"items": [
            item.model_copy(update={"recommendation": better[n]}) if n in better else item
            for n, item in numbered if n not in out
        ]}))
    return kept


async def synthesise(state: AnalysisState, client: OpenRouterClient) -> dict:
    """Stage 4: merge the perspectives into the ranked top three (FR-10).

    In a multimodal review it sees the photo and first checks the findings against it: a
    wrong one goes, and a change that could not be carried out there is replaced. No
    earlier step sees all the findings beside the photo.
    """
    settings = get_settings()
    started = time.monotonic()

    # Prefer the reconciled set: a point the reconcile stage removed as a
    # duplicate must not come back here and be counted as two perspectives
    # agreeing. `findings` is the fallback for a reconcile that degraded.
    findings = state.get("reconciled") or state.get("findings", [])
    if late := state.get("late"):
        findings = _with_late(findings, late)
    if not findings:
        raise OpenRouterError("no specialist findings to synthesise")

    rendered = "\n\n".join(
        f"### {finding.perspective.value}\n{finding.model_dump_json(indent=2)}"
        for finding in findings
    )
    quality = state["evidence"].image_quality_notes or ["none"]

    messages = [
        {"role": "system", "content": prompts.SYNTHESIS_SYSTEM},
        {
            "role": "user",
            "content": prompts.SYNTHESIS_USER.format(
                findings=rendered, quality="; ".join(quality)
            ),
        },
    ]
    strict = team.strict(state)
    if multimodal := bool(state.get("multimodal")):
        photo = full_photo_url(state)
        content = [{"type": "image_url", "image_url": {"url": photo}}] if photo else []
        content.append({
            "type": "text",
            "text": prompts.TEAM_SYNTHESIS_USER.format(
                findings=_finding_lines(findings),
                strength=state.get("strength") or "(none given)",
                unclear=team.unclear_lines(state.get("objects") or []),
                quality="; ".join(quality),
            ),
        })
        messages = [
            {"role": "system", "content": prompts.TEAM_SYNTHESIS_STRICT if strict
             else prompts.TEAM_SYNTHESIS_SYSTEM},
            {"role": "user", "content": content},
        ]

    parsed, outcome = await _call_json(
        client,
        model=settings.reasoning_model,
        messages=messages,
        schema=(StrictCheckedSynthesis if strict else CheckedSynthesis) if multimodal else Synthesis,
        hedge_after=settings.review_hedge_seconds if multimodal else None,
        max_tokens=3000,
        reasoning=_reasoning_for(settings.reasoning_effort),
    )
    checked: dict[str, Any] = {}
    if multimodal:
        corrections = parsed.checked
        parsed = Synthesis(
            overall_summary=parsed.overall_summary, actions=parsed.actions,
            uncertainty_note=parsed.uncertainty_note or None,
        )
        findings = _after_check(findings, corrections)
        checked = {"reconciled": findings, "corrections": [c.model_dump() for c in corrections]}
        if corrections:
            logger.info(
                "checked against the photo: %s",
                "; ".join(f"{c.point} {c.verdict}: {c.why}" for c in corrections),
            )

    # Synthesis may only carry citations forward, never introduce new ones: the
    # specialists' ids are already filtered against retrieved evidence, so
    # anything outside that union was invented at this stage.
    carried = {
        rule_id
        for finding in findings
        for item in finding.items
        for rule_id in item.supporting_rule_ids
    }
    for action in parsed.actions:
        dropped = [r for r in action.supporting_rule_ids if r not in carried]
        if dropped:
            logger.warning("synthesis cited rule ids no specialist supported: %s", dropped)
        action.supporting_rule_ids = [r for r in action.supporting_rule_ids if r in carried]

    # If a specialist dropped out, disclose it here rather than letting the
    # result read as a complete three-perspective analysis.
    missing = {p.value for p in Perspective} - {f.perspective.value for f in findings}
    if missing:
        note = f"This analysis is missing the {', '.join(sorted(missing))} perspective."
        parsed.uncertainty_note = f"{parsed.uncertainty_note} {note}".strip() if parsed.uncertainty_note else note

    return {
        "synthesis": parsed,
        **checked,
        "stage_timings_ms": {"synthesis": int((time.monotonic() - started) * 1000)},
        **outcome.telemetry("synthesis"),
    }

