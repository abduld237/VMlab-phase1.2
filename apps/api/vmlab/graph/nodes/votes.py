"""Three votes on which of the things a quick look noticed are mistakes.

Behind KNOWLEDGE_STRICT_PLAN. In the review as it was, the planner decides this alone,
while it also has twelve issues to choose; it missed two of twelve planted mistakes twice.
Here three calls with that one job look at the photo and its enlarged halves and grade every
line; one that two of them call a mistake is one (the "voting" kind of parallelisation in
LangChain's workflow guide). The grades say which come first when there are more than three.

The votes need the quick look and nothing else, so they run beside the search, in a small
graph of their own inside the retrieval step: LangGraph starts the next step of a graph only
when every node of the one before is done, so as steps of the review itself they would hold
the search up, or the search them.

    quick look -> [search | votes]

Two voters are asked at once, and the third only when they disagree about a line: when they
agree it cannot change the outcome. For the same reason it is asked inside the node and not
by another step, which would wait for the search.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Literal, TypedDict

from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field

from vmlab.config import get_settings
from vmlab.graph import prompts
from vmlab.graph.state import AnalysisState
from vmlab.models.openrouter import OpenRouterClient, strict_schema
from vmlab.retrieval.multimodal import RERANK_PX, Found, Knowledge, halves, look_up

logger = logging.getLogger(__name__)

VOTERS = 3
NEEDED = 2
# The grade from which a voter calls a line a mistake.
MISTAKE = 2
# As many mistakes as the planner may confirm (reasoning.MAX_FAULTS).
MOST = 3


class LineVerdict(BaseModel):
    line: int
    sure: Literal[0, 1, 2, 3]
    seen: str = Field(description="For 1 to 3: what is really there, in a few words. Else empty")


class Ballot(BaseModel):
    lines: list[LineVerdict]


async def vote(
    client: OpenRouterClient, *, pictures: list[str], lines: list[str], voter: int
) -> tuple[dict[int, int], float]:
    """One voter's answer: its grade for each line, and what it cost.

    Each voter gets the lines in another order, so that not all three judge them after
    the same ones.
    """
    turn = voter * len(lines) // VOTERS
    numbered = list(enumerate(lines, 1))
    listed = "\n".join(f"{n}. {line}" for n, line in [*numbered[turn:], *numbered[:turn]])
    answer = await client.complete(
        model=get_settings().knowledge_question_model,
        messages=[{"role": "user", "content": [
            {"type": "text", "text": prompts.VOTE},
            *({"type": "image_url", "image_url": {"url": url}} for url in pictures),
            {"type": "text", "text": f"WHAT STANDS OUT\n{listed}"},
        ]}],
        max_tokens=2500, json_object=True, json_schema=strict_schema(Ballot.model_json_schema()),
        schema_name="ballot", reasoning={"effort": "low"},
    )
    ballot = Ballot.model_validate(answer.as_json())
    return {v.line: v.sure for v in ballot.lines if 1 <= v.line <= len(lines)}, answer.cost_usd


def confirmed(ballots: list[dict[int, int]]) -> tuple[list[int] | None, dict[int, list[int]]]:
    """The lines at least two voters call a mistake, highest grades first, three at most, and
    every line's grades. None when fewer than two voted: that is no vote."""
    if len(ballots) < NEEDED:
        return None, {}
    grades = {n: [ballot.get(n, 0) for ballot in ballots] for n in sorted(set().union(*ballots))}
    lines = [n for n, own in grades.items() if sum(grade >= MISTAKE for grade in own) >= NEEDED]
    plainest = sorted(lines, key=lambda n: (-sum(grades[n]), n))[:MOST]
    return sorted(plainest), {n: own for n, own in grades.items() if any(own)}


def disagree(ballots: list[dict[int, int]]) -> bool:
    """Whether the voters differ on any line about its being a mistake."""
    called = [{n for n, grade in ballot.items() if grade >= MISTAKE} for ballot in ballots]
    return any(own != called[0] for own in called[1:])


async def hold_votes(
    client: OpenRouterClient, *, pictures: list[str], lines: list[str], timeout: float
) -> tuple[list[dict[int, int]], float]:
    """The ballots, and what they cost. One that fails or is late is simply missing."""
    cost = 0.0

    async def one(voter: int) -> dict[int, int] | None:
        nonlocal cost
        try:
            ballot, paid = await asyncio.wait_for(
                vote(client, pictures=pictures, lines=lines, voter=voter), timeout=timeout
            )
        except Exception as exc:  # noqa: BLE001 - two votes are enough
            logger.warning("a vote is missing: %s", exc or type(exc).__name__)
            return None
        cost += paid
        return ballot

    ballots = [b for b in await asyncio.gather(*(one(n) for n in range(NEEDED))) if b is not None]
    if len(ballots) < NEEDED or disagree(ballots):
        ballots += [b for b in [await one(NEEDED)] if b is not None]
    return ballots, cost


class _Beside(TypedDict, total=False):
    lookup: dict[str, Any]
    look_cost: float
    look_ms: int
    found: Found
    ballots: list[dict[int, int]]
    vote_cost: float
    vote_ms: int


async def search_and_vote(
    state: AnalysisState, client: OpenRouterClient, knowledge: Knowledge,
    *, photo_url: str, small_photo_url: str | None,
) -> tuple[Found, dict[str, Any]]:
    """The search of a review and the votes, side by side after one quick look.

    Raises when the quick look or the search fails, as the search alone would. Votes that
    fail or are late only leave the decision to the planner.
    """
    settings = get_settings()
    # The voters get the halves the quick look saw, or the whole photo if it is small.
    sides = await asyncio.to_thread(halves, photo_url)
    pictures = [sides[0][1], *(half for _, _, half in sides)] if sides else [small_photo_url or photo_url]

    async def look(given: _Beside) -> _Beside:
        if given.get("lookup"):
            return {}
        started = time.monotonic()
        wanted, cost = await look_up(client, photo_url=photo_url, small_photo_url=small_photo_url)
        return {
            "lookup": wanted.model_dump(), "look_cost": cost,
            "look_ms": int((time.monotonic() - started) * 1000),
        }

    async def search(given: _Beside) -> _Beside:
        return {"found": await knowledge.find(
            client, photo_url=photo_url, small_photo_url=small_photo_url,
            tenant_id=state.get("tenant_id"), objective=state.get("campaign_objective"),
            lookup=given["lookup"],
        )}

    async def take_votes(given: _Beside) -> _Beside:
        lines = [line for line in given["lookup"].get("stands_out") or [] if line.strip()]
        if not lines:
            return {}
        started = time.monotonic()
        ballots, cost = await hold_votes(
            client, pictures=pictures, lines=lines, timeout=settings.knowledge_vote_timeout_seconds
        )
        return {"ballots": ballots, "vote_cost": cost, "vote_ms": int((time.monotonic() - started) * 1000)}

    graph = StateGraph(_Beside)
    graph.add_node("look", look)
    graph.add_node("search", search)
    graph.add_node("votes", take_votes)
    graph.add_edge(START, "look")
    graph.add_edge("look", "search")
    graph.add_edge("look", "votes")
    graph.add_edge("search", END)
    graph.add_edge("votes", END)
    out = await graph.compile().ainvoke({"lookup": state.get("lookup") or {}})

    found: Found = out["found"]
    found.cost_usd += out.get("look_cost", 0.0) + out.get("vote_cost", 0.0)
    if "look_ms" in out:
        found.timings_ms["questions"] = out["look_ms"]
    if "vote_ms" in out:
        found.timings_ms["votes"] = out["vote_ms"]
    voted, grades = confirmed(out.get("ballots") or [])
    if voted is None and out["lookup"].get("stands_out"):
        found.notes.append("the votes on mistakes were unavailable; the planner decided")
    logger.info("votes on what is a mistake: %s, confirmed %s", grades, voted)
    return found, {"voted": voted, "votes": grades}
