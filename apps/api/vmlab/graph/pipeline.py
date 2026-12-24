"""The analysis graph.

    validate -> extract_evidence -> [retrieve | plan] -> [3 specialists in parallel]
             -> reconcile -> synthesise

Evidence extraction runs once and feeds all three specialists. That was the
design the client endorsed in his 16 July email, and it is also what keeps the
perspectives genuinely distinct: each specialist sees the same facts but only its
own domain's knowledge, so the three outputs differ in substance rather than
being three rewordings of one answer.

Shared evidence has one cost: reasoning from identical facts, three
specialists reach the same conclusion often enough that the client noticed his
report saying one thing three times. The specialists cannot see each other --
that is what running them in parallel means -- so the `plan` stage divides the
display's issues between them before they start, alongside retrieval so it
costs little wall-clock time. `reconcile` remains after the fan-in as the
safety net, and is the only guard if the planner fails.

A multimodal review (2026-12-19, the default) has the same stages in another order:

    [extract_evidence | list objects | search and rerank] -> plan -> [3 specialists]
             -> reconcile -> synthesise

The search starts from the photo itself, so it runs beside the evidence step instead of
after it, and it ends before the plan, so the planner can hold the photo against the
standards' own pages and pictures before it chooses the issues. If the new search fails,
that review carries on with the old search and the old prompts.

With `knowledge_issue_search`, the plan also starts one search (`back_up`) for each issue
that has no page behind it, beside the specialists. How many is only known then, which is
what LangGraph's `Send` is for. The closing check gives the findings the pages it finds.

Image validation happens before the graph, in the API layer, because a rejected
image should never become an analysis row at all.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from vmlab.config import get_settings
from vmlab.graph.nodes import team
from vmlab.graph.nodes.inventory import list_objects
from vmlab.graph.nodes.reasoning import (
    agent_image_url,
    extract_evidence,
    full_photo_url,
    plan_issues,
    run_specialist,
    synthesise,
)
from vmlab.graph.nodes.reconcile import reconcile_findings
from vmlab.graph.priorities import balanced_weights
from vmlab.graph.schemas import AnalysisResult, Perspective
from vmlab.graph.state import AnalysisState
from vmlab.models.openrouter import OpenRouterClient
from vmlab.retrieval.multimodal import RERANK_PX, Knowledge
from vmlab.retrieval.retriever import Retriever

logger = logging.getLogger(__name__)


async def retrieve_knowledge(
    state: AnalysisState, client: OpenRouterClient, retriever: Retriever | None
) -> dict:
    """Stage 2: one domain-filtered query per specialist.

    The query text is built from the evidence rather than the raw user context,
    so retrieval reflects what is actually in the photograph. All three domains
    share a single embedding call -- they ask the same question of different
    corners of the corpus.
    """
    started = time.monotonic()

    if retriever is None:
        logger.warning("no retriever configured; specialists will run unsupported")
        return {
            "retrieved": {p.value: [] for p in Perspective},
            "stage_timings_ms": {"retrieval": 0},
        }

    evidence = state["evidence"]
    query = " ".join(
        part
        for part in [
            evidence.display_type,
            evidence.focal_point,
            evidence.hero_product,
            " ".join(evidence.composition_notes[:3]),
            " ".join(evidence.dominant_colours[:3]),
            state.get("campaign_objective") or "",
        ]
        if part
    )

    embeddings = await client.embed([query])
    vector = embeddings[0]

    # The three searches are independent and each is a round trip to a database
    # in another continent, so running them in sequence pays that cost three
    # times for no reason. The pool allows ten connections; three is safe.
    perspectives = list(Perspective)
    results = await asyncio.gather(
        *(
            retriever.search(
                domain=perspective.value,
                embedding=vector,
                tenant_id=state.get("tenant_id"),
                top_k=get_settings().retrieval_top_k,
                research_quota=get_settings().retrieval_research_quota,
            )
            for perspective in perspectives
        )
    )
    retrieved: dict[str, list] = {
        perspective.value: chunks
        for perspective, chunks in zip(perspectives, results, strict=True)
    }

    total = sum(len(v) for v in retrieved.values())
    logger.info("retrieved %d chunks across %d domains", total, len(retrieved))

    return {
        "retrieved": retrieved,
        "stage_timings_ms": {"retrieval": int((time.monotonic() - started) * 1000)},
    }


async def find_objects(state: AnalysisState, client: OpenRouterClient) -> dict:
    """What is on the display, green, amber or red. Never fails a review."""
    settings = get_settings()
    started = time.monotonic()
    timing = lambda: {"objects": int((time.monotonic() - started) * 1000)}  # noqa: E731
    if not settings.object_list_max:
        return {"objects": []}
    try:
        objects, cost = await asyncio.wait_for(
            list_objects(
                client, photo=state["image_bytes"], mime_type=state.get("mime_type") or "image/jpeg"
            ),
            timeout=settings.object_list_timeout_seconds,
        )
    except Exception as exc:  # noqa: BLE001 - the photo and the record still stand
        logger.warning("object list unavailable: %s", exc or type(exc).__name__)
        return {"objects": [], "errors": ["object list unavailable"], "stage_timings_ms": timing()}
    return {
        "objects": objects,
        "cost_usd": cost,
        "stage_timings_ms": timing(),
        "model_versions": {"objects": settings.object_list_model or settings.reasoning_model},
    }


async def search_knowledge(
    state: AnalysisState, client: OpenRouterClient, knowledge: Knowledge
) -> dict:
    """Stage 2 of a multimodal review: hybrid search, then reranking against the photo.

    If it fails, `multimodal` goes off: the plan step then runs the old search, and every
    later stage uses the old prompts with it.
    """
    started = time.monotonic()
    try:
        found = await knowledge.find(
            client,
            photo_url=full_photo_url(state),
            small_photo_url=agent_image_url(state["image_bytes"], RERANK_PX),
            tenant_id=state.get("tenant_id"),
            objective=state.get("campaign_objective"),
            lookup=state.get("lookup"),
        )
    except Exception:  # noqa: BLE001 - the review must not fail because the search did
        logger.exception("multimodal search failed; this review uses the old search")
        return {
            "multimodal": False,
            "errors": ["multimodal search failed; the earlier search was used"],
            "stage_timings_ms": {"retrieval": int((time.monotonic() - started) * 1000)},
        }
    return {
        "lookup": found.lookup or state.get("lookup") or {},
        # Pages first and the same for everyone; team.pages_of relies on both.
        "retrieved": {p.value: [*found.pages, *found.passages.get(p.value, [])] for p in Perspective},
        "cost_usd": found.cost_usd,
        "errors": found.notes,
        "stage_timings_ms": {
            "retrieval": int((time.monotonic() - started) * 1000), **found.timings_ms
        },
    }


async def back_up(task: dict, client: OpenRouterClient, knowledge: Knowledge) -> dict:
    """Look for the rule behind one issue that has none. Never fails or holds up a review.

    `task` is what `Send` passes: this search's own input, not the review's state.
    """
    started = time.monotonic()
    out: dict[str, Any] = {}
    try:
        page, cost = await asyncio.wait_for(
            knowledge.back_up(
                client, issue=task["issue"], photo_url=task["photo_url"],
                tenant_id=task["tenant_id"], known=task["known"],
            ),
            timeout=get_settings().knowledge_issue_timeout_seconds,
        )
        out["cost_usd"] = cost
        if page is not None:
            out["backing"] = [{"issue": task["issue"], "page": page}]
    except Exception as exc:  # noqa: BLE001 - the issue stays without a page, as before
        logger.warning("no page looked up for an issue: %s", exc or type(exc).__name__)
    out["stage_timings_ms"] = {
        f"issue_search_{task['number']}": int((time.monotonic() - started) * 1000)
    }
    return out


StageCallback = Any  # Callable[[str], Awaitable[None]] | None


async def _announce(on_stage: StageCallback, stage: str) -> None:
    """Report a stage transition, never letting reporting break the analysis."""
    if on_stage is None:
        return
    try:
        await on_stage(stage)
    except Exception:  # noqa: BLE001 - progress reporting is not load-bearing
        logger.warning("could not report stage %s", stage, exc_info=True)


ProgressCallback = Any  # Callable[[str, str, str | None], None] | None


def _note(on_progress: ProgressCallback, step: str, state: str, detail: str | None = None) -> None:
    """Report what one step is doing, never letting reporting break the analysis."""
    if on_progress is None:
        return
    try:
        on_progress(step, state, detail)
    except Exception:  # noqa: BLE001 - progress reporting is not load-bearing
        logger.warning("could not report progress for %s", step, exc_info=True)


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def build_graph(
    client: OpenRouterClient,
    retriever: Retriever | None,
    on_stage: StageCallback = None,
    on_progress: ProgressCallback = None,
    knowledge: Knowledge | None = None,
    prepared: dict | None = None,
) -> Any:
    """Compile the analysis graph with its dependencies bound in.

    `knowledge` makes it a multimodal review (see the module docstring). `prepared` is
    ready-made `evidence`, `objects` and `lookup`, so tests can hold those equal between
    versions.

    LangGraph nodes take only state, so the client and retriever are closed over
    here rather than smuggled through the state dict -- keeping state to plain
    serialisable data is what lets it be checkpointed and logged.

    `on_stage` fires as each stage begins. The UI shows named progress steps
    rather than a spinner (PRD §7.1), and those names have to come from where
    the pipeline actually is -- a timer pretending to be progress would drift
    from reality the moment a stage ran long.
    """
    graph = StateGraph(AnalysisState)

    # `on_progress` is the finer-grained companion to `on_stage`: what each
    # step is doing and what it produced, agent by agent (vmlab.progress).

    async def evidence_node(state: AnalysisState) -> dict:
        await _announce(on_stage, "extracting")
        _note(on_progress, "evidence", "working", "Reading the photo")
        if prepared:
            return {"evidence": prepared["evidence"], "objects": prepared["objects"]}
        out = await extract_evidence(state, client)
        evidence = out.get("evidence")
        if evidence is not None:
            seen = _plural(len(evidence.observations), "observation")
            focus = f", focal point: {evidence.focal_point}" if evidence.focal_point else ""
            _note(on_progress, "evidence", "done", f"{seen}{focus}")
        return out

    async def objects_node(state: AnalysisState) -> dict:
        # No step of its own on screen: it runs beside "Reading the photo" and ends
        # at about the same time.
        return {} if prepared else await find_objects(state, client)

    async def retrieval_node(state: AnalysisState) -> dict:
        await _announce(on_stage, "retrieving")
        _note(on_progress, "retrieve", "working", "Searching the merchandising knowledge base")
        if knowledge is not None:
            out = await search_knowledge(state, client, knowledge)
            found = {c.id: c for chunks in out.get("retrieved", {}).values() for c in chunks}.values()
            pages = [chunk for chunk in found if chunk.kind == "page"]
            pictured = sum(1 for chunk in pages if chunk.image_url)
            if pages:
                _note(
                    on_progress, "retrieve", "done",
                    f"{_plural(len(pages), 'matching page')} of the standards, {pictured} with "
                    f"pictures, and {_plural(len(found) - len(pages), 'guidance excerpt')}",
                )
            return out
        out = await retrieve_knowledge(state, client, retriever)
        total = sum(len(chunks) for chunks in (out.get("retrieved") or {}).values())
        _note(on_progress, "retrieve", "done", f"{_plural(total, 'guidance excerpt')} found")
        return out

    async def plan_node(state: AnalysisState) -> dict:
        # No announcement: it runs alongside retrieval, which already has one.
        _note(
            on_progress, "plan", "working",
            "Comparing the photo with the standards"
            if state.get("multimodal") and any((state.get("retrieved") or {}).values())
            else "Dividing the display's issues between the specialists",
        )
        fallback: dict = {}
        if knowledge is not None and not state.get("multimodal"):
            # The new search failed. The old one needs the evidence, which is here now.
            fallback = await retrieve_knowledge(state, client, retriever)
            total = sum(len(chunks) for chunks in fallback["retrieved"].values())
            _note(on_progress, "retrieve", "done", f"{_plural(total, 'guidance excerpt')} found")
        out = await plan_issues({**state, **fallback}, client)
        out = {**fallback, **out, "stage_timings_ms": {
            **fallback.get("stage_timings_ms", {}), **out.get("stage_timings_ms", {}),
        }}
        issues = sum(len(v) for v in (out.get("assignments") or {}).values())
        if issues:
            _note(on_progress, "plan", "done", f"{_plural(issues, 'issue')} divided between the three")
        else:
            _note(on_progress, "plan", "done", "Specialists work without a plan")
        return out

    async def reconcile_node(state: AnalysisState) -> dict:
        # No stage announcement: the UI has no step for it, and the pipeline is
        # still "reasoning" as far as the person waiting is concerned.
        _note(on_progress, "reconcile", "working", "Checking the three reviews for repeated points")
        out = await reconcile_findings(state, client)
        before = sum(len(f.items) for f in state.get("findings") or [])
        after = sum(len(f.items) for f in out.get("reconciled") or state.get("findings") or [])
        removed = max(before - after, 0)
        _note(
            on_progress, "reconcile", "done",
            f"{_plural(removed, 'repeated point')} removed" if removed else "No repeated points",
        )
        return out

    async def synthesis_node(state: AnalysisState) -> dict:
        await _announce(on_stage, "synthesising")
        _note(on_progress, "synthesise", "working", "Ranking the actions that matter most")
        out = await synthesise(state, client)
        synthesis = out.get("synthesis")
        if synthesis is not None:
            _note(on_progress, "synthesise", "done", f"Top {len(synthesis.actions)} actions chosen")
        return out

    graph.add_node("evidence", evidence_node)
    graph.add_node("retrieve", retrieval_node)
    graph.add_node("plan", plan_node)
    graph.add_node("reconcile", reconcile_node)
    graph.add_node("synthesise", synthesis_node)

    for perspective in Perspective:
        # Bind the perspective per node; a late-binding closure over the loop
        # variable would give all three the same value.
        def make_node(p: Perspective):
            async def node(state: AnalysisState) -> dict:
                # All three fan out together, so the first to start is what the
                # user is waiting on; reporting from each is harmless and avoids
                # a separate co-ordination step.
                await _announce(on_stage, "reasoning")
                chunks = (state.get("retrieved") or {}).get(p.value, [])
                pages = sum(1 for chunk in chunks if chunk.kind == "page")
                excerpts = len(chunks) - pages
                assigned = len((state.get("assignments") or {}).get(p.value, []))
                sources = ["the photo"] if get_settings().specialists_see_image else []
                if pages:
                    sources.append(_plural(pages, "page") + " of the standards")
                sources.append(_plural(excerpts, "guidance excerpt"))
                if assigned:
                    sources.append(_plural(assigned, "assigned issue"))
                _note(on_progress, p.value, "working", "Reviewing " + ", ".join(sources))
                out = await run_specialist(state, client, p)
                items = [item for f in out.get("findings") or [] for item in f.items]
                if items:
                    cited = len({rule for item in items for rule in item.supporting_rule_ids})
                    _note(
                        on_progress, p.value, "done",
                        f"{_plural(len(items), 'point')}, {_plural(cited, 'rule')} cited",
                    )
                else:
                    _note(on_progress, p.value, "failed", "Could not finish this review")
                return out

            return node

        graph.add_node(perspective.value, make_node(perspective))

    graph.add_edge(START, "evidence")
    if knowledge is not None:
        graph.add_node("objects", objects_node)
        graph.add_edge(START, "objects")
        graph.add_edge(START, "retrieve")
        graph.add_edge(["evidence", "objects", "retrieve"], "plan")
        if get_settings().knowledge_issue_search and hasattr(knowledge, "back_up"):
            async def back_up_node(task: dict) -> dict:
                return await back_up(task, client, knowledge)

            def searches(state: AnalysisState) -> list[Send] | str:
                if not state.get("multimodal"):
                    return END
                shared = {
                    "photo_url": agent_image_url(state["image_bytes"], RERANK_PX),
                    "tenant_id": state.get("tenant_id"),
                    "known": [page.id for page in team.pages_of(state)],
                }
                issues = (state.get("unbacked") or [])[: get_settings().knowledge_issue_searches]
                return [
                    Send("back_up", {**shared, "issue": issue, "number": n})
                    for n, issue in enumerate(issues, 1)
                ] or END

            # Beside the three edges to the specialists below, in the same step: reconcile
            # still runs once, when the last of them all is done.
            graph.add_node("back_up", back_up_node)
            graph.add_conditional_edges("plan", searches, ["back_up", END])
            graph.add_edge("back_up", "reconcile")
    else:
        graph.add_edge("evidence", "retrieve")
        graph.add_edge("evidence", "plan")
    # Fan out: all three specialists start once retrieval completes, and fan
    # back in on reconcile rather than straight into synthesis -- LangGraph runs
    # reconcile once, after the last specialist finishes, which is exactly when
    # the full set is first available to compare.
    #
    # Retrieval and the planner run in the same step, so each specialist waits
    # for both: a list of sources makes the edge a join rather than two triggers.
    for perspective in Perspective:
        graph.add_edge("plan" if knowledge is not None else ["retrieve", "plan"], perspective.value)
        graph.add_edge(perspective.value, "reconcile")
    graph.add_edge("reconcile", "synthesise")
    graph.add_edge("synthesise", END)

    return graph.compile()


async def run_analysis(
    *,
    client: OpenRouterClient,
    retriever: Retriever | None,
    image_bytes: bytes,
    mime_type: str = "image/jpeg",
    tenant_id: str | None = None,
    quality_flags: list[str] | None = None,
    display_type: str | None = None,
    campaign_objective: str | None = None,
    hero_product: str | None = None,
    brand_context: dict | None = None,
    priorities: dict[str, int] | None = None,
    guidance: dict[str, list[str]] | None = None,
    timeout_seconds: int | None = None,
    on_stage: StageCallback = None,
    on_progress: ProgressCallback = None,
    knowledge: Knowledge | None = None,
    prepared: dict | None = None,
) -> tuple[AnalysisResult, dict]:
    """Run one analysis end to end.

    Returns the result and a telemetry dict -- per-stage timings, model versions
    and measured cost -- which the caller persists against the analysis row.

    `priorities` is the user's slider mix, keyed by perspective value and
    summing to 100. Omitting it means balanced, which resolves to the depth band
    holding the pipeline's original wording -- so a caller that does not care
    gets the behaviour it had before the mix existed.

    `guidance` is the workspace's approved feedback, keyed by perspective value
    (see `vmlab.feedback.revise.load_guidance`). Omitting it leaves every prompt
    exactly as it was before feedback could shape them.

    `knowledge` is the multimodal knowledge base. Given one, the review uses it and the
    prompts written for it, and `retriever` is the fallback; without one, the review is
    the same as before it existed.
    """
    settings = get_settings()
    compiled = build_graph(
        client, retriever, on_stage, on_progress, knowledge=knowledge, prepared=prepared
    )
    if knowledge is not None:
        # Store only what the planner marks for the specialists, not every prompt.
        client.store_every_prompt = False

    initial: AnalysisState = {
        "image_bytes": image_bytes,
        "mime_type": mime_type,
        "tenant_id": tenant_id,
        "quality_flags": quality_flags or [],
        "display_type": display_type,
        "campaign_objective": campaign_objective,
        "hero_product": hero_product,
        "brand_context": brand_context,
        "priorities": priorities or balanced_weights(),
        "guidance": guidance or {},
        "multimodal": knowledge is not None,
        "lookup": (prepared or {}).get("lookup") or {},
        "retrieved": {},
        "findings": [],
        "backing": [],
        "stage_timings_ms": {},
        "stage_attempts": {},
        "model_versions": {},
        "cost_usd": 0.0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "errors": [],
    }

    started = time.monotonic()
    final = await asyncio.wait_for(
        compiled.ainvoke(initial),
        timeout=timeout_seconds or settings.analysis_timeout_seconds,
    )
    elapsed_ms = int((time.monotonic() - started) * 1000)

    # Found after the plan. Like the pages before it, every section may be revised with them.
    later = [found["page"].id for found in final.get("backing") or []]
    reconciled = final.get("reconciled") or final.get("findings", [])
    result = AnalysisResult(
        evidence=final["evidence"],
        findings=sorted(reconciled, key=lambda f: f.perspective.value),
        synthesis=final["synthesis"],
        low_confidence=bool(final["evidence"].image_quality_notes),
    )

    telemetry = {
        "stage_timings_ms": {**final.get("stage_timings_ms", {}), "total": elapsed_ms},
        "stage_attempts": final.get("stage_attempts", {}),
        "model_versions": final.get("model_versions", {}),
        "cost_usd": round(final.get("cost_usd", 0.0), 6),
        "prompt_tokens": final.get("prompt_tokens", 0),
        "completion_tokens": final.get("completion_tokens", 0),
        "errors": final.get("errors", []),
        # A page shared by all three specialists is listed once.
        "retrieved_chunk_ids": list(dict.fromkeys([
            *(chunk.id for chunks in (final.get("retrieved") or {}).values() for chunk in chunks),
            *later,
        ])),
        "multimodal": bool(final.get("multimodal")),
        "objects": final.get("objects") or [],
        "lookup": final.get("lookup") or {},
        "checks": final.get("checks") or [],
        "pages": [
            {"source": team.name_of(p), "heading": p.heading, "match": p.match}
            for p in team.pages_of(final)
        ],
        "assignments": final.get("assignments") or {},
        "unbacked": final.get("unbacked") or [],
        "backing": [
            {"issue": found["issue"], "source": team.name_of(found["page"]), "id": found["page"].id}
            for found in final.get("backing") or []
        ],
        "faults": final.get("faults") or [],
        "first_look": final.get("first_look") or [],
        "strength": final.get("strength") or "",
        "corrections": final.get("corrections") or [],
        # Keyed by perspective as well as flattened, because each specialist's
        # section records the chunks that specialist actually saw. The persist
        # layer reads this key; without it the audit columns were written empty
        # on every analysis, and the whole point of them is being able to prove
        # after the fact which knowledge a tenant's result was built from.
        "evidence_refs": {
            domain: list(dict.fromkeys([*(chunk.id for chunk in chunks), *later]))
            for domain, chunks in (final.get("retrieved") or {}).items()
        },
    }
    return result, telemetry
