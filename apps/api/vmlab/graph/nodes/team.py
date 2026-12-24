"""What the planner and the three specialists read in a multimodal review.

One opening is shared by all four calls: the photo, the record of it, the object list
and the reference pages with their pictures. It is marked with a single cache
breakpoint, so OpenAI stores it once, when the planner runs, and the three specialists
read it back at a twentieth of the price. Two things would break that, silently and
expensively: anything different before the breakpoint, and a different answer format.
Hence one `TeamAnswer` schema for both tasks, and everything that differs comes after.
With KNOWLEDGE_STRICT_PLAN both use `StrictTeamAnswer` instead.

Nothing here calls a model; `reasoning.py` does.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from vmlab.config import get_settings
from vmlab.graph import prompts
from vmlab.graph.schemas import Perspective, Severity, SpecialistItemDraft, VisualEvidence
from vmlab.graph.state import AnalysisState
from vmlab.models.openrouter import cache_breakpoint
from vmlab.retrieval.retriever import FAULT, RetrievedChunk

# Long enough for a whole page of the standards; the longest passages are handbook
# prose whose point comes early.
PAGE_CHARS = 2400
PASSAGE_CHARS = 1800

_SOURCE = {
    "canonical": "the retailer's own standard",
    "guidance": "published guide or study",
    "illustrative": "handbook",
    "historical": "older material",
}


class BrokenPage(BaseModel):
    page: int = Field(description="The reference page's number")
    seen: str = Field(description="What in the photograph shows it, and where. At most 12 words")


class PlannedPoint(BaseModel):
    issue: str = Field(description="One sentence: the item, its exact place and what is wrong")
    owner: Perspective
    lines: list[int] = Field(description="Numbers of the lines of WHAT STANDS OUT it deals with")
    objects: list[int] = Field(description="Numbers of the listed objects it is about")
    pages: list[int] = Field(description="Numbers of the reference pages about this very problem")


class TeamAnswer(BaseModel):
    """The one answer format of the planner and the specialists (see above)."""

    faults: list[int] = Field(description="Numbers of the lines of WHAT STANDS OUT to put right")
    first_look: list[str]
    checks: list[BrokenPage]
    strength: str
    issues: list[PlannedPoint]
    items: list[SpecialistItemDraft]


class StrictItem(BaseModel):
    """A finding that names its issue, and pictures its change before writing it. In this
    order: a model writes the fields as they come."""

    issue: int = Field(description="The number of the issue in YOUR ISSUES, or 0")
    observation: str
    after: str = Field(description="What a shopper sees there once the change is made. A few words")
    recommendation: str
    reason: str = Field(description="Why this matters, in one or two sentences")
    confidence: float = Field(ge=0.0, le=1.0)
    severity: Severity = Severity.MEDIUM
    supporting_rule_ids: list[str] = Field(default_factory=list)


class StrictTeamAnswer(TeamAnswer):
    items: list[StrictItem]


def strict(state: AnalysisState) -> bool:
    """Whether this review keeps to round five's rules (config.knowledge_strict_plan)."""
    return bool(state.get("multimodal")) and get_settings().knowledge_strict_plan


def answer_format(state: AnalysisState) -> type[TeamAnswer] | None:
    """The one answer format of this review's team, or None for the old way."""
    if not state.get("multimodal"):
        return None
    return StrictTeamAnswer if strict(state) else TeamAnswer


def record_lines(evidence: VisualEvidence) -> str:
    """The evidence record as short lines: the same facts as its JSON in half the tokens."""

    def yes_no(value: bool | None) -> str:
        return "not clear" if value is None else "yes" if value else "no"

    lines = [
        ("Display", evidence.display_type),
        ("Place in the shop", evidence.probable_location),
        ("Eye lands first on", evidence.focal_point),
        ("Main product", evidence.hero_product),
        ("Other products", ", ".join(evidence.secondary_products)),
        ("Different products, roughly", evidence.approximate_sku_count),
        ("Signs", evidence.signage_count),
        ("Signs readable in the photo", yes_no(evidence.signage_legible)),
        ("Prices visible", yes_no(evidence.price_visible)),
        ("Main colours", ", ".join(evidence.dominant_colours)),
        ("Lighting", evidence.lighting_style),
        ("Fixtures", ", ".join(evidence.fixtures)),
        ("Layout", " ".join(evidence.composition_notes)),
        ("Hidden or cut off", " ".join(evidence.occlusions)),
        ("Photo quality", " ".join(evidence.image_quality_notes)),
    ]
    out = [f"{name}: {value}" for name, value in lines if value not in (None, "", 0)]
    out += [f"- {o.entity_type}, {o.attribute}: {o.observed_value}" for o in evidence.observations]
    return "\n".join(out)


def object_lines(objects: list[dict[str, Any]]) -> str:
    lines = []
    for number, item in enumerate(objects, 1):
        count = f"{item['count']} x " if item.get("count", 1) > 1 else ""
        line = f"{number}. [{item['status']}] {count}{item['name']}: {item['where']}"
        if item.get("irregular"):
            line += f". Stands out: {item['irregular']}"
        if item.get("doubt"):
            line += f". In doubt: {item['doubt']}"
        lines.append(line)
    return "\n".join(lines)


def _numbered(lines: list[str]) -> str:
    return "\n".join(f"{n}. {line}" for n, line in enumerate(lines, 1))


def unclear_lines(objects: list[dict[str, Any]]) -> str:
    """What the photo could not settle, for the note under the review."""
    lines = [
        f"- {item['name']}, {item['where']}: {item.get('doubt') or 'not clear'}"
        for item in objects if item.get("status") in ("amber", "red")
    ]
    return "\n".join(lines) or "(none)"


def labels(chunk: RetrievedChunk) -> list[str]:
    return chunk.cite_as or chunk.rule_ids


def name_of(page: RetrievedChunk) -> str:
    return next(iter(labels(page)), page.heading)


def pages_of(state: AnalysisState) -> list[RetrievedChunk]:
    """The reference pages, which every perspective's list opens with."""
    for chunks in (state.get("retrieved") or {}).values():
        if pages := [chunk for chunk in chunks if chunk.kind == "page"]:
            return pages
    return []


def passages_of(state: AnalysisState) -> list[tuple[str, RetrievedChunk]]:
    """The text excerpts, each with the perspective it was chosen for."""
    return [
        (perspective, chunk)
        for perspective, chunks in (state.get("retrieved") or {}).items()
        for chunk in chunks if chunk.kind != "page"
    ]


def _passage_block(passages: list[tuple[str, RetrievedChunk]]) -> dict[str, Any]:
    """Seen by everyone, the planner included: it chooses the commercial and psychology
    issues, and the standards' pages are mostly about execution."""
    out = ["EXCERPTS\nFrom the same library, text only."]
    for perspective, chunk in passages:
        source = ", ".join(labels(chunk)) or "background reading, not to be cited"
        out.append(
            f"For {perspective}. Source: {source} ({_SOURCE.get(chunk.authority, chunk.authority)})\n"
            f"{chunk.content[:PASSAGE_CHARS]}"
        )
    return {"type": "text", "text": "\n\n".join(out)}


def page_blocks(pages: list[RetrievedChunk]) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = [{
        "type": "text",
        "text": (
            "REFERENCE PAGES\nFrom the retailer's merchandising standards and guides. The "
            "pictures below are examples from these pages, not the display under review."
        ),
    }]
    for number, page in enumerate(pages, 1):
        kind = _SOURCE.get(page.authority, page.authority)
        text = f"PAGE {number}: {page.heading}\nSource: {', '.join(labels(page))} ({kind})\n"
        if page.match:
            text += f"Picked for: {page.match}\n"
        text += page.content[:PAGE_CHARS]
        if page.image_url and page.picture:
            text += f"\nIts picture shows: {page.picture}"
        blocks.append({"type": "text", "text": text})
        if page.image_url:
            blocks.append({"type": "image_url", "image_url": {"url": page.image_url}})
    return blocks


def _leads(pages: list[RetrievedChunk]) -> str:
    """The faults the search thinks it saw, in one list the planner can go through."""
    lines = [f"- PAGE {n}: {p.match}" for n, p in enumerate(pages, 1) if p.match.startswith(FAULT)]
    return ("\n\nLEADS FROM THE REFERENCE PAGES\n" + "\n".join(lines)) if lines else ""


def opening(state: AnalysisState, photo_url: str | None, context: str) -> list[dict[str, Any]]:
    """The part every call of one review shares, ending in the cache breakpoint."""
    objects = state.get("objects") or []
    stands_out = (state.get("lookup") or {}).get("stands_out") or []
    content: list[dict[str, Any]] = [{"type": "text", "text": "THE DISPLAY UNDER REVIEW"}]
    if photo_url:
        content.append({"type": "image_url", "image_url": {"url": photo_url}})
    content.append({
        "type": "text",
        "text": (
            f"RECORD OF THE DISPLAY\n{record_lines(state['evidence'])}"
            + (f"\n\nOBJECTS ON THE DISPLAY\n{object_lines(objects)}" if objects else "")
            + (f"\n\nWHAT STANDS OUT\n{_numbered(stands_out)}" if stands_out else "")
            + context
        ),
    })
    if pages := pages_of(state):
        content += page_blocks(pages)
    if passages := passages_of(state):
        content.append(_passage_block(passages))
    content[-1] = {**content[-1], **cache_breakpoint()}
    return [
        {"role": "system", "content": prompts.TEAM_SYSTEM},
        {"role": "user", "content": content},
    ]


def planner_messages(
    state: AnalysisState, photo_url: str | None, context: str,
    *, counts: dict[Perspective, int], lead: Perspective | None,
) -> list[dict[str, Any]]:
    voted = state.get("voted")  # None without votes: then the planner decides itself
    if voted:
        faults = prompts.TEAM_FAULTS_VOTED.format(lines=", ".join(map(str, voted)))
    else:
        faults = prompts.TEAM_FAULTS if voted is None else prompts.TEAM_FAULTS_NONE
    task = prompts.TEAM_PLANNER.format(
        faults=faults, lead=prompts.TEAM_LEAD.format(lead=lead.value) if lead else "",
        total=sum(counts.values()), **{p.value: n for p, n in counts.items()},
    ) + _leads(pages_of(state))
    return [*opening(state, photo_url, context), {"role": "system", "content": task}]


def specialist_messages(
    state: AnalysisState, photo_url: str | None, context: str, perspective: Perspective,
    *, band: str, count: str, issues: str = "", guidance: str = "",
) -> tuple[list[dict[str, Any]], set[str], str]:
    """One specialist's messages, the labels it may cite, and its citation rule."""
    shown = [*pages_of(state), *(chunk for _, chunk in passages_of(state))]
    permitted = {label for chunk in shown for label in labels(chunk)}
    rule = (
        "SOURCES YOU MAY CITE, copied exactly: " + "; ".join(sorted(permitted))
        if permitted
        else "There are no sources for this review: supporting_rule_ids is empty on every item."
    )
    parts = [part for part in (guidance, issues, rule) if part]
    return (
        [
            *opening(state, photo_url, context),
            {
                "role": "system",
                "content": prompts.TEAM_SPECIALIST.format(
                    brief=prompts.TEAM_BRIEFS[perspective], count=count,
                    result=prompts.TEAM_RESULT if strict(state) else "",
                    style=prompts.TEAM_STYLE.get(band, ""),
                ),
            },
            {"role": "user", "content": "\n\n".join(parts)},
        ],
        permitted,
        rule,
    )


def issue_lists(
    state: AnalysisState, perspective: Perspective, limit: int
) -> tuple[int, str]:
    """This specialist's issues, with the pages behind them, and everyone else's."""
    assignments = state.get("assignments") or {}
    mistakes = (state.get("mistakes") or {}).get(perspective.value) or []
    own = [
        f"{issue} (CONFIRMED MISTAKE: always write this one)" if n in mistakes else issue
        for n, issue in enumerate(assignments.get(perspective.value, [])[:limit], 1)
    ]
    others = [
        f"- {issue}" for p in Perspective if p is not perspective
        for issue in assignments.get(p.value, [])
    ]
    text = prompts.TEAM_ASSIGNED.format(
        own=_numbered(own) or "(none)",
        others="\n".join(others) or "(none)",
    )
    return len(own), text
