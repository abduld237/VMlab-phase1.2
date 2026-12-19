"""Approved feedback, put to work.

Two things happen once feedback on an agent is approved -- automatically, for
confident positive sentiment, or by a workspace admin:

1. **That agent revises its review of that analysis.** It is re-run with the
   same evidence and the same knowledge it saw the first time, plus its current
   findings and the feedback, and its revised findings are stored beside the
   original. The page shows the revision by default and keeps the original one
   click away. Nothing the AI first said is overwritten.
2. **Every later analysis in the workspace hears about it.** `load_guidance`
   gathers the workspace's approved feedback per perspective, and each
   specialist reads it as the retailer's preferences on every new run.

Only approved feedback does either. Feedback waiting for review, or rejected,
changes nothing -- that is the point of the review step.

A revision runs detached from the request that triggered it, like the AI-edited
image, and for the same reason: it takes ten seconds or more, and the person
should not wait on it. A redeploy mid-revision leaves the row pending; the read
path's sweep resolves that, falling back to whatever was shown before.

Uniqueness holds for revisions too. The agent is shown the other two sections as
off limits, and its revised items are then checked against them with the same
duplicate judge the pipeline uses; any revised item that repeats another agent
is dropped.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections import defaultdict
from typing import Any

from psycopg.rows import dict_row

from vmlab import storage as storage_module
from vmlab.config import get_settings
from vmlab.graph.nodes import reconcile
from vmlab.graph.nodes.reasoning import revise_section
from vmlab.graph.priorities import balanced_weights
from vmlab.graph.schemas import Perspective, SpecialistFinding, SpecialistItem, VisualEvidence
from vmlab.models.openrouter import OpenRouterClient
from vmlab.retrieval.multimodal import fetch_saved
from vmlab.tenancy.session import service_session

logger = logging.getLogger(__name__)

VERDICT_LABELS = {
    "useful": "Useful",
    "partly_useful": "Partly useful",
    "not_useful": "Not useful",
}

# Enough for a workspace's recent preferences to register, few enough that they
# never crowd out the evidence and the knowledge base in the prompt.
GUIDANCE_PER_PERSPECTIVE = 8
GUIDANCE_GENERAL = 4
_MAX_COMMENT_CHARS = 400


def triggers_revision(perspective: str | None, verdict: str | None, correction: str | None) -> bool:
    """Whether approved feedback should make its agent revise the review.

    It has to be about one agent, and it has to say something the agent can act
    on: a written comment, or a rating short of "Useful". A bare "Useful" means
    the review was right as it stood, so revising it could only make it worse.
    """
    if perspective is None:
        return False
    return bool(correction) or verdict in ("partly_useful", "not_useful")


def describe(row: dict[str, Any]) -> str | None:
    """One feedback row as a line a specialist can read, or None if it says nothing."""
    comment = (row.get("correction") or "").strip()[:_MAX_COMMENT_CHARS]
    verdict = VERDICT_LABELS.get(row.get("verdict") or "")
    item = (row.get("item_snapshot") or "").strip()
    parts = []
    if item:
        parts.append(f'On the point "{item[:200]}": ')
    elif row.get("perspective"):
        parts.append("On the review as a whole: ")
    else:
        parts.append("On the analysis overall: ")
    if verdict:
        parts.append(f"rated {verdict}. ")
    if comment:
        parts.append(f'Comment: "{comment}"')
    if not comment and not item:
        return None  # a bare rating of a whole review gives an agent nothing to go on
    return "".join(parts).strip()


async def load_guidance(tenant_id: str) -> dict[str, list[str]]:
    """This workspace's approved feedback, as prompt lines per perspective.

    Read through the service session with the tenant fixed server-side: the
    feedback select policy shows a non-admin only their own rows, and a
    specialist should learn from the whole workspace, not just from whoever
    happens to start the analysis. Never raises -- an analysis without guidance
    is still a complete analysis.
    """
    try:
        async with service_session() as connection:
            async with connection.cursor(row_factory=dict_row) as cursor:
                await cursor.execute(
                    """
                    select perspective::text as perspective, verdict::text as verdict,
                           correction, item_snapshot
                    from public.feedback
                    where tenant_id = %s and approval_status = 'approved'
                    order by created_at desc
                    limit 200
                    """,
                    (tenant_id,),
                )
                rows = await cursor.fetchall()
    except Exception:  # noqa: BLE001 - guidance is an enhancement, not a dependency
        logger.warning("could not load feedback guidance", exc_info=True)
        return {}

    per: dict[str, list[str]] = defaultdict(list)
    general: list[str] = []
    for row in rows:
        line = describe(row)
        if line is None:
            continue
        if row["perspective"]:
            if len(per[row["perspective"]]) < GUIDANCE_PER_PERSPECTIVE:
                per[row["perspective"]].append(line)
        elif len(general) < GUIDANCE_GENERAL:
            general.append(line)

    return {
        p.value: per[p.value] + general
        for p in Perspective
        if per[p.value] or general
    }


async def mark_pending(analysis_id: str, tenant_id: str, perspective: str) -> bool:
    """Show the section as being revised. False if there is no such section.

    Done in the request, before the detached revision starts, so the page sees
    "updating" on its very next poll instead of a gap in which nothing seems to
    have happened.
    """
    async with service_session() as connection:
        cursor = await connection.execute(
            """
            update public.analysis_sections
            set revision_status = 'pending', revision_requested_at = now(), revision_error = null
            where analysis_id = %s and tenant_id = %s and perspective = %s
            returning id
            """,
            (analysis_id, tenant_id, perspective),
        )
        return await cursor.fetchone() is not None


# One revision per section at a time. Two approvals in quick succession would
# otherwise race, and the slower would overwrite the faster's result with a
# revision that never saw it. The second waits, then revises the first's output
# with both pieces of feedback in hand. In-process only, which matches the
# single API process Phase 1 runs.
_LOCKS: dict[tuple[str, str], asyncio.Lock] = defaultdict(asyncio.Lock)


def _norm(text: str) -> str:
    """Wording compared loosely: case, spacing and punctuation do not make a new point."""
    return " ".join("".join(ch.lower() if ch.isalnum() else " " for ch in text).split())


def _items(value: Any) -> list[SpecialistItem]:
    if isinstance(value, str):
        value = json.loads(value)
    return [SpecialistItem.model_validate(item) for item in value or []]


async def revise(
    *,
    analysis_id: str,
    tenant_id: str,
    perspective: str,
    client_factory=OpenRouterClient,
) -> None:
    """Revise one agent's section of one analysis. Never raises."""
    async with _LOCKS[(analysis_id, perspective)]:
        try:
            await _revise(analysis_id, tenant_id, Perspective(perspective), client_factory)
        except Exception as exc:  # noqa: BLE001 - the original review stands
            logger.warning("revision of %s/%s failed: %s", analysis_id, perspective, exc)
            try:
                async with service_session() as connection:
                    # A failed second revision keeps the first one on screen.
                    await connection.execute(
                        """
                        update public.analysis_sections
                        set revision_status = case when revised_items is null
                                                   then 'failed' else 'complete' end,
                            revision_error = %s
                        where analysis_id = %s and tenant_id = %s and perspective = %s
                        """,
                        (str(exc)[:500] or type(exc).__name__, analysis_id, tenant_id, perspective),
                    )
            except Exception:  # noqa: BLE001
                logger.exception("could not record the failed revision")


async def _photo(storage_path: str | None) -> bytes | None:
    """The display photo for the reviser to look at, or None.

    The first pass saw the photo, so the revision should too. But a revision is
    about the feedback, and the evidence alone is enough to act on it: a photo
    that cannot be loaded costs the photo, never the revision.
    """
    if not storage_path:
        return None
    try:
        return await storage_module.for_settings(get_settings()).get(storage_path)
    except Exception as exc:  # noqa: BLE001
        logger.warning("revision: could not load the photo %s: %s", storage_path, exc)
        return None


async def _revise(
    analysis_id: str, tenant_id: str, perspective: Perspective, client_factory
) -> None:
    settings = get_settings()

    async with service_session() as connection:
        async with connection.cursor(row_factory=dict_row) as cursor:
            await cursor.execute(
                """
                select a.visual_evidence, a.priority_weights,
                       u.display_type, u.campaign_objective, u.hero_product,
                       u.storage_path
                from public.analyses a
                join public.uploads u on u.id = a.upload_id
                where a.id = %s and a.tenant_id = %s and a.status = 'complete'
                """,
                (analysis_id, tenant_id),
            )
            analysis = await cursor.fetchone()
            if analysis is None:
                raise LookupError("the analysis is not complete")

            await cursor.execute(
                """
                select perspective::text as perspective, items, revised_items,
                       revision_status, evidence_refs
                from public.analysis_sections
                where analysis_id = %s and tenant_id = %s
                """,
                (analysis_id, tenant_id),
            )
            sections = {row["perspective"]: row for row in await cursor.fetchall()}
            if perspective.value not in sections:
                raise LookupError("this perspective has no section to revise")

            await cursor.execute(
                """
                select id, perspective::text as perspective, verdict::text as verdict,
                       correction, item_snapshot
                from public.feedback
                where analysis_id = %s and tenant_id = %s and perspective = %s
                  and approval_status = 'approved'
                order by created_at
                """,
                (analysis_id, tenant_id, perspective.value),
            )
            feedback_rows = [
                row for row in await cursor.fetchall()
                if triggers_revision(row["perspective"], row["verdict"], row["correction"])
            ]

            await cursor.execute(
                """
                select brand_name, tone_of_voice, colours, guidelines
                from public.brand_identity where tenant_id = %s
                """,
                (tenant_id,),
            )
            brand_row = await cursor.fetchone()

        own = sections[perspective.value]
        refs = own["evidence_refs"]
        if isinstance(refs, str):
            refs = json.loads(refs)
        chunks = await fetch_saved(connection, [str(r) for r in refs or []], tenant_id)

    feedback = [line for row in feedback_rows if (line := describe(row))]
    if not feedback:
        raise LookupError("no approved feedback this agent can act on")

    def shown(row: dict) -> list[SpecialistItem]:
        return _items(row["revised_items"]) if row["revised_items"] is not None else _items(row["items"])

    current = shown(own)
    other_findings = [
        SpecialistFinding(perspective=Perspective(p), items=shown(row))
        for p, row in sections.items()
        if p != perspective.value and shown(row)
    ]

    weights = analysis["priority_weights"]
    if isinstance(weights, str):
        weights = json.loads(weights)
    evidence = analysis["visual_evidence"]
    if isinstance(evidence, str):
        evidence = json.loads(evidence)

    state: dict[str, Any] = {
        "image_bytes": await _photo(analysis["storage_path"]) if settings.specialists_see_image else None,
        "evidence": VisualEvidence.model_validate(evidence),
        "priorities": weights or balanced_weights(),
        "retrieved": {perspective.value: chunks},
        # A review made from the standards' pages is revised with the same pages and
        # prompts; an older one the way it was made.
        "multimodal": any(chunk.kind == "page" for chunk in chunks),
        "objects": evidence.get("objects") or [],
        "display_type": analysis["display_type"],
        "campaign_objective": analysis["campaign_objective"],
        "hero_product": analysis["hero_product"],
        "brand_context": {k: v for k, v in (brand_row or {}).items() if v} or None,
    }

    async with client_factory() as client:
        items, outcome = await asyncio.wait_for(
            revise_section(
                state, client, perspective,
                current=current,
                feedback=feedback,
                others=[
                    f"{item.observation} -> {item.recommendation}"
                    for finding in other_findings for item in finding.items
                ],
            ),
            timeout=settings.revision_timeout_seconds,
        )

        # The same guarantee as the first pass: no revised point may repeat
        # another agent. The revision always loses that comparison -- the other
        # sections are already on the reader's screen.
        #
        # Only new or reworded points are open to removal. A point the agent
        # kept word for word already passed this check when it was first
        # written, and the judge is not perfectly consistent between calls:
        # without this, a revision after purely positive feedback was measured
        # dropping an untouched point that the first check had let through.
        findings = [SpecialistFinding(perspective=perspective, items=items), *other_findings]
        coords = [(f, i) for f, finding in enumerate(findings) for i in range(len(finding.items))]
        spend = reconcile._Spend()
        unchanged = {_norm(item.recommendation) for item in current}
        repeated: set[int] = set()
        for group in await reconcile._find(client, findings, coords, spend):
            if any(f != 0 for f, _ in group):
                repeated.update(
                    i for f, i in group
                    if f == 0 and _norm(items[i].recommendation) not in unchanged
                )

    survivors = [item for i, item in enumerate(items) if i not in repeated]
    if not survivors:
        raise ValueError("every revised point repeated another agent")
    if repeated:
        logger.info("revision dropped %d point(s) that repeated another agent", len(repeated))

    async with service_session() as connection:
        await connection.execute(
            """
            update public.analysis_sections
            set revised_items = %s,
                revision_status = 'complete',
                revised_at = now(),
                revision_error = null,
                revision_feedback_ids = %s::uuid[],
                revision_cost_usd = revision_cost_usd + %s
            where analysis_id = %s and tenant_id = %s and perspective = %s
            """,
            (
                json.dumps([item.model_dump() for item in survivors]),
                [str(row["id"]) for row in feedback_rows],
                outcome.cost_usd + spend.cost_usd,
                analysis_id, tenant_id, perspective.value,
            ),
        )
        await connection.execute(
            """
            insert into public.audit_log
                (tenant_id, action, resource_type, resource_id, model_version, detail)
            values (%s, 'analysis.section_revised', 'analysis', %s, %s, %s)
            """,
            (
                tenant_id, analysis_id,
                outcome.completion.model if outcome.completion else None,
                json.dumps({
                    "perspective": perspective.value,
                    "feedback_ids": [str(row["id"]) for row in feedback_rows],
                    "items_before": len(current),
                    "items_revised": len(items),
                    # Revised points removed for repeating another agent, as
                    # opposed to points the agent itself chose to drop.
                    "dropped_as_repeats": len(repeated),
                    "items_after": len(survivors),
                }),
            ),
        )
