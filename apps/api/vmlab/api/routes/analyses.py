"""Upload, analysis and feedback endpoints.

Every handler reaches the database through the RLS-scoped session, so tenant
scoping is not re-implemented here. A row that belongs to another tenant is not
forbidden -- it is invisible, and the handler returns 404 because it found
nothing. That is deliberate: a 403 would confirm the id exists.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from pydantic import BaseModel, Field, field_validator, model_validator

from vmlab import progress
from vmlab import storage as storage_module
from vmlab.api.deps import CurrentUser, current_user, db, not_found
from vmlab.config import get_settings
from vmlab.feedback import revise, sentiment
from vmlab.graph import marks
from vmlab.graph.nodes import inventory, visualise
from vmlab.graph.nodes.validate import ImageRejected, validate_and_normalise
from vmlab.graph.pipeline import run_analysis
from vmlab.graph.priorities import Priorities, default_priorities
from vmlab.graph.schemas import AnalysisResult, Perspective
from vmlab.models.openrouter import OpenRouterClient
from vmlab.retrieval import multimodal
from vmlab.retrieval.retriever import Retriever
from vmlab.tenancy.session import service_session

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["analysis"])


class PerQueryRetriever:
    """Retrieves on a fresh connection per query rather than holding one open.

    The graph spends minutes inside model calls. A pooled connection held across
    that goes idle long enough for Supabase's pooler to drop it, and psycopg
    does not notice: the next query then waits forever on a socket whose reply
    will never come. A live analysis hung for thirteen minutes that way, past a
    180-second timeout that could not fire because the coroutine was parked
    below it.

    Knowledge base chunks are universal rather than tenant-owned, so this runs
    under the service role; tenant_id still scopes any tenant-private knowledge.
    """

    def __init__(self, tenant_id: str | None = None):
        self.tenant_id = tenant_id

    async def search(self, **kwargs):
        kwargs.setdefault("tenant_id", self.tenant_id)
        async with service_session() as connection:
            return await Retriever(connection).search(**kwargs)


class UploadResponse(BaseModel):
    upload_id: str
    width: int
    height: int
    quality_flags: list[str]
    low_confidence: bool


class AnalysisRequest(BaseModel):
    upload_id: uuid.UUID
    # The slider mix from the capture screen. Validation is Priorities' own --
    # a mix that does not total 100 comes back as a 422 naming the total it did
    # reach, rather than being quietly rescaled into something the user never
    # set. Omitting it entirely is balanced, which reproduces the behaviour from
    # before the sliders existed.
    priorities: Priorities = Field(default_factory=default_priorities)


class BrandRequest(BaseModel):
    brand_name: str | None = Field(default=None, max_length=200)
    tone_of_voice: str | None = Field(default=None, max_length=2000)
    guidelines: str | None = Field(default=None, max_length=8000)
    colours: list[str] = Field(default_factory=list, max_length=20)
    fonts: list[str] = Field(default_factory=list, max_length=10)
    categories: list[str] = Field(default_factory=list, max_length=50)


class FeedbackRequest(BaseModel):
    """A rating, a written comment, or both.

    The verdict became optional when each agent's review gained its own comment
    box: someone can now write what they thought of the Commercial review
    without also picking Useful or Not useful. A submission still has to say
    *something* -- the database enforces the same rule.
    """

    verdict: str | None = Field(default=None, pattern="^(useful|partly_useful|not_useful)$")
    perspective: str | None = Field(default=None, pattern="^(creative_vm|retail_psychology|commercial)$")
    item_index: int | None = Field(default=None, ge=0)
    action_rank: int | None = Field(default=None, ge=1, le=3)
    correction: str | None = Field(default=None, max_length=2000)

    @field_validator("correction")
    @classmethod
    def blank_is_absent(cls, value: str | None) -> str | None:
        """An empty or whitespace-only comment is no comment at all."""
        if value is None:
            return None
        value = value.strip()
        return value or None

    @model_validator(mode="after")
    def says_something(self) -> "FeedbackRequest":
        if self.verdict is None and self.correction is None:
            raise ValueError("feedback needs a rating, a comment, or both")
        return self


async def _audit(
    connection: AsyncConnection,
    user: CurrentUser,
    action: str,
    resource_type: str,
    resource_id: str,
) -> None:
    await connection.execute(
        """
        insert into public.audit_log
            (tenant_id, actor_id, action, resource_type, resource_id)
        values (%s, %s, %s, %s, %s)
        """,
        (user.tenant_id, user.user_id, action, resource_type, resource_id),
    )


@router.post("/uploads", response_model=UploadResponse, status_code=status.HTTP_201_CREATED)
async def create_upload(
    file: UploadFile = File(...),
    display_type: str | None = Form(default=None),
    campaign_objective: str | None = Form(default=None),
    hero_product: str | None = Form(default=None),
    user: CurrentUser = Depends(current_user),
    connection: AsyncConnection = Depends(db),
) -> UploadResponse:
    """Validate, normalise and store a display image (FR-01..FR-05)."""
    settings = get_settings()
    raw = await file.read()

    try:
        validated = validate_and_normalise(
            raw,
            long_edge=settings.image_long_edge_px,
            max_bytes=settings.max_upload_bytes,
        )
    except ImageRejected as exc:
        # A rejected image never becomes a row. The message is written for the
        # user, not the log -- it tells them what to do differently.
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc

    # Path is derived from the session's tenant, never from the request.
    path = storage_module.build_path(user.tenant_id)
    store = storage_module.for_settings(settings)
    await store.put(path, validated.data, validated.mime_type)

    async with connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute(
            """
            insert into public.uploads
                (tenant_id, uploaded_by, storage_path, original_name, mime_type,
                 byte_size, width, height, display_type, campaign_objective,
                 hero_product, quality_flags, low_confidence)
            values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            returning id
            """,
            (
                user.tenant_id, user.user_id, path, file.filename,
                validated.mime_type, len(validated.data), validated.width,
                validated.height, display_type, campaign_objective, hero_product,
                json.dumps(validated.quality_flags), validated.low_confidence,
            ),
        )
        upload_id = str((await cursor.fetchone())["id"])

    await _audit(connection, user, "upload.created", "upload", upload_id)

    return UploadResponse(
        upload_id=upload_id,
        width=validated.width,
        height=validated.height,
        quality_flags=validated.quality_flags,
        low_confidence=validated.low_confidence,
    )


@router.post("/analyses", status_code=status.HTTP_202_ACCEPTED)
async def create_analysis(
    body: AnalysisRequest,
    user: CurrentUser = Depends(current_user),
    connection: AsyncConnection = Depends(db),
) -> dict:
    """Start an analysis and return immediately with its id.

    A real analysis takes minutes, which is far too long to hold an HTTP
    request open: proxies and browsers time out well before it finishes, and a
    dropped connection would abandon work already paid for. So the row is
    created here, the graph runs detached, and the client polls
    GET /analyses/{id} -- which is what lets the UI show named progress steps
    instead of a spinner.

    No job queue: Phase 1 does not need the infrastructure, and each analysis is
    self-contained. The cost is that a process restart mid-run strands a row in
    a running state, which the stale-analysis sweep below resolves on read.
    """
    async with connection.cursor(row_factory=dict_row) as cursor:
        # RLS makes another tenant's upload invisible, so this doubles as the
        # authorisation check.
        await cursor.execute(
            """
            select id, storage_path, mime_type, display_type, campaign_objective,
                   hero_product, quality_flags
            from public.uploads
            where id = %s
            """,
            (body.upload_id,),
        )
        upload = await cursor.fetchone()
        if upload is None:
            raise not_found()

        await _enforce_daily_limit(cursor)
        brand = await _brand_context(connection, user)

    guidance = (
        await revise.load_guidance(user.tenant_id)
        if get_settings().feedback_guidance_enabled
        else {}
    )

    weights = body.priorities.as_dict()

    # Written on its own connection so it is committed before this handler
    # returns. On the request's connection it would stay uncommitted until the
    # dependency closes the transaction -- and the detached task below would
    # race that commit, updating a row it cannot yet see.
    async with service_session() as own:
        async with own.cursor(row_factory=dict_row) as cursor:
            await cursor.execute(
                """
                insert into public.analyses
                    (tenant_id, upload_id, requested_by, status, priority_weights)
                values (%s, %s, %s, 'validating', %s)
                returning id
                """,
                (user.tenant_id, upload["id"], user.user_id, json.dumps(weights)),
            )
            analysis_id = str((await cursor.fetchone())["id"])

    await _audit(connection, user, "analysis.started", "analysis", analysis_id)

    quality_flags = upload["quality_flags"] or []
    if isinstance(quality_flags, str):
        quality_flags = json.loads(quality_flags)

    # Detached from the request. Held in a module-level set because asyncio only
    # keeps a weak reference to a bare task, and a garbage-collected task
    # cancels the analysis silently mid-run.
    task = asyncio.create_task(
        _execute_analysis(
            analysis_id=analysis_id,
            tenant_id=user.tenant_id,
            user_id=user.user_id,
            storage_path=upload["storage_path"],
            mime_type=upload["mime_type"],
            display_type=upload["display_type"],
            campaign_objective=upload["campaign_objective"],
            hero_product=upload["hero_product"],
            quality_flags=quality_flags,
            brand=brand,
            priorities=weights,
            guidance=guidance,
        )
    )
    _RUNNING.add(task)
    task.add_done_callback(_RUNNING.discard)

    return {"id": analysis_id, "status": "validating"}


# Strong references to in-flight analyses; see the note in create_analysis.
_RUNNING: set[asyncio.Task] = set()


async def _enforce_daily_limit(cursor) -> None:
    """Refuse an analysis once the workspace has used today's allowance.

    Self-serve sign-up means a stranger can create a workspace and run analyses
    on the client's model account, and until billing exists this cap is the only
    thing in the way. The day is UTC so the reset is the same moment for every
    workspace. Every started analysis counts, failed ones included: a run that
    fails has usually already paid for its model calls.

    Both reads go through the caller's RLS-scoped connection, so a workspace can
    only ever see -- and be limited by -- its own count. A null limit, which the
    pilot workspaces carry, means unlimited.
    """
    await cursor.execute(
        """
        select t.daily_analysis_limit,
               (select count(*) from public.analyses a
                where a.tenant_id = t.id
                  and a.created_at >= date_trunc('day', now() at time zone 'utc')
                                      at time zone 'utc') as used
        from public.tenants t
        where t.id = public.current_tenant_id()
        """
    )
    row = await cursor.fetchone()
    if row is None or row["daily_analysis_limit"] is None:
        return
    limit, used = row["daily_analysis_limit"], row["used"]
    if used >= limit:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            f"This workspace has used all {limit} of today's analyses. "
            "The allowance resets at midnight UTC.",
        )


async def _multimodal_knowledge() -> multimodal.KnowledgeBase | None:
    """The picture-and-text knowledge base, or None to review with the earlier search.

    None when KNOWLEDGE_MODE is "text", and when the index cannot be loaded: a review on
    the earlier search is worth more than a failed one.
    """
    settings = get_settings()
    if settings.knowledge_mode != "multimodal":
        return None
    try:
        return await multimodal.shared_knowledge(settings.knowledge_load_timeout_seconds)
    except Exception:  # noqa: BLE001
        logger.exception("multimodal knowledge unavailable; this review uses the earlier search")
        return None


async def _execute_analysis(
    *,
    analysis_id: str,
    tenant_id: str,
    user_id: str,
    storage_path: str,
    mime_type: str,
    display_type: str | None,
    campaign_objective: str | None,
    hero_product: str | None,
    quality_flags: list[str],
    brand: dict | None,
    priorities: dict[str, int],
    guidance: dict[str, list[str]] | None = None,
) -> None:
    """Run the graph outside the request and record the outcome either way.

    Opens its own sessions: the request's connection is long gone by the time
    this runs, and each write takes a fresh one so nothing sits idle across the
    minutes of model calls in between.
    """
    settings = get_settings()
    user = CurrentUser(user_id=user_id, email=None, tenant_id=tenant_id)

    async def report(stage: str) -> None:
        async with service_session() as connection:
            await connection.execute(
                "update public.analyses set status = %s where id = %s",
                (stage, analysis_id),
            )

    try:
        store = storage_module.for_settings(settings)
        image_bytes = await store.get(storage_path)
        knowledge = await _multimodal_knowledge()

        async with OpenRouterClient() as client:
            result, telemetry = await run_analysis(
                client=client,
                retriever=PerQueryRetriever(tenant_id),
                knowledge=knowledge,
                image_bytes=image_bytes,
                mime_type=mime_type,
                tenant_id=tenant_id,
                quality_flags=quality_flags,
                display_type=display_type,
                campaign_objective=campaign_objective,
                hero_product=hero_product,
                brand_context=brand,
                priorities=priorities,
                guidance=guidance,
                on_stage=report,
                on_progress=lambda step, state, detail: progress.record(
                    analysis_id, step, state, detail
                ),
            )
    except Exception as exc:  # noqa: BLE001 - the row must record the failure
        logger.exception("analysis %s failed", analysis_id)
        try:
            async with service_session() as connection:
                await connection.execute(
                    """
                    update public.analyses
                    set status = 'failed', error_detail = %s, completed_at = now()
                    where id = %s
                    """,
                    (_failure_detail(exc), analysis_id),
                )
        except Exception:  # noqa: BLE001
            logger.exception("could not mark analysis %s failed", analysis_id)
        return

    make_image = settings.image_generation_enabled and bool(result.synthesis.actions)
    make_inventory = settings.inventory_enabled

    async with service_session() as connection:
        await _persist_result(
            connection, user, analysis_id, result, telemetry,
            image_pending=make_image, inventory_pending=make_inventory,
        )
        await _audit(connection, user, "analysis.completed", "analysis", analysis_id)

    # Only now, with the review saved and on screen: the picture and the
    # traffic-light inventory never delay it. They are independent, so they
    # run side by side.
    follow_ups = []
    if make_image:
        follow_ups.append(
            _generate_display_image(
                analysis_id=analysis_id,
                tenant_id=tenant_id,
                photo=image_bytes,
                mime_type=mime_type,
                result=result,
                display_type=display_type,
                hero_product=hero_product,
            )
        )
    if make_inventory:
        follow_ups.append(_generate_inventory(analysis_id=analysis_id, photo=image_bytes))
    if follow_ups:
        await asyncio.gather(*follow_ups)


_SEVERITY_ORDER = {"critical": 0, "high": 1, "major": 2, "medium": 3, "low": 4, "monitor": 5}


def _vm_fixes(result: AnalysisResult) -> list[str]:
    """The Creative specialist's recommendations, most severe first.

    They are the physical, drawable fixes -- facing, gaps, alignment, clutter --
    so they go to the image edit beside the ranked actions, which are often
    about signage the image may not write on. visualise.build_prompt drops any
    that repeat an action and caps how many are used.
    """
    for finding in result.findings:
        if finding.perspective == Perspective.CREATIVE_VM:
            items = sorted(
                finding.items, key=lambda item: _SEVERITY_ORDER.get(str(item.severity), 9)
            )
            return [item.recommendation for item in items if item.recommendation]
    return []


async def _generate_display_image(
    *,
    analysis_id: str,
    tenant_id: str,
    photo: bytes,
    mime_type: str,
    result: AnalysisResult,
    display_type: str | None = None,
    hero_product: str | None = None,
    client_factory=OpenRouterClient,
) -> None:
    """Show the review in a picture, as IMAGE_MODE says. Never raises.

    "marks" finds the place of every point in the photo and leaves the photo alone, so
    there is no second image to store. "reset" has the photo edited by an image model.

    image_status is already 'pending' -- set in the same write that completed
    the review, so the page never sees a finished review with no image coming
    and stops polling early. This only ever moves it to 'complete' or 'failed'.

    A failure costs the picture and nothing else: the review is already saved,
    so the error is logged and recorded, not propagated.
    """
    settings = get_settings()
    try:
        async with client_factory() as client:
            if settings.image_mode == "marks":
                made = await asyncio.wait_for(
                    marks.mark_display(
                        client,
                        photo=photo,
                        findings=[
                            {**item.model_dump(mode="json"), "perspective": found.perspective.value}
                            for found in result.findings for item in found.items
                        ],
                        actions=[a.model_dump(mode="json") for a in result.synthesis.actions],
                    ),
                    timeout=settings.marks_timeout_seconds,
                )
            else:
                made = await visualise.edit_display(
                    client,
                    photo=photo,
                    mime_type=mime_type,
                    actions=[action.action for action in result.synthesis.actions],
                    display_type=display_type,
                    hero_product=hero_product,
                    vm_fixes=_vm_fixes(result),
                )
        path = None
        if made.data:
            path = storage_module.build_path(tenant_id, "jpg")
            await storage_module.for_settings(settings).put(path, made.data, made.mime_type)
        async with service_session() as connection:
            if made.changes:
                await connection.execute(
                    "update public.analyses set image_changes = %s where id = %s",
                    (json.dumps(made.changes), analysis_id),
                )
            await connection.execute(
                """
                update public.analyses
                set image_status = 'complete', generated_image_path = %s, image_cost_usd = %s
                where id = %s
                """,
                (path, made.cost_usd, analysis_id),
            )
    except Exception as exc:  # noqa: BLE001 - the picture is optional, the review is not
        # A timeout has no words of its own.
        logger.warning(
            "display image for analysis %s failed: %s", analysis_id, exc or type(exc).__name__
        )
        try:
            async with service_session() as connection:
                await connection.execute(
                    "update public.analyses set image_status = 'failed' where id = %s",
                    (analysis_id,),
                )
        except Exception:  # noqa: BLE001
            logger.exception("could not mark the image for %s failed", analysis_id)


async def _generate_inventory(
    *,
    analysis_id: str,
    photo: bytes,
    client_factory=OpenRouterClient,
) -> None:
    """Box and rate every visible object (the traffic light). Never raises.

    Same contract as the after-image: inventory_status is already 'pending',
    and this only moves it to 'complete' or 'failed'.
    """
    settings = get_settings()
    try:
        async with client_factory() as client:
            built = await asyncio.wait_for(
                inventory.build_inventory(client, photo=photo),
                timeout=settings.inventory_timeout_seconds,
            )
    except Exception as exc:  # noqa: BLE001 - the diagnostic is optional, the review is not
        logger.warning("inventory for analysis %s failed: %s", analysis_id, exc)
        try:
            async with service_session() as connection:
                await connection.execute(
                    "update public.analyses set inventory_status = 'failed' where id = %s",
                    (analysis_id,),
                )
        except Exception:  # noqa: BLE001
            logger.exception("could not mark the inventory for %s failed", analysis_id)
        return

    async with service_session() as connection:
        await connection.execute(
            """
            update public.analyses
            set inventory_status = 'complete', inventory = %s, inventory_cost_usd = %s
            where id = %s
            """,
            (json.dumps(built.as_json()), built.cost_usd, analysis_id),
        )


def _failure_detail(exc: Exception) -> str:
    """A message worth showing, even when the exception carries none.

    asyncio.TimeoutError stringifies to the empty string, so the obvious
    str(exc) wrote a blank reason into the row and the UI showed a failure with
    no explanation. The exception type is the information in that case.
    """
    if isinstance(exc, TimeoutError | asyncio.TimeoutError):
        return (
            "The analysis exceeded the time limit before it could finish. "
            "Please try again."
        )
    return (str(exc) or exc.__class__.__name__)[:500]


async def _brand_context(connection: AsyncConnection, user: CurrentUser) -> dict | None:
    """The tenant's brand identity, so specialists judge against its own voice."""
    async with connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute(
            """
            select brand_name, tone_of_voice, colours, fonts,
                   guidelines, categories
            from public.brand_identity
            where tenant_id = %s
            """,
            (user.tenant_id,),
        )
        row = await cursor.fetchone()
    if row is None:
        return None
    return {key: value for key, value in row.items() if value}


async def _persist_result(
    connection: AsyncConnection,
    user: CurrentUser,
    analysis_id: str,
    result: AnalysisResult,
    telemetry: dict,
    image_pending: bool = False,
    inventory_pending: bool = False,
) -> None:
    """Write the analysis, its sections and its ranked actions in one go."""
    chunk_ids = sorted({ref for refs in telemetry.get("evidence_refs", {}).values() for ref in refs})

    async with connection.cursor() as cursor:
        await cursor.execute(
            """
            update public.analyses
            set status = 'complete',
                visual_evidence = %s,
                overall_summary = %s,
                uncertainty_note = %s,
                retrieved_chunk_ids = %s,
                model_versions = %s,
                stage_timings_ms = %s,
                total_tokens = %s,
                cost_usd = %s,
                image_status = %s,
                inventory_status = %s,
                completed_at = now()
            where id = %s
            """,
            (
                # The object list and the planner's page checks travel with the record:
                # a revision reads them back, and they show what a review was based on.
                json.dumps({
                    **result.evidence.model_dump(mode="json"),
                    **({"objects": telemetry["objects"]} if telemetry.get("objects") else {}),
                    **({"page_checks": telemetry["checks"]} if telemetry.get("checks") else {}),
                }),
                result.synthesis.overall_summary,
                result.synthesis.uncertainty_note,
                chunk_ids,
                json.dumps(telemetry.get("model_versions", {})),
                json.dumps(telemetry.get("stage_timings_ms", {})),
                telemetry.get("prompt_tokens", 0) + telemetry.get("completion_tokens", 0),
                telemetry.get("cost_usd", 0.0),
                "pending" if image_pending else "none",
                "pending" if inventory_pending else "none",
                analysis_id,
            ),
        )

        # A perspective that failed writes no section at all, rather than an
        # empty one that would read as "we looked and found nothing".
        for finding in result.findings:
            await cursor.execute(
                """
                insert into public.analysis_sections
                    (tenant_id, analysis_id, perspective, items, evidence_refs)
                values (%s, %s, %s, %s, %s)
                on conflict (analysis_id, perspective) do update
                set items = excluded.items, evidence_refs = excluded.evidence_refs
                """,
                (
                    user.tenant_id, analysis_id, finding.perspective.value,
                    json.dumps([item.model_dump() for item in finding.items]),
                    json.dumps(
                        (telemetry.get("evidence_refs") or {}).get(finding.perspective.value, [])
                    ),
                ),
            )

        for action in result.synthesis.actions:
            await cursor.execute(
                """
                insert into public.analysis_actions
                    (tenant_id, analysis_id, rank, action, rationale, effort,
                     confidence, priority_score, priority_band, trade_off, evidence_refs)
                values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                on conflict (analysis_id, rank) do update
                set action = excluded.action, rationale = excluded.rationale
                """,
                (
                    user.tenant_id, analysis_id, action.rank, action.action,
                    action.rationale, action.effort.value, action.confidence,
                    action.priority_score, _priority_band(action.priority_score),
                    action.trade_off,
                    json.dumps([p.value for p in action.contributing_perspectives]),
                ),
            )


def _priority_band(score: int) -> str:
    """Document 26's P1-P4 banding over the 0-100 priority score."""
    if score >= 80:
        return "P1"
    if score >= 60:
        return "P2"
    if score >= 40:
        return "P3"
    return "P4"


@router.get("/analyses")
async def list_analyses(
    limit: int = 20,
    user: CurrentUser = Depends(current_user),
    connection: AsyncConnection = Depends(db),
) -> list[dict]:
    """Recent analyses for this workspace (FR-13)."""
    async with connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute(
            """
            select a.id, a.status::text as status, a.overall_summary,
                   a.created_at, a.completed_at, u.storage_path, u.low_confidence
            from public.analyses a
            join public.uploads u on u.id = a.upload_id
            order by a.created_at desc
            limit %s
            """,
            (min(limit, 100),),
        )
        rows = await cursor.fetchall()
    return [{**row, "id": str(row["id"])} for row in rows]


@router.get("/analyses/{analysis_id}")
async def get_analysis(
    analysis_id: uuid.UUID,
    user: CurrentUser = Depends(current_user),
    connection: AsyncConnection = Depends(db),
) -> dict:
    """One analysis with its sections and prioritised actions."""
    async with connection.cursor(row_factory=dict_row) as cursor:
        # A process restart kills detached analyses without marking them, and a
        # row left mid-flight would poll forever. Anything past the ceiling with
        # no result is dead, so say so instead of spinning.
        await cursor.execute(
            """
            update public.analyses
            set status = 'failed',
                error_detail = 'The analysis stopped before completing.',
                completed_at = now()
            where id = %s
              and status not in ('complete', 'failed')
              and created_at < now() - make_interval(secs => %s)
            """,
            (analysis_id, get_settings().analysis_timeout_seconds + 120),
        )
        # The same sweep for the picture: a redeploy while it was being made
        # would otherwise leave the page waiting for an image that never comes.
        await cursor.execute(
            """
            update public.analyses
            set image_status = 'failed'
            where id = %s
              and image_status = 'pending'
              and created_at < now() - make_interval(secs => %s)
            """,
            (
                analysis_id,
                get_settings().analysis_timeout_seconds
                + get_settings().image_timeout_seconds + 120,
            ),
        )
        # And for the traffic-light inventory.
        await cursor.execute(
            """
            update public.analyses
            set inventory_status = 'failed'
            where id = %s
              and inventory_status = 'pending'
              and created_at < now() - make_interval(secs => %s)
            """,
            (
                analysis_id,
                get_settings().analysis_timeout_seconds
                + get_settings().inventory_timeout_seconds + 120,
            ),
        )

        await cursor.execute(
            """
            select a.id, a.status::text as status, a.visual_evidence, a.overall_summary,
                   a.uncertainty_note, a.stage_timings_ms, a.model_versions, a.cost_usd,
                   a.priority_weights, a.error_detail, a.created_at, a.completed_at,
                   a.image_status, a.generated_image_path, a.image_cost_usd,
                   -- Read like this, a database without migration 0013 answers null.
                   to_jsonb(a) -> 'image_changes' as image_changes,
                   a.inventory_status, a.inventory, a.inventory_cost_usd,
                   u.storage_path
            from public.analyses a
            join public.uploads u on u.id = a.upload_id
            where a.id = %s
            """,
            (analysis_id,),
        )
        analysis = await cursor.fetchone()
        # RLS already filtered another tenant's row out, so "not found" and
        # "not yours" are genuinely the same case here.
        if analysis is None:
            raise not_found()

        # And for revisions: one cut off by a redeploy falls back to whatever
        # was on screen before it started.
        await cursor.execute(
            """
            update public.analysis_sections
            set revision_status = case when revised_items is null then 'failed' else 'complete' end,
                revision_error = 'The revision stopped before completing.'
            where analysis_id = %s
              and revision_status = 'pending'
              and revision_requested_at < now() - make_interval(secs => %s)
            """,
            (analysis_id, get_settings().revision_timeout_seconds * 2 + 60),
        )

        await cursor.execute(
            """
            select perspective::text as perspective, items, evidence_refs,
                   revised_items, revision_status, revised_at
            from public.analysis_sections
            where analysis_id = %s
            order by perspective
            """,
            (analysis_id,),
        )
        sections = await cursor.fetchall()

        await cursor.execute(
            """
            select rank, action, rationale, effort::text as effort, confidence,
                   priority_score, priority_band, trade_off, evidence_refs
            from public.analysis_actions
            where analysis_id = %s
            order by rank
            """,
            (analysis_id,),
        )
        actions = await cursor.fetchall()

    # Storage paths stay server-side; the browser gets short-lived signed URLs.
    photo_path = analysis.pop("storage_path")
    generated_path = analysis.pop("generated_image_path")
    store = storage_module.for_settings()
    photo_url = await _signed(store, photo_path) if analysis["status"] == "complete" else None
    generated_url = (
        await _signed(store, generated_path)
        if analysis["image_status"] == "complete" and generated_path
        else None
    )

    return {
        **analysis,
        "id": str(analysis["id"]),
        # What each step and specialist is doing, while the review runs. Null
        # once it is over, or after a restart (vmlab.progress).
        "progress": (
            progress.snapshot(str(analysis["id"]))
            if analysis["status"] not in ("complete", "failed")
            else None
        ),
        "photo_url": photo_url,
        "generated_image_url": generated_url,
        "sections": sections,
        "actions": actions,
    }


async def _signed(store, path: str | None) -> str | None:
    """A 15-minute signed URL, or None if signing fails.

    A storage hiccup should cost the before/after view, not the whole review,
    which is what an exception here would do.
    """
    if not path:
        return None
    try:
        return await store.signed_url(path, expires_in=900)
    except Exception:  # noqa: BLE001
        logger.warning("could not sign a storage URL", exc_info=True)
        return None


async def _classify_feedback(
    verdict: str | None, text: str | None
) -> sentiment.Classification | None:
    """Classify one submission; a rating with no comment needs no model."""
    if not text:
        return await sentiment.classify(None, verdict=verdict, text=None)  # type: ignore[arg-type]
    async with OpenRouterClient() as client:
        return await sentiment.classify(client, verdict=verdict, text=text)


def feedback_classifier():
    """The classifier as a dependency, so tests can replace it without a network."""
    return _classify_feedback


async def _start_revision(analysis_id: str, tenant_id: str, perspective: str) -> None:
    """Mark the section as being revised, then revise it detached from the request.

    The person who approved the feedback should not wait ten seconds for an
    answer; the analysis page polls while a section shows as pending, and swaps
    the revision in when it lands.
    """
    if not get_settings().revision_enabled:
        return
    try:
        if not await revise.mark_pending(analysis_id, tenant_id, perspective):
            return
    except Exception:  # noqa: BLE001 - the feedback is saved; the revision is extra
        logger.warning("could not start a revision", exc_info=True)
        return
    task = asyncio.create_task(
        revise.revise(analysis_id=analysis_id, tenant_id=tenant_id, perspective=perspective)
    )
    _RUNNING.add(task)
    task.add_done_callback(_RUNNING.discard)


def section_reviser():
    """The revision starter as a dependency, so tests can replace it."""
    return _start_revision


@router.post("/analyses/{analysis_id}/feedback", status_code=status.HTTP_201_CREATED)
async def submit_feedback(
    analysis_id: uuid.UUID,
    body: FeedbackRequest,
    user: CurrentUser = Depends(current_user),
    connection: AsyncConnection = Depends(db),
    classify=Depends(feedback_classifier),
    start_revision=Depends(section_reviser),
) -> dict:
    """Record feedback (FR-12), classify its sentiment, and decide on approval.

    The row is written first, on its own connection so it commits at once:
    neither a slow classifier nor a crash part-way through can lose what
    someone took the time to write. Sentiment and approval follow as an update.

    Both writes go through the service session because the review columns are
    not writable by users at all -- 0008 grants authenticated only the columns a
    person writes -- so a browser talking to the Data API cannot mark its own
    feedback approved. That makes the tenant check here explicit: the analysis
    must be visible through the caller's RLS-scoped connection, and the tenant
    written is the one resolved server-side for this session, never a value
    from the request.

    The response does not say whether the feedback was approved. That is an
    internal review step, not something to report back to its author.
    """
    async with connection.cursor(row_factory=dict_row) as cursor:
        # Another tenant's analysis is invisible here, so this is also the
        # authorisation check. It must run before the service-session write.
        await cursor.execute("select 1 from public.analyses where id = %s", (analysis_id,))
        if await cursor.fetchone() is None:
            raise not_found()

        # Freeze the point being rated as the person saw it: once a section
        # has been revised, its item indexes refer to the revised list.
        item_snapshot = None
        if body.perspective is not None and body.item_index is not None:
            await cursor.execute(
                """
                select coalesce(
                    case when revision_status = 'complete' then revised_items end, items
                ) -> %s ->> 'recommendation' as recommendation
                from public.analysis_sections
                where analysis_id = %s and perspective = %s
                """,
                (body.item_index, analysis_id, body.perspective),
            )
            row = await cursor.fetchone()
            item_snapshot = row["recommendation"] if row else None

    async with service_session() as own:
        async with own.cursor(row_factory=dict_row) as cursor:
            await cursor.execute(
                """
                insert into public.feedback
                    (tenant_id, analysis_id, perspective, item_index, action_rank,
                     verdict, correction, submitted_by, item_snapshot)
                values (%s,%s,%s,%s,%s,%s,%s,%s,%s)
                returning id
                """,
                (
                    user.tenant_id, analysis_id, body.perspective, body.item_index,
                    body.action_rank, body.verdict, body.correction, user.user_id,
                    item_snapshot,
                ),
            )
            feedback_id = str((await cursor.fetchone())["id"])

    outcome = await classify(body.verdict, body.correction)
    approved = False
    if outcome is not None:
        result = outcome.result
        approved = sentiment.decide(result) == "approved"
        async with service_session() as own:
            await own.execute(
                """
                update public.feedback
                set sentiment = %s, sentiment_confidence = %s, sentiment_reason = %s,
                    classified_at = now(), approval_status = %s
                where id = %s
                """,
                (
                    result.sentiment, round(result.confidence, 2), result.reason[:500],
                    sentiment.decide(result), feedback_id,
                ),
            )

    await _audit(connection, user, "feedback.submitted", "analysis", str(analysis_id))
    if approved and revise.triggers_revision(body.perspective, body.verdict, body.correction):
        await start_revision(str(analysis_id), user.tenant_id, body.perspective)
    return {"feedback_id": feedback_id}


@router.get("/feedback")
async def list_feedback(
    approval_status: str = Query("pending", alias="status", pattern="^(pending|approved|rejected)$"),
    limit: int = Query(50, ge=1, le=200),
    user: CurrentUser = Depends(current_user),
    connection: AsyncConnection = Depends(db),
) -> list[dict]:
    """Feedback awaiting review, or already reviewed, with what it refers to.

    Admins see the whole workspace; anyone else sees only their own -- the
    select policy from 0008 decides, so this handler has no role check of its
    own to drift out of step with it.
    """
    async with connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute(
            """
            select f.id, f.analysis_id, f.perspective::text as perspective,
                   f.item_index, f.action_rank, f.verdict::text as verdict,
                   f.correction, f.sentiment, f.sentiment_confidence, f.sentiment_reason,
                   f.approval_status, f.created_at, f.reviewed_at,
                   p.display_name as submitted_by_name,
                   coalesce(f.item_snapshot,
                            case when f.item_index is not null
                                 then s.items -> f.item_index ->> 'recommendation' end) as item_text,
                   aa.action as action_text
            from public.feedback f
            left join public.analysis_sections s
                   on s.analysis_id = f.analysis_id and s.perspective = f.perspective
            left join public.analysis_actions aa
                   on aa.analysis_id = f.analysis_id and aa.rank = f.action_rank
            left join public.profiles p on p.user_id = f.submitted_by
            where f.approval_status = %s
            order by f.created_at desc
            limit %s
            """,
            (approval_status, limit),
        )
        rows = await cursor.fetchall()
    return [
        {**row, "id": str(row["id"]), "analysis_id": str(row["analysis_id"])} for row in rows
    ]


class ReviewRequest(BaseModel):
    decision: str = Field(pattern="^(approved|rejected)$")


@router.post("/feedback/{feedback_id}/review")
async def review_feedback(
    feedback_id: uuid.UUID,
    body: ReviewRequest,
    user: CurrentUser = Depends(current_user),
    connection: AsyncConnection = Depends(db),
    start_revision=Depends(section_reviser),
) -> dict:
    """Approve or reject one piece of feedback (workspace admins only).

    The admin-only update policy is the authorisation: for anyone else the
    update matches no rows. That alone cannot tell "not an admin" from "no such
    feedback", so the admin flag is read only *after* a miss, to choose between
    403 and 404 -- and an admin asking about another workspace's feedback gets
    404, which reveals nothing.
    """
    async with connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute(
            """
            update public.feedback
            set approval_status = %s, reviewed_by = %s, reviewed_at = now()
            where id = %s
            returning id, analysis_id, perspective::text as perspective,
                      verdict::text as verdict, correction
            """,
            (body.decision, user.user_id, feedback_id),
        )
        updated = await cursor.fetchone()
        if updated is None:
            await cursor.execute("select public.is_tenant_admin() as admin")
            if not (await cursor.fetchone())["admin"]:
                raise HTTPException(
                    status.HTTP_403_FORBIDDEN,
                    "Only a workspace administrator can review feedback.",
                )
            raise not_found()

    await _audit(connection, user, f"feedback.{body.decision}", "feedback", str(feedback_id))
    if body.decision == "approved" and revise.triggers_revision(
        updated["perspective"], updated["verdict"], updated["correction"]
    ):
        await start_revision(str(updated["analysis_id"]), user.tenant_id, updated["perspective"])
    return {"id": str(feedback_id), "approval_status": body.decision}


@router.put("/brand")
async def update_brand(
    body: BrandRequest,
    user: CurrentUser = Depends(current_user),
    connection: AsyncConnection = Depends(db),
) -> dict:
    """Update this workspace's brand profile (FR-17, administrators only).

    Authorisation is the database's, not this handler's: the
    brand_identity_admin_write policy requires is_tenant_admin(), so a standard
    user's update matches zero rows. That returning nothing is how we detect the
    refusal -- there is no role check here that could drift out of step with the
    policy.
    """
    async with connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute(
            """
            update public.brand_identity
            set brand_name = %s, tone_of_voice = %s, guidelines = %s,
                colours = %s, fonts = %s, categories = %s, updated_at = now()
            where tenant_id = %s
            returning brand_name
            """,
            (
                body.brand_name, body.tone_of_voice, body.guidelines,
                json.dumps(body.colours), json.dumps(body.fonts),
                json.dumps(body.categories), user.tenant_id,
            ),
        )
        updated = await cursor.fetchone()

    if updated is None:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "Only a workspace administrator can change the brand profile.",
        )

    await _audit(connection, user, "brand.updated", "brand_identity", user.tenant_id)
    return {"brand_name": updated["brand_name"]}


@router.get("/me")
async def get_me(
    user: CurrentUser = Depends(current_user),
    connection: AsyncConnection = Depends(db),
) -> dict:
    """Who the caller is, which workspace they are in, and today's allowance.

    The role is what decides whether the header shows the admin-only feedback
    review link. It is a convenience for the interface, not an authorisation
    check: every admin action is enforced again by row-level security, so a
    client that lies about the role gains nothing.
    """
    async with connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute(
            """
            select p.display_name, p.role::text as role, t.name as workspace,
                   t.daily_analysis_limit,
                   (select count(*) from public.analyses a
                    where a.tenant_id = t.id
                      and a.created_at >= date_trunc('day', now() at time zone 'utc')
                                          at time zone 'utc') as used_today
            from public.profiles p
            join public.tenants t on t.id = p.tenant_id
            where p.user_id = %s
            """,
            (user.user_id,),
        )
        row = await cursor.fetchone()
    if row is None:
        raise not_found()
    return {**row, "email": user.email}


@router.get("/brand")
async def get_brand(
    user: CurrentUser = Depends(current_user),
    connection: AsyncConnection = Depends(db),
) -> dict:
    """This workspace's brand profile (FR-17)."""
    async with connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute(
            """
            select brand_name, logo_path, colours, fonts, tone_of_voice,
                   guidelines, categories
            from public.brand_identity
            """
        )
        row = await cursor.fetchone()
    return row or {}
