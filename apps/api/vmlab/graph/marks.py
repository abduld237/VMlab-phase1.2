"""The marked photo (IMAGE_MODE=marks): where in the shop's own photo each point belongs.

The photo is never changed and no image model is asked. Every point of the review gets its
number at the thing or the spot it is about. If something should stand elsewhere, an arrow
leads there, and the page can slide the thing over, cut out of the photo along its outline.
So the shop sees its own display rearranged, and nothing in the picture is invented.

    find: one look at the whole photo, all points -> trace: a closer look at each thing that moves

This took the place of an after-image that was to look like a photo. Whatever an item had
covered had to be guessed there: in the test of 25 December 2026 a skirt changed its shape,
and on most photos nothing could be shown at all (docs/after-image-protocol.md). The marks
of the same test were right for all 43 points.
"""

from __future__ import annotations

import asyncio
import io
import logging
from dataclasses import replace
from typing import Any, Literal

import numpy as np
from PIL import Image
from pydantic import BaseModel, Field

from vmlab.config import get_settings
from vmlab.graph import rearrange
from vmlab.graph.nodes.inventory import INVENTORY_MAX_PX, PIXEL_RULE
from vmlab.graph.nodes.visualise import EditedImage
from vmlab.graph.rearrange import Move, Point, Thing
from vmlab.models.openrouter import OpenRouterClient, strict_schema

logger = logging.getLogger(__name__)

# A point is about one thing, sometimes two that change places. More frames only confuse.
MARKS = 3

FIND_PROMPT = """You mark a shop's own photograph so that its owner sees at a glance where each piece of advice belongs. The photograph stays as it is. Numbers, frames and arrows are laid over it, and a thing that should stand elsewhere slides there.

THE ADVICE, the most important first
{points}

Answer for every number:
- kind: what the advice asks for. If it asks for several steps, the one that matters most
  - "move": a thing that can be seen goes to another place that can be seen, even if only a little further. Also if two things change places: then each has its own entry, and goes where the other one stood
  - "take_away": something is removed
  - "add": something new is needed, such as a ticket, a sign, a light, a riser or more stock
  - "turn": a thing keeps its place and is turned, straightened, opened, folded, tidied or tucked in
  - "replace": a thing makes room for a new one, or is repaired, reprinted or cleaned
- caption: the advice in at most 10 words, as an instruction that names the thing ("Slide the price sign left onto the free wall")
- marks: one entry for each thing the advice is about, usually one and never more than {most}. Things that stand together and are treated alike are one entry. Each has
  - what: the thing in at most 10 words, with its colour and where it stands
  - at: the box around it, as {box_rule}. Tight, and around everything of it that can be seen. For "add" it is the spot where the new thing belongs, about as large as the new thing
  - whole: true if all of it can be seen: nothing stands or hangs in front of any part of it, and no edge of the photograph cuts it off
  - to: only for "move": the box the thing fills afterwards, in the size it has now. Go by the words of the advice: on which surface, beside what, on which side. There it stands on its surface or hangs free, covers no other goods and sticks out over no edge. If the advice leaves the place open, take the nearest free one that does what it asks. For every other kind, or if the photograph does not show the place, an empty list

Before you write a box, look at the thing again: is it the right one among several alike, and on the right shelf?"""


class FoundMark(BaseModel):
    what: str
    at: list[int]
    whole: bool
    to: list[int]


class FoundPoint(BaseModel):
    point: int = Field(description="The number of the advice")
    kind: Literal["move", "take_away", "add", "turn", "replace"]
    caption: str
    marks: list[FoundMark]


class FoundPoints(BaseModel):
    points: list[FoundPoint]


def find_prompt(points: list[Point], *, width: int, height: int) -> str:
    return FIND_PROMPT.format(
        points="\n".join(
            f"{number}. Seen: {point.observation}\n   Advice: {point.advice}"
            for number, point in enumerate(points, 1)
        ),
        box_rule=PIXEL_RULE.format(width=width, height=height), most=MARKS,
    )


async def find(
    client: OpenRouterClient, *, photo: np.ndarray, points: list[Point]
) -> tuple[dict[int, FoundPoint], float, float]:
    """What was found for each point, the scale of its boxes to the photo, and the cost."""
    settings = get_settings()
    seen = Image.fromarray(photo)
    seen.thumbnail((INVENTORY_MAX_PX, INVENTORY_MAX_PX))
    completion = await client.complete(
        model=settings.reasoning_model,
        messages=[{"role": "user", "content": [
            {"type": "text", "text": find_prompt(points, width=seen.width, height=seen.height)},
            rearrange.picture_part(seen),
        ]}],
        max_tokens=3000 + settings.reasoning_token_headroom,
        json_object=True,
        json_schema=strict_schema(FoundPoints.model_json_schema()),
        schema_name="marks",
        reasoning={"effort": settings.rearrange_effort} if settings.rearrange_effort else None,
    )
    found: dict[int, FoundPoint] = {}
    for item in FoundPoints.model_validate(completion.as_json()).points:
        if 1 <= item.point <= len(points):
            found.setdefault(item.point, item)
    return found, photo.shape[1] / seen.width, completion.cost_usd


async def trace(client: OpenRouterClient, *, photo: np.ndarray, move: Move) -> tuple[Move, float]:
    """The same step with exact outlines and places, or without outlines if it cannot slide.

    Something that is partly covered would slide as a torso, and what does not fit there
    would lie on top of other goods. Both keep their arrow. A thing that stays keeps its frame.
    """
    going = tuple(thing for thing in move.things if thing.new)
    try:
        exact, reason, cost = await rearrange.measure(
            client, photo=photo, move=replace(move, things=going)
        )
    except Exception as exc:  # noqa: BLE001 - then this one has only its arrow
        logger.warning("marks: tracing point %s failed: %s", move.number, exc or type(exc).__name__)
        return move, 0.0
    if reason:
        return move, cost
    traced = iter(exact.things)
    things = tuple(next(traced) if thing.new else thing for thing in move.things)
    return replace(move, things=things), cost


def sharing_a_spot(moves: list[Move]) -> set[int]:
    """The points whose thing would land on that of a more important one.

    Two pieces of advice can want the same free spot. All at once, only the first one
    slides there. The other one does when somebody looks at it alone.
    """
    taken: list[Thing] = []
    waiting = set()
    for move in moves:
        sliding = [thing for thing in move.things if thing.new and thing.outlines]
        if any(rearrange.shared(a.new, b.new) > 0.1 for a in sliding for b in taken):
            waiting.add(move.number)
        else:
            taken += sliding
    return waiting


async def mark_display(
    client: OpenRouterClient,
    *,
    photo: bytes,
    findings: list[dict[str, Any]],
    actions: list[dict[str, Any]],
) -> EditedImage:
    """Every point of the review with its place in the photo, in `changes`. `data` stays empty.

    Raises if the photo could not be looked at. A thing that cannot be traced keeps its arrow.
    """
    points = rearrange.points_of(findings, actions)
    if not points:
        raise ValueError("no points to mark")
    pixels = await asyncio.to_thread(
        lambda: np.asarray(Image.open(io.BytesIO(photo)).convert("RGB"))
    )
    height, width = pixels.shape[:2]
    found, scale, cost = await find(client, photo=pixels, points=points)

    moves = []
    for number, item in found.items():
        things = []
        for mark in item.marks[:MARKS]:
            at, to = (rearrange.box_of(raw, scale, width, height) for raw in (mark.at, mark.to))
            if at:
                to = to if item.kind == "move" else None
                things.append(Thing(" ".join(mark.what.split()), at, to))
        moves.append(Move(
            number=number, point=points[number - 1], things=tuple(things), behind="",
            order=points[number - 1].advice, caption=" ".join(item.caption.split()), kind=item.kind,
        ))
    # Half of what moves is partly covered. The first look sees that, so no closer one is needed.
    covered = {
        number for number, item in found.items()
        if any(mark.to and not mark.whole for mark in item.marks)
    }
    traced = await asyncio.gather(*(
        trace(client, photo=pixels, move=move) for move in moves
        if move.number not in covered and any(thing.new for thing in move.things)
    ))
    exact = {move.number: move for move, _ in traced}
    moves = [exact.get(move.number, move) for move in sorted(moves, key=lambda move: move.number)]
    alone = sharing_a_spot(moves)
    logger.info("marks: %d of %d points found, %d to move", len(moves), len(points), len(traced))
    return EditedImage(
        data=b"", mime_type="", model=get_settings().reasoning_model,
        cost_usd=cost + sum(paid for _, paid in traced),
        changes={"size": [width, height], "points": [
            rearrange.described(move, size=(width, height), alone=move.number in alone)
            for move in moves
        ]},
    )
