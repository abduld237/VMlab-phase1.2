"""Each section's findings held against the photo once more, with a closer look at it.

A finding fails less often for want of a source than because its change would not work
there: turning a garment gives up its best face, or a swap hides the next product instead.
The specialists write several findings at once and the closing check reads all of them
while it ranks the actions, so neither pictures each change carried out. This does, one
section per call. It can also name the page behind a finding that has none.

`pipeline.py` starts one per section with LangGraph's `Send`. A check that fails or is late
leaves the section as it was.
"""

from __future__ import annotations

import logging
from typing import Any, Literal

from pydantic import BaseModel, Field

from vmlab.config import get_settings
from vmlab.graph import prompts
from vmlab.graph.nodes import team
from vmlab.graph.schemas import SpecialistFinding, SpecialistItem
from vmlab.models.openrouter import OpenRouterClient, strict_schema
from vmlab.retrieval.multimodal import halves
from vmlab.retrieval.retriever import RetrievedChunk

logger = logging.getLogger(__name__)

SOURCE_CHARS = 500  # of a page offered as a source
KEEP = 2  # findings a section keeps whatever the check says, as in the closing check


class Instead(BaseModel):
    observation: str
    recommendation: str
    reason: str
    confidence: float
    source: int = Field(description="The number of the page whose rule this is, or 0")


class CheckedFinding(BaseModel):
    n: int = Field(description="The finding's number")
    seen: str = Field(description="What the enlarged photograph shows at that place. At most 12 words")
    after: str = Field(
        description="The change carried out: where the item ends up and what it then hides, "
        "crowds or gives up. At most 18 words"
    )
    plain_fault: bool = Field(
        description="Something missing, damaged, unsafe, lying down, turned round or plainly out of place"
    )
    verdict: Literal["keep", "fix", "drop"]
    change: str = Field(description="For fix, and for drop when a sound change exists. Otherwise empty")
    source: int = Field(description="The number of the page whose rule this is, or 0")
    instead: list[Instead] = Field(description="For drop: one stronger finding. Otherwise empty")


class CheckedSection(BaseModel):
    findings: list[CheckedFinding]


def _finding_lines(items: list[SpecialistItem]) -> str:
    return "\n".join(
        f"{n}. {item.observation}\n   Change: {item.recommendation}\n   Why: {item.reason}\n"
        f"   Source: {', '.join(item.supporting_rule_ids) or 'none yet'}"
        for n, item in enumerate(items, 1)
    )


def _page_lines(pages: list[RetrievedChunk]) -> str:
    out = []
    for n, page in enumerate(pages, 1):
        text = f"{n}. {page.heading}: {' '.join(page.content.split())[:SOURCE_CHARS]}"
        if page.picture:
            text += f" Its picture shows: {' '.join(page.picture.split())[:200]}"
        out.append(text)
    return "\n".join(out)


def messages_for(
    items: list[SpecialistItem], photo_url: str, faults: list[str], pages: list[RetrievedChunk],
    planned: list[str], others: list[str], brief: str,
) -> list[dict[str, Any]]:
    parts = halves(photo_url)
    whole = parts[0][1] if parts else photo_url  # small beside its enlarged halves
    content: list[dict[str, Any]] = [
        {"type": "text", "text": "THE DISPLAY"}, {"type": "image_url", "image_url": {"url": whole}},
    ]
    for side, _, half in parts:
        content += [{"type": "text", "text": f"ITS {side.upper()} HALF, ENLARGED"},
                    {"type": "image_url", "image_url": {"url": half}}]
    text = f"THE FINDINGS\n{_finding_lines(items)}"
    if faults:
        text += "\n\nFAULTS THE PLANNER CONFIRMED\n" + "\n".join(f"- {fault}" for fault in faults)
    text += "\n\nISSUES PLANNED FOR THIS SECTION\n" + ("\n".join(f"- {i}" for i in planned) or "(none)")
    text += "\n\nFINDINGS OF THE OTHER SECTIONS\n" + ("\n".join(f"- {o}" for o in others) or "(none)")
    if pages:
        text += f"\n\nPAGES OF THE STANDARDS\n{_page_lines(pages)}"
    content.append({"type": "text", "text": text})
    return [{"role": "system", "content": prompts.FINDING_CHECK_SYSTEM.format(brief=brief)}, {"role": "user", "content": content}]


def apply(
    items: list[SpecialistItem], checked: list[CheckedFinding], pages: list[RetrievedChunk]
) -> list[SpecialistItem]:
    """The section after its check. Numbers that were not offered are ignored."""
    by = {c.n: c for c in reversed(checked) if 1 <= c.n <= len(items)}
    drops = [
        n for n, c in sorted(by.items())
        if c.verdict == "drop" and not c.plain_fault and not c.instead
    ]
    # With too few left, the ones that can be repaired stay.
    drops.sort(key=lambda n: bool(by[n].change.strip()))
    gone = set(drops[: max(0, len(items) - KEEP)])
    out = []
    for n, item in enumerate(items, 1):
        if n in gone:
            continue
        update: dict[str, Any] = {}
        c = by.get(n)
        if c is not None and c.verdict == "drop" and c.instead and not c.plain_fault:
            new = c.instead[0]
            update = {
                "observation": new.observation, "recommendation": new.recommendation,
                "reason": new.reason, "confidence": min(max(new.confidence, 0.0), 1.0),
                "also_raised_by": [], "supporting_rule_ids": (
                    team.labels(pages[new.source - 1])[:1] if 1 <= new.source <= len(pages) else []
                ),
            }
        elif c is not None:
            if c.verdict != "keep" and c.change.strip():
                update["recommendation"] = c.change.strip()
            if not item.supporting_rule_ids and 1 <= c.source <= len(pages):
                update["supporting_rule_ids"] = team.labels(pages[c.source - 1])[:1]
        out.append(item.model_copy(update=update) if update else item)
    return out


async def check_section(
    client: OpenRouterClient, *, finding: SpecialistFinding, photo_url: str,
    faults: list[str], pages: list[RetrievedChunk], planned: list[str], others: list[str],
) -> tuple[SpecialistFinding, list[CheckedFinding], float]:
    """May raise; the caller sets the time limit and keeps the section when it does."""
    settings = get_settings()
    answer = await client.complete(
        model=settings.reasoning_model,
        messages=messages_for(
            finding.items, photo_url, faults, pages, planned, others,
            prompts.TEAM_BRIEFS[finding.perspective],
        ),
        max_tokens=4000, json_object=True, schema_name="checkedsection",
        json_schema=strict_schema(CheckedSection.model_json_schema()),
        reasoning={"effort": settings.finding_check_effort},
    )
    checked = CheckedSection.model_validate(answer.as_json()).findings
    items = apply(finding.items, checked, pages)
    logger.info("checked %s: %s", finding.perspective.value, ", ".join(f"{c.n} {c.verdict}" for c in checked))
    return finding.model_copy(update={"items": items}), checked, answer.cost_usd
