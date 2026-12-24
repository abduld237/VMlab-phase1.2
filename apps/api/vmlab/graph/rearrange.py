"""The after-image that only moves what is really there (IMAGE_MODE=rearrange).

The earlier after-image ordered a reset of the whole display. It looked fuller and
tidier, and it was no longer the shop's display: in all eight saved pictures that were
looked at, real items had changed -- another plant, another outfit, six spray bottles
instead of three.

Asking for one move at a time was not enough either: the model draws the moved item
again, and it comes out wider, or with another pattern (25 December 2026, photo 8). What
the model does well is to take something away and continue what was behind it. So that is
all it is asked for. The item is cut out of the photo, and its own pixels are put down at
the new place (vmlab.graph.spots). Every item in the picture is the shop's own photo.

    plan -> one worker per place -> paste
              measure -> take away, cut out, lay down -> check -> keep it, again, or leave it

* `plan` looks at the photo with every point of the review and the standards it names,
  and says which items go where. If the advice itself needs more than moving, it looks for
  a move that eases the same problem. What only something new would help is not drawn. It
  is listed with the reason.
* `measure` looks at the enlarged place: the exact outline of each item, the free space
  where it goes, and where its foot comes down. What does not fit ends here.
* `check` compares the place before and after: same items, nothing cut, standing right, and
  the problem smaller. It says what is wrong, and only that is done again: the outline, the
  edit or the spot.
* Points that need the same items or the same spot share a worker. If the more important
  one turns out to be impossible, the next one gets its turn.
* A place where nothing passes the check stays as it was.
"""

from __future__ import annotations

import asyncio
import base64
import io
import logging
import operator
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from typing import Annotated, Any, Literal, TypedDict

import numpy as np
from langgraph.graph import END, START, StateGraph
from langgraph.types import Send
from PIL import Image, ImageDraw
from pydantic import BaseModel, Field

from vmlab.config import get_settings
from vmlab.graph import spots
from vmlab.graph.nodes.inventory import INVENTORY_MAX_PX, PIXEL_RULE
from vmlab.graph.nodes.team import labels
from vmlab.graph.nodes.visualise import EditedImage, _words, clean_action
from vmlab.graph.spots import Box, Item, Spot
from vmlab.models.openrouter import OpenRouterClient, strict_schema
from vmlab.retrieval.retriever import RetrievedChunk

logger = logging.getLogger(__name__)

# How much of a standard the planner reads, in characters: its rule, not the whole page.
STANDARD_LENGTH = 600
# An edit that is further than this from the photo where nothing should have changed (of
# 255) redrew the scene. The one-change edits of December 2026 were at 4 to 6.
REDRAWN = 15.0
# So often a place is put together and checked, and so many of these with a new edit. The
# others put the item down elsewhere, trace it again or cut it more generously.
TRIES, EDITS = 3, 2
# The longer edge of the enlarged picture that outlines and places are measured on.
MEASURE_EDGE = 1536


# ----------------------------------------------------- the review's points ----


@dataclass(frozen=True)
class Point:
    """One point of the review: what was seen, what to do, and the standards behind it."""

    observation: str
    advice: str
    perspective: str = ""
    sources: tuple[str, ...] = ()
    action: int = 0  # its rank among the top actions, 0 if it is none


_SEVERITY = {"critical": 0, "high": 1, "major": 2, "medium": 3, "low": 4, "monitor": 5}


def points_of(findings: list[dict[str, Any]], actions: list[dict[str, Any]]) -> list[Point]:
    """The top actions, each with the finding it came from, then the other findings.

    `findings` are the specialists' items with their `perspective`. The top actions are
    findings in slightly other words, so an action takes over the finding that shares
    most of its words; otherwise the same change would be planned twice.
    """
    left = sorted(findings, key=lambda item: _SEVERITY.get(str(item.get("severity")), 9))
    points = []
    for action in sorted(actions, key=lambda a: a.get("rank", 9)):
        mine = _words(action["action"])

        def shared(item: dict[str, Any], mine: set[str] = mine) -> float:
            theirs = _words(f"{item['recommendation']} {item['observation']}")
            return len(mine & theirs) / max(1, len(mine))

        source = max(left, key=shared, default=None)
        if source is not None and shared(source) >= 0.5:
            left.remove(source)
        else:
            source = {}
        points.append(Point(
            observation=source.get("observation") or action.get("rationale") or "",
            advice=action["action"],
            perspective=source.get("perspective") or "",
            sources=tuple(dict.fromkeys([
                *(action.get("supporting_rule_ids") or []),
                *(source.get("supporting_rule_ids") or []),
            ])),
            action=action.get("rank", 0),
        ))
    for item in left:
        points.append(Point(
            observation=item["observation"], advice=item["recommendation"],
            perspective=item.get("perspective") or "",
            sources=tuple(item.get("supporting_rule_ids") or []),
        ))
    return points


def standards_of(chunks: list[RetrievedChunk]) -> dict[str, str]:
    """The pages and passages a review used, by the names its findings call them."""
    return {
        name: f"{chunk.heading}: {' '.join(chunk.content.split())[:STANDARD_LENGTH]}"
        for chunk in chunks for name in labels(chunk)
    }


# ------------------------------------------------------------------- plan ----

PLAN_PROMPT = """You prepare the "after" picture of a shop display review. It is the shop's own photograph, rearranged so that the problems the review found become visibly smaller. Items are not drawn: each one is cut out of the photograph, what was behind it is filled in, and its own pixels are put down at another place. So the shop sees its own items, and only their places change.

Work like an experienced visual merchandiser who has nothing but their hands. Whole items can be carried to another place, and what the advice says to remove can be taken away. Nothing can be turned, opened, folded, smoothed, repaired or brought in.

THE REVIEW, the most important point first
{points}

WHAT THE STANDARDS NAMED THERE SAY
{standards}

Answer for EVERY number. Look for what the picture can show in this order:
1. The advice itself, or a part of it that makes sense alone.
2. If the advice needs more than hands: another move that makes the problem under "Seen" visibly smaller. For example, what stands in front is drawn aside instead of turning the thing behind it; a product that gets lost before its backdrop changes places with one that stands out there; items change places so that their heights form a clear step; a single item joins its group; a crowded spot gives an item to an empty one. Such a move follows the standards named, goes against no advice, and makes nothing else worse: no new hole, no blocked view, no crowding.
3. If only something else would help, it is not carried out, but marked in the picture.
Every place is measured afterwards on an enlarged picture, and what does not fit is sorted out there. So if you only doubt whether the room is wide enough or an edge is covered, choose "move".

"move": one to four items go to another place. Each of them
- can be seen whole now: nothing stands in front of any part of it. Only the front edge of its shelf may cover its foot, if there is such an edge at the new place too
- keeps its pose and the side it shows
- goes to a place that can be seen in the photograph, carries it, and is free or becomes free in the same step. It is laid on top of the picture there: it cannot go behind or under something
- moves far enough to be noticed at a glance, at least a quarter of its own width
Items that stand together and keep their arrangement can move as one.

"take_away": the advice itself says that something is removed. Nothing else may disappear.

"not_shown": everything else. It is only marked where it belongs, with why_not
- "adds": only something new would help, such as a ticket, sign, price, stand, riser, panel, light or more stock
- "replaces": something has to be replaced, reprinted, recoloured, repaired or rebuilt
- "turned": something has to be turned, opened, folded, smoothed or stood up
- "hidden": what has to move is clearly covered in part by something else or cut off by the edge of the photograph
- "no_room": the thing is much wider or higher than the free space where it should go
- "unclear": the item or its new place is too small or too dark, or the move too short to be noticed
Show every point that can be shown well. If things stand one behind the other and should be drawn apart, move the one in front: it can be seen whole, and what it covered is then completed.
Each step stands alone. It starts from the photograph as it is, and its order names no other step. If two points need the same items or the same place, or one would undo the other, plan both all the same and name them in not_with: the more important one is tried first, and the other one gets its turn if that turns out to be impossible.

For a point that is shown give
- as_advised: true if the step is the advice or a part of it, false if it is another way to ease the same problem
- items: one entry for each thing that moves or goes, with
  - what: how many, colour, kind and where it stands ("the black fluted planter, the leftmost pot on the upper-left shelf")
  - now: the box around it where it stands now, tight, as {box_rule}
  - new: the box it fills afterwards, in the same form and size. Its lower edge is where the item then touches the surface, and it covers no other item. An empty list if the thing is taken away
- behind: what comes into view where the things stood, judged by what can be seen around them ("the lower right corner of the poster, the dark wall panel and the shelf")
- order: the change in one or two plain sentences: what goes where, on which shelf or surface and next to what. Whoever reads it sees only this part of the photograph, so name neighbours that are there, and no pixels
- caption: for the shop owner, at most 14 words, what was done, in the past tense ("Moved the black planter to the right, clear of the poster")
- gain: for the shop owner, at most 14 words, what is better now ("The poster and the planter can both be seen whole")
- not_with: the numbers of the points whose step cannot be carried out together with this one, usually none
- why_not: empty

For a point that is not shown give
- why_not, and as caption the advice in at most 12 words ("Add a small price ticket below the chair")
- items: one entry for its mark in the picture, with
  - what: the thing it is about, in at most 8 words
  - now: the box around that thing, or for "adds" around the spot where the new thing belongs, no larger than needed
  - new: only if the thing should go somewhere else: the box where the advice wants it, also if it does not fit there. Otherwise an empty list
- as_advised: true, and behind, order, gain, not_with: empty"""


class PlannedItem(BaseModel):
    what: str
    now: list[int]
    new: list[int]


class PlannedPoint(BaseModel):
    point: int = Field(description="The number of the advice")
    how: Literal["move", "take_away", "not_shown"]
    as_advised: bool
    not_with: list[int]
    why_not: Literal["", "adds", "replaces", "turned", "hidden", "no_room", "unclear"]
    items: list[PlannedItem]
    behind: str
    order: str
    caption: str
    gain: str


class PicturePlan(BaseModel):
    points: list[PlannedPoint]


@dataclass(frozen=True)
class Thing:
    """An item of the photo, where it stands and where it goes: nowhere if taken away."""

    what: str
    now: Box
    new: Box | None
    solid: bool = True
    outlines: tuple[tuple[tuple[float, float], ...], ...] = ()  # one for each piece of it


@dataclass(frozen=True)
class Move:
    """A point of the review with the things it is about, and the step that shows it."""

    number: int  # its place in the list of points
    point: Point
    things: tuple[Thing, ...]
    behind: str
    order: str
    caption: str
    gain: str = ""
    as_advised: bool = True  # False: another way to ease the same problem
    not_with: tuple[int, ...] = ()  # points that cannot be shown together with this one
    kind: str = "move"  # or take_away, add, turn, replace: what the page says to do

    @property
    def boxes(self) -> list[Box]:
        return [box for thing in self.things for box in (thing.now, thing.new) if box]

    def collides(self, other: Move) -> bool:
        return (
            other.number in self.not_with or self.number in other.not_with
            or any(_shared(a, b) > 0.03 for a in self.boxes for b in other.boxes)
        )


# What one worker can do at a place, the most important first. The next one gets its turn
# if the one before turns out to be impossible.
Place = list[Move]
# A point that the picture does not show, and why.
Refused = tuple[Move, str]

_KINDS = {"adds": "add", "replaces": "replace", "turned": "turn"}


def box_of(raw: list[int], scale: float, width: int, height: int) -> Box | None:
    if len(raw) != 4:
        return None
    x0, y0, x1, y1 = (value * scale for value in raw)
    box = spots.clip((min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)), width, height)
    return box if box[2] - box[0] >= 8 and box[3] - box[1] >= 8 else None


def not_drawn(move: Move) -> Move:
    """A step that was planned and is not carried out: the page then gives the advice itself.

    If the step was another way than the advice, its arrow would lead somewhere else.
    """
    things = move.things if move.as_advised else tuple(replace(thing, new=None) for thing in move.things)
    return replace(move, caption="", things=things)


def described(move: Move, *, size: tuple[int, int], **more: Any) -> dict[str, Any]:
    """A point as the page shows it: its number, what to do, and where. Every place is in
    percent of the photo, so that the page can lay it over any size of it."""
    def percent(values: Sequence[float], digits: int) -> list[float]:
        return [round(100 * value / size[n % 2], digits) for n, value in enumerate(values)]

    return {
        "n": move.number, "kind": move.kind, "caption": move.caption or move.point.advice,
        "marks": [
            {
                "at": percent(thing.now, 1), "to": percent(thing.new, 1) if thing.new else None,
                # Along this line the thing can be cut out of the photo, to slide to its place.
                "shape": [[percent(point, 2) for point in piece] for piece in thing.outlines]
                if thing.new and thing.outlines else None,
            }
            for thing in move.things
        ],
        "why": move.point.observation, "advice": move.point.advice,
        "perspective": move.point.perspective, "action": move.point.action,
        "sources": list(move.point.sources), **more,
    }


def _size(box: Box) -> int:
    return (box[2] - box[0]) * (box[3] - box[1])


def _shared(a: Box, b: Box) -> float:
    """How much of the smaller box lies in the other."""
    wide, high = min(a[2], b[2]) - max(a[0], b[0]), min(a[3], b[3]) - max(a[1], b[1])
    if wide <= 0 or high <= 0:
        return 0.0
    return wide * high / max(1, min(_size(a), _size(b)))


def _far_enough(thing: Thing) -> bool:
    if thing.new is None:
        return True
    a, b = thing.now, thing.new
    across, down = abs(a[0] + a[2] - b[0] - b[2]) / 2, abs(a[3] - b[3])
    return across >= 0.15 * (a[2] - a[0]) or down >= 0.15 * (a[3] - a[1])


def plan_prompt(points: list[Point], standards: dict[str, str], *, width: int, height: int) -> str:
    lines = []
    for number, point in enumerate(points, 1):
        head = f"{number}. "
        if point.action:
            head += "(one of the three top actions) "
        lines.append(f"{head}Seen: {point.observation}\n   Advice: {point.advice}" + (
            f"\n   Standards: {', '.join(point.sources)}" if point.sources else ""
        ))
    named = [name for point in points for name in point.sources]
    texts = [f"{name}: {standards[name]}" for name in dict.fromkeys(named) if name in standards]
    return PLAN_PROMPT.format(
        points="\n".join(lines), standards="\n".join(texts) or "(none)",
        box_rule=PIXEL_RULE.format(width=width, height=height),
    )


def picture_part(picture: Image.Image, quality: int = 90) -> dict[str, Any]:
    buffer = io.BytesIO()
    picture.save(buffer, "JPEG", quality=quality)
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    return {"type": "image_url", "image_url": {
        "url": f"data:image/jpeg;base64,{encoded}", "detail": "high",
    }}


async def plan_moves(
    client: OpenRouterClient, *, photo: np.ndarray, points: list[Point],
    standards: dict[str, str],
) -> tuple[list[Place], list[Refused], float]:
    """What the picture shows, what it leaves out and why, and what the call cost."""
    settings = get_settings()
    height, width = photo.shape[:2]
    seen = Image.fromarray(photo)
    seen.thumbnail((INVENTORY_MAX_PX, INVENTORY_MAX_PX))
    completion = await client.complete(
        model=settings.reasoning_model,
        messages=[{"role": "user", "content": [
            {"type": "text", "text": plan_prompt(
                points, standards, width=seen.width, height=seen.height
            )},
            picture_part(seen),
        ]}],
        max_tokens=4000 + settings.reasoning_token_headroom,
        json_object=True,
        json_schema=strict_schema(PicturePlan.model_json_schema()),
        schema_name="pictureplan",
        reasoning={"effort": settings.rearrange_effort} if settings.rearrange_effort else None,
    )
    plan = PicturePlan.model_validate(completion.as_json())
    places, left_out = read_plan(
        plan, points, scale=width / seen.width, width=width, height=height,
        limit=settings.rearrange_max_changes,
    )
    return places, left_out, completion.cost_usd


def read_plan(
    plan: PicturePlan, points: list[Point], *, scale: float, width: int, height: int, limit: int
) -> tuple[list[Place], list[Refused]]:
    """The plan in pixels of the photo. What cannot be carried out like that is left out.

    Points that get in each other's way share a place: the more important one is tried first.
    """
    places: list[Place] = []
    left_out: list[Refused] = []
    answered: set[int] = set()
    for planned in sorted(plan.points, key=lambda p: p.point):
        number = planned.point
        if not 1 <= number <= len(points) or number in answered:
            continue
        answered.add(number)
        point = points[number - 1]
        things, reason = [], ""
        for item in planned.items[:4]:
            now, new = (box_of(raw, scale, width, height) for raw in (item.now, item.new))
            if now:
                # The wording of a sign may be named here: the thing is taken away, not drawn.
                gone = planned.how == "take_away"
                things.append(Thing(" ".join(item.what.split()), now, None if gone else new))
        kind = _KINDS.get(planned.why_not) or (
            "take_away" if planned.how == "take_away" else "move" if any(t.new for t in things) else "turn"
        )
        move = Move(
            number=number, point=point, things=tuple(things), behind=clean_action(planned.behind),
            order=" ".join(planned.order.split()), caption=planned.caption.strip(), kind=kind,
            gain=planned.gain.strip(), as_advised=planned.as_advised, not_with=tuple(planned.not_with),
        )
        in_the_way = [place for place in places if any(move.collides(other) for other in place)]
        if planned.how == "not_shown":
            reason = planned.why_not or "unclear"
        elif not things or not move.order or (planned.how == "move" and not all(t.new for t in things)):
            reason = "unclear"
        elif not any(_far_enough(thing) for thing in things):
            reason = "unclear"
        elif len(in_the_way) > 1:
            reason = "conflict"
        elif not in_the_way and len(places) >= limit:
            reason = "enough"
        if reason:
            left_out.append((move if planned.how == "not_shown" else not_drawn(move), reason))
        elif in_the_way:
            in_the_way[0].append(move)
        else:
            places.append([move])
    return places, left_out


# ---------------------------------------------------------------- measure ----

MEASURE_PROMPT = """This is an enlarged part of a photograph of a real shop display. One change is to be shown in it by cutting things out and putting them down in another place, with their own pixels. Nothing is drawn, so every line has to be exact.

The change: {order}
{things}

Go through the things in this order and measure each on this picture. Points are [x, y] and boxes {box_rule}. For each thing give
- whole: true if all of it can be seen: nothing stands in front of any part of it, and no edge of the photograph cuts it off. The front edge of its shelf may cover its foot if there is such an edge at the new place too
- solid: false if one can see through parts of it, as with a plant, a chair, a rack or a wire basket, otherwise true
- outlines: one outline if the thing is in one piece. If it is a group with a gap between its parts, one for each part that stands apart, and together they take in all of the group. Each has 16 to 32 points, clockwise, exactly along the visible edge with everything that belongs to it (contents, handles, straps, labels, leaves), without its shadow and without its neighbours. Put a point on every corner and enough points on every curve
- new: the box it fills afterwards, as large as it is now. Its lower edge lies exactly where things on that surface touch it: compare with its neighbours there. An empty list if the thing is taken away
- fits: true if the thing can be laid down there as it is. It then hides no goods, sign or price that can be seen now, or at most a narrow strip at the side of one. A wall, a curtain, leaves and other decoration may be covered. And it does not have to stand behind something, as under a table whose edge would cross it. What moves away in the same change does not count. If the place that was planned is not like that, put the nearest place that is like that, and still does what the change is about, into "new". If there is none, fits is false. If the thing is taken away, fits is true
- room: [left, right], the free stretch at that new place at the height of the thing: from the edge of the goods, sign or furniture on its left to the edge of the next ones on its right. An empty list if the thing is taken away{again}"""


class Measured(BaseModel):
    whole: bool
    solid: bool
    outlines: list[list[list[int]]]
    new: list[int]
    fits: bool
    room: list[int]


class Measurements(BaseModel):
    things: list[Measured]


def _outlines(
    raw: list[list[list[int]]], scale: float, left: int, top: int, box: Box
) -> tuple[tuple[tuple[float, float], ...], ...]:
    """The outlines in pixels of the photo, or none if they do not belong to the box."""
    pieces = tuple(
        tuple((point[0] * scale + left, point[1] * scale + top) for point in piece)
        for piece in raw
        if len(piece) >= 4 and all(len(point) == 2 and min(point) >= 0 for point in piece)
    )
    if not pieces or len(pieces) < len(raw):
        return ()
    around = _around(pieces)
    alike = min(_size(around), _size(box)) / max(1, _size(around), _size(box))
    return pieces if min(_shared(around, box), alike) > 0.5 else ()


def _around(pieces: Sequence[Sequence[tuple[float, float]]]) -> Box:
    xs, ys = [x for piece in pieces for x, _ in piece], [y for piece in pieces for _, y in piece]
    return round(min(xs)), round(min(ys)), round(max(xs)), round(max(ys))


def _stands(now: Box, at: Box) -> Box:
    """The thing on the foot of `at`, in its own size: an item of the shop does not shrink."""
    wide, high = now[2] - now[0], now[3] - now[1]
    left = round((at[0] + at[2] - wide) / 2)
    return left, at[3] - high, left + wide, at[3]


def _put_in(now: Box, new: Box, room: tuple[float, float]) -> Box | None:
    """Where the thing goes: as large as it is, and free on both sides. None if it does not fit."""
    wide = now[2] - now[0]
    free = room[1] - room[0] - wide
    if free < 0:
        return None
    gap = min(free / 2, 0.06 * wide)
    left, top, right, foot = _stands(now, new)
    by = round(min(max(left, room[0] + gap), room[1] - gap - wide)) - left
    return left + by, top, right + by, foot


async def measure(
    client: OpenRouterClient, *, photo: np.ndarray, move: Move, problem: str = ""
) -> tuple[Move, str, float]:
    """The same move with exact outlines and places, why it cannot be done if so, and the cost."""
    settings = get_settings()
    height, width = photo.shape[:2]
    x0, y0, x1, y1 = spots.grow(spots.around(move.boxes), 0.15, 60, width, height)
    seen = _enlarged(photo[y0:y1, x0:x1], MEASURE_EDGE)
    scale = (x1 - x0) / seen.width

    def at(box: Box) -> list[int]:
        return [round(v / scale) for v in spots.moved(box, (x0, y0, x1, y1))]

    lines = [
        f"{n}. {thing.what}: stands at about {at(thing.now)}, "
        + (f"goes to about {at(thing.new)}" if thing.new else "is taken away")
        for n, thing in enumerate(move.things, 1)
    ]
    text = MEASURE_PROMPT.format(
        order=move.order, things="\n".join(lines), box_rule=PIXEL_RULE.format(width=seen.width, height=seen.height),
        again=f"\n\nAn earlier outline was refused: {problem} Trace it more closely." if problem else "",
    )
    completion = await client.complete(
        model=settings.reasoning_model,
        messages=[{"role": "user", "content": [{"type": "text", "text": text}, picture_part(seen)]}],
        max_tokens=3000 + settings.reasoning_token_headroom,
        json_object=True,
        json_schema=strict_schema(Measurements.model_json_schema()),
        schema_name="picturemeasure",
        reasoning={"effort": settings.rearrange_effort} if settings.rearrange_effort else None,
    )
    found = Measurements.model_validate(completion.as_json()).things
    if len(found) != len(move.things):
        return move, "unclear", completion.cost_usd
    things = []
    for thing, seen_ in zip(move.things, found, strict=True):
        outlines = _outlines(seen_.outlines, scale, x0, y0, thing.now)
        now, new = _around(outlines) if outlines else thing.now, thing.new
        if new:
            if not (seen_.whole and seen_.fits):
                return move, "no_room" if seen_.whole else "hidden", completion.cost_usd
            exact = box_of([round(v) for v in seen_.new], scale, x1 - x0, y1 - y0)
            if exact:
                new = (exact[0] + x0, exact[1] + y0, exact[2] + x0, exact[3] + y0)
            room = (
                (seen_.room[0] * scale + x0, seen_.room[1] * scale + x0)
                if len(seen_.room) == 2 and seen_.room[0] < seen_.room[1] else (0.0, float(width))
            )
            new = _put_in(now, new, room)
            if new is None:
                return move, "no_room", completion.cost_usd
        things.append(Thing(thing.what, now, new, seen_.solid, outlines))
    exact_move = replace(move, things=tuple(things))
    if not any(_far_enough(thing) for thing in things):
        return exact_move, "unclear", completion.cost_usd
    return exact_move, "", completion.cost_usd


# ------------------------------------------------------------------- draw ----

DRAW_PROMPT = """This is a part of a photograph of a real shop display. Take away {what}. It goes completely, with everything that belongs to it, such as contents, handles, straps and labels, and with the shadow it casts. {marks}Show what is behind: {behind}. Continue the surfaces, edges and items that are already around that spot, in the same light and sharpness, and put nothing else there. An item that was partly covered is completed in its own shape and colour, and its label stays blank: write no word, number or price that cannot be read in the photograph.

Keep everything else exactly as it is: every other item, its place, shape and colour, every label, patch and handle on it, all words, prices and signs, the shelves and furniture, the walls, the light, the camera angle and the framing. Add nothing. The result is a photograph, without any drawn line."""


def draw_prompt(move: Move, *, marked: bool, problem: str = "") -> str:
    whats = [clean_action(thing.what) for thing in move.things]  # no wording for it to draw
    if len(whats) == 1:
        what = f"exactly one thing: {whats[0]}"
    else:
        what = f"exactly these {len(whats)} things: " + "; ".join(f"({n}) {w}" for n, w in enumerate(whats, 1))
    marks = ""
    if marked:
        marks = (
            "The red line runs around it; remove the line from the finished photo. " if len(whats) == 1
            else "A red line runs around each; remove the lines from the finished photo. "
        )
    again = f"\n\nAn earlier attempt was refused: {problem} Do it right this time." if problem else ""
    return DRAW_PROMPT.format(
        what=what, marks=marks, behind=move.behind.rstrip(". ") or "the wall and the surface around it"
    ) + again


def draw_marks(things: Sequence[Thing], crop: Box, size: tuple[int, int]) -> bytes:
    """A red line around each thing, on a transparent picture as large as the one that is sent."""
    layer = Image.new("RGBA", size, (0, 0, 0, 0))
    pen = ImageDraw.Draw(layer)
    sx, sy = size[0] / (crop[2] - crop[0]), size[1] / (crop[3] - crop[1])
    line = max(3, round(max(size) / 250))
    for thing in things:
        x0, y0, x1, y1 = thing.now
        for piece in thing.outlines or [((x0, y0), (x1, y0), (x1, y1), (x0, y1))]:
            around = [((x - crop[0]) * sx, (y - crop[1]) * sy) for x, y in piece]
            pen.line([*around, around[0], around[1]], fill=(230, 20, 20, 255), width=line, joint="curve")
    buffer = io.BytesIO()
    layer.save(buffer, "PNG")
    return buffer.getvalue()


@dataclass(frozen=True)
class Drawing:
    """A point carried out: the emptied spot, and the items with the places they go to."""

    move: Move
    spot: Spot
    drift: float  # how far the edit is from the photo where nothing should have changed
    items: tuple[tuple[Item, Box, Box], ...] = ()  # item, now, new

    def fills_more_than(self, other: Drawing) -> bool:
        """Is more than a rim filled in here that `other` left as it was?"""
        return int((self.spot.gone & (other.spot.weight < 0.1)).sum()) >= 20

    def placed(self, boxes: list[Box]) -> Drawing:
        return replace(self, items=tuple(
            (item, now, _stands(now, box)) for (item, now, _), box in zip(self.items, boxes, strict=True)
        ))


def carry_out(photo: np.ndarray, drawings: Sequence[Drawing]) -> np.ndarray:
    """The photo with every spot emptied, and then every item laid down at its new place."""
    canvas = spots.paste(photo, [drawing.spot for drawing in drawings])
    # The ones further back first, so that nearer ones stand in front of them.
    for item, now, new in sorted((i for d in drawings for i in d.items), key=lambda laid: laid[2][3]):
        spots.lay(canvas, item, now, new)
    return canvas


def crop_of(move: Move, photo: np.ndarray) -> Box:
    return spots.crop_around([thing.now for thing in move.things], photo.shape[1], photo.shape[0])


@dataclass(frozen=True)
class Emptied:
    """A part of the photo as the model gave it back: without the things that move or go."""

    crop: Box
    pixels: np.ndarray = field(repr=False)  # as large as the crop

    def takes_in(self, move: Move) -> bool:
        """After a closer look the things can turn out larger than what was sent."""
        x0, y0, x1, y1 = spots.around([thing.now for thing in move.things])
        return self.crop[0] <= x0 and self.crop[1] <= y0 and x1 <= self.crop[2] and y1 <= self.crop[3]


async def take_away(
    client: OpenRouterClient, *, photo: np.ndarray, move: Move, problem: str = ""
) -> tuple[Emptied, str, float]:
    """The part of the photo around the point, edited, with the prompt and the cost."""
    settings = get_settings()
    crop = x0, y0, x1, y1 = crop_of(move, photo)
    # A large place is drawn finer, or what is filled in would look soft beside the photo.
    pixels = min(settings.rearrange_edit_pixels_most, max(settings.rearrange_edit_pixels, (x1 - x0) * (y1 - y0)))
    size = spots.edit_size(x1 - x0, y1 - y0, pixels)
    marks = draw_marks(move.things, crop, size) if settings.rearrange_marks else None
    prompt = draw_prompt(move, marked=marks is not None, problem=problem)
    sent = io.BytesIO()
    part = Image.fromarray(photo[y0:y1, x0:x1]).resize(size, Image.LANCZOS)
    part.save(sent, "JPEG", quality=95, subsampling=0)
    data, _, completion = await client.generate_image(
        model=settings.image_edit_model, prompt=prompt, image_bytes=sent.getvalue(),
        mime_type="image/jpeg", size=f"{size[0]}x{size[1]}", quality=settings.rearrange_quality,
        complexity=settings.rearrange_complexity or None, markup=marks,
    )
    edited = Image.open(io.BytesIO(data)).convert("RGB").resize((x1 - x0, y1 - y0), Image.LANCZOS)
    return Emptied(crop, np.asarray(edited)), prompt, completion.cost_usd


def take_apart(
    photo: np.ndarray, edited: Emptied, move: Move, *, loose: bool = False
) -> Drawing | None:
    """The items cut out and the places they leave emptied. None if one of them is still there.

    With `loose`, bits beside them that went away in the edit are filled in too.
    """
    crop = x0, y0, x1, y1 = edited.crop
    part = photo[y0:y1, x0:x1]
    inside = [spots.moved(thing.now, crop) for thing in move.things]
    edit = spots.fit(part, edited.pixels, inside)
    cuts = []
    for thing, box in zip(move.things, inside, strict=True):
        cut = spots.cut_out(
            part, edit.pixels, box, all_items=inside, solid=thing.solid, loose=loose,
            outlines=[[(x - x0, y - y0) for x, y in piece] for piece in thing.outlines],
        )
        if cut is None:
            return None
        cuts.append(cut)
    spot = spots.empty(part, edit, cuts, crop=crop)
    items = []
    for thing, cut in zip(move.things, cuts, strict=True):
        if thing.new:
            left, top, right, bottom = cut.box
            in_photo = replace(cut, box=(left + x0, top + y0, right + x0, bottom + y0))
            items.append((in_photo, thing.now, thing.new))
    return Drawing(move, spot, edit.drift, tuple(items))


# ------------------------------------------------------------------ check ----

CHECK_PROMPT = """You see the same part of a shop's photograph twice. The first picture, BEFORE, is the real photograph. The second, AFTER, was edited. This is all that was asked for:
{orders}

The shop sells these things, so AFTER must show the very same ones. Go through both pictures slowly. First write down what stands in and around the changed place, item by item with number, shape, colour, pattern and any print, label or patch: "before" for the first picture, "after" for the second.

Then answer strictly:
- same_items: everything in BEFORE is still in AFTER, apart from what the order takes away, and AFTER has nothing that was not there before
- same_number: the number of each kind of item is the same, apart from what the order takes away
- same_look: the moved items, and those next to them, have the same shape, proportions, colour, pattern, material, print and label as before, and the same size compared with their neighbours
- clean: nothing is cut off, doubled, floating, half transparent or grown into something else, no drawn mark is left, no bit of a moved or removed thing remains at its old place, and no word, number or price can be read in AFTER that cannot be read in BEFORE
- done: what was asked for has been done and can be seen without searching for it

Do not mind a slightly different light, shadow, sharpness or grain, or that the surface, wall or item behind a moved item now comes into view.
- problem: if any answer is false, say in one sentence what exactly is wrong. Otherwise leave it empty."""

PLACE_PROMPT = """

This is where the things of the order are, each as {box_rule}. AFTER is just as large.
{things}

They were cut out of BEFORE and put down in AFTER, so look at that place especially.{eases}
- stands: each of them rests on its surface, neither floating nor sunk in, stands at a sensible distance from its neighbours, and covers no other item
- fault: if any answer is false, where the problem is. "old_place": where the thing stood, something else is missing, new or drawn differently now. "left_over": nothing else is wrong there, but a bit of the moved or removed thing is still to be seen. "thing": the moved thing itself is torn, incomplete or distorted, or has bits of its old surroundings on it. "new_place": the thing is whole, but stands in the wrong spot.{idea} Otherwise empty
- better: only for "new_place": for each thing that was moved, in the order above, the box it should fill instead, in the same form. Keep the size it has now unless the size is the mistake. Otherwise an empty list"""


# Only asked about a step that is another way than the advice. If it is the advice itself,
# the picture shows what the review asked for, and that is enough.
EASES = """
- eases: this step is meant to make the following problem smaller: "{problem}" Is it visibly smaller in AFTER, and nothing else worse, with no new hole, crowding or blocked view?"""
IDEA = """ "idea": all of it is carried out well, but the problem did not get smaller."""


class Comparison(BaseModel):
    before: str
    after: str
    same_items: bool
    same_number: bool
    same_look: bool
    clean: bool
    done: bool
    problem: str

    @property
    def fine(self) -> bool:
        return all((self.same_items, self.same_number, self.same_look, self.clean, self.done))


class PlacedComparison(Comparison):
    stands: bool
    fault: Literal["", "old_place", "left_over", "thing", "new_place"]
    better: list[list[int]]

    @property
    def fine(self) -> bool:
        return super().fine and self.stands


class EasedComparison(PlacedComparison):
    eases: bool
    fault: Literal["", "old_place", "left_over", "thing", "new_place", "idea"]

    @property
    def fine(self) -> bool:
        return super().fine and self.eases


def _enlarged(part: np.ndarray, edge: int = 1024) -> Image.Image:
    picture = Image.fromarray(part)
    scale = edge / max(picture.size)
    return picture.resize((round(picture.width * scale), round(picture.height * scale)), Image.LANCZOS)


async def compare(
    client: OpenRouterClient, *, before: np.ndarray, after: np.ndarray, orders: list[str],
    things: Sequence[tuple[str, Box, Box | None]] = (), problem: str = "",
) -> tuple[Comparison, list[Box], float]:
    """Are these the same items, do the moved ones stand right, and is the `problem` smaller?

    `things` are what the order is about, each with its place in `before` and in `after`
    (None if it was taken away). Without a `problem` that is not asked. Both parts are shown
    enlarged. Returns the answer, better places in pixels of the parts if the check has any,
    and the cost.
    """
    settings = get_settings()
    first, second = _enlarged(before), _enlarged(after)
    height, width = before.shape[:2]
    scale = second.width / width
    text, answer = CHECK_PROMPT.format(orders="\n".join(f"- {order}" for order in orders)), Comparison
    if things:
        def at(box: Box | None) -> str:
            return str([round(v * scale) for v in box]) if box else "gone"

        answer = EasedComparison if problem else PlacedComparison
        text += PLACE_PROMPT.format(
            things="\n".join(
                f"{n}. {what}: in BEFORE {at(now)}, in AFTER {at(new)}" for n, (what, now, new) in enumerate(things, 1)
            ),
            box_rule=PIXEL_RULE.format(width=second.width, height=second.height),
            eases=EASES.format(problem=problem) if problem else "", idea=IDEA if problem else "",
        )
    completion = await client.complete(
        model=settings.rearrange_check_model or settings.reasoning_model,
        messages=[{"role": "user", "content": [
            {"type": "text", "text": text},
            {"type": "text", "text": "BEFORE"}, picture_part(first),
            {"type": "text", "text": "AFTER"}, picture_part(second),
        ]}],
        max_tokens=1500 + settings.reasoning_token_headroom,
        json_object=True,
        json_schema=strict_schema(answer.model_json_schema()),
        schema_name="picturecheck",
        reasoning={"effort": settings.rearrange_effort} if settings.rearrange_effort else None,
    )
    seen = answer.model_validate(completion.as_json())
    better: list[Box] = []
    if things and seen.fault == "new_place" and len(seen.better) == sum(1 for _, _, new in things if new):
        boxes = [box_of(raw, 1 / scale, width, height) for raw in seen.better]
        better = [box for box in boxes if box] if all(boxes) else []
    return seen, better, completion.cost_usd


# ------------------------------------------------------------------ graph ----


@dataclass
class Try:
    """One attempt at one point, for whoever wants to look at it: the tests do."""

    number: int
    attempt: int
    view: Box  # the part of the photo that was compared
    things: tuple[Thing, ...] = ()  # as they were measured
    fine: bool = False
    problem: str = ""
    moved_again: bool = False  # only put down elsewhere, without a new edit
    loose: bool = False  # cut more generously
    prompt: str = ""
    verdict: dict[str, Any] = field(default_factory=dict)
    drift: float = 0.0
    draw_seconds: float = 0.0
    check_seconds: float = 0.0
    cost_usd: float = 0.0
    boxes: list[Box] = field(default_factory=list)
    edit: np.ndarray | None = field(default=None, repr=False)
    emptied: np.ndarray | None = field(default=None, repr=False)
    after: np.ndarray | None = field(default=None, repr=False)


class PlaceState(TypedDict, total=False):
    place: Place  # what is still to be tried here, the one at work first
    move: Move  # the one at work, as it was measured
    attempt: int
    edits: int
    loose: bool  # bits beside the thing that went away with it are filled in too
    fault: str
    problem: str
    better: list[Box]
    edited: Emptied
    drawing: Drawing | None
    record: Try
    verdict: Literal["fine", "again", "leave"]
    reason: str  # why the point at work is not shown
    # What the worker hands back. Several workers end at the same time, so all of it adds up.
    drawn: Annotated[list[Drawing], operator.add]
    refused: Annotated[list[tuple[Move, str]], operator.add]
    cost_usd: Annotated[float, operator.add]


class PlaceResult(TypedDict, total=False):
    drawn: Annotated[list[Drawing], operator.add]
    refused: Annotated[list[tuple[Move, str]], operator.add]
    cost_usd: Annotated[float, operator.add]


class PictureState(PlaceResult, total=False):
    places: list[Place]
    left_out: list[Refused]
    result: EditedImage


# A plan made earlier: the places, what is left out, and the seconds it took.
Planned = tuple[list[Place], list[Refused], float]


def build_graph(
    client: OpenRouterClient, *, photo: np.ndarray, points: list[Point],
    standards: dict[str, str], on_try: Callable[[Try], None] | None = None,
    planned: Planned | None = None,
):
    settings = get_settings()
    height, width = photo.shape[:2]
    started = time.monotonic() - (planned[2] if planned else 0.0)

    def left() -> float:
        return settings.rearrange_timeout_seconds - (time.monotonic() - started)

    async def plan(state: PictureState) -> dict:
        if planned:
            places, left_out, cost = planned[0], planned[1], 0.0
        else:
            places, left_out, cost = await asyncio.wait_for(
                plan_moves(client, photo=photo, points=points, standards=standards), left()
            )
        logger.info("after-image plan: %d places for %d points", len(places), len(points))
        return {"places": places, "left_out": left_out, "cost_usd": cost}

    def begin(place: Place) -> dict:
        """A fresh start with the first of what can be done at a place."""
        return {
            "place": place, "move": place[0], "attempt": 1, "edits": 0, "loose": False, "fault": "",
            "problem": "", "better": [], "edited": None, "drawing": None,
        }

    def to_places(state: PictureState):
        """One worker per place."""
        return [Send("place", begin(place)) for place in state["places"]] or "paste"

    def in_time() -> bool:
        return time.monotonic() - started < settings.rearrange_retry_within_seconds

    def verdict(record: Try, *, another: bool) -> str:
        """Keep it, once more if there is a try and time left, or leave the place as it was."""
        if on_try:
            on_try(record)
        if record.fine:
            return "fine"
        return "again" if another and record.attempt < TRIES and in_time() else "leave"

    def view_of(boxes: list[Box]) -> Box:
        return spots.grow(spots.around(boxes), 0.25, 90, width, height)

    async def look_closer(state: PlaceState) -> dict:
        try:
            move, reason, cost = await asyncio.wait_for(
                measure(client, photo=photo, move=state["move"], problem=state["problem"]), left()
            )
        except Exception as exc:  # noqa: BLE001 - then the plan's own boxes have to do
            logger.warning("after-image: measuring %s failed: %s", state["move"].number, exc or type(exc).__name__)
            return {"verdict": "fine"}
        if reason:
            return {"cost_usd": cost, "verdict": "leave", "reason": reason}
        return {"cost_usd": cost, "move": move, "verdict": "fine"}

    async def draw(state: PlaceState) -> dict:
        move, better, edits = state["move"], state["better"], state["edits"]
        fault, loose = state["fault"], state["loose"]
        record = Try(move.number, state["attempt"], view_of(move.boxes), move.things)
        drawing, edited, begun = None, state["edited"], time.monotonic()
        try:
            if better:
                drawing, record.moved_again = state["drawing"].placed(better), True
                # Should it be measured again, that starts from the better place.
                move = replace(move, things=tuple(
                    replace(thing, new=box) for thing, box in zip(move.things, better, strict=True)
                ))
            elif fault == "check":  # the check itself failed, so it is asked again
                drawing = state["drawing"]
            else:
                # A new outline, or a more generous cut, is first tried on the edit there is.
                # If something else is missing or new there, only another edit helps.
                again = fault == "thing" or (fault == "left_over" and not loose)
                if again and edited and edited.takes_in(move):
                    loose = loose or fault == "left_over"
                    drawing = await asyncio.to_thread(take_apart, photo, edited, move, loose=loose)
                    if fault == "left_over" and drawing and not drawing.fills_more_than(state["drawing"]):
                        drawing = None  # the edit left it there
                if drawing is None and edits < EDITS:
                    edits += 1
                    edited, record.prompt, record.cost_usd = await asyncio.wait_for(
                        take_away(client, photo=photo, move=move, problem=state["problem"]), left()
                    )
                    record.edit = edited.pixels
                    drawing = await asyncio.to_thread(take_apart, photo, edited, move, loose=loose)
                if drawing is None:
                    record.problem = "It was not taken away, or not all of it."
                elif drawing.drift > REDRAWN:
                    record.problem = "The rest of the photograph was drawn anew. It has to stay as it is."
        except Exception as exc:  # noqa: BLE001 - one place may fail, the others are still good
            logger.warning("after-image: edit %s failed: %s", move.number, exc or type(exc).__name__)
            record.problem = "It was not finished."
        record.drift, record.loose = drawing.drift if drawing else 0.0, loose
        record.draw_seconds = time.monotonic() - begun
        return {
            "move": move, "drawing": drawing, "edited": edited, "record": record,
            "problem": record.problem, "better": [],
            "fault": "edit" if record.problem else "", "loose": loose, "edits": edits, "cost_usd": record.cost_usd,
            "reason": "changed",
            "verdict": verdict(record, another=edits < EDITS) if record.problem else "fine",
        }

    async def check(state: PlaceState) -> dict:
        move, drawing, record = state["move"], state["drawing"], state["record"]
        record.boxes = [new for _, _, new in drawing.items]
        x0, y0, x1, y1 = view = record.view = view_of([thing.now for thing in move.things] + record.boxes)
        begun, cost, better, fault = time.monotonic(), 0.0, [], ""
        try:
            record.after = (await asyncio.to_thread(carry_out, photo, [drawing]))[y0:y1, x0:x1]
            record.emptied = spots.paste(photo, [drawing.spot])[y0:y1, x0:x1]
            places = record.boxes or [None] * len(move.things)
            seen, better, cost = await asyncio.wait_for(compare(
                client, before=photo[y0:y1, x0:x1], after=record.after, orders=[move.order],
                things=[
                    (thing.what, spots.moved(thing.now, view), new and spots.moved(new, view))
                    for thing, new in zip(move.things, places, strict=True)
                ],
                problem="" if move.as_advised else move.point.observation or move.point.advice,
            ), left())
            record.fine, record.problem, record.verdict = seen.fine, seen.problem, seen.model_dump()
            fault = seen.fault or "old_place"
        except Exception as exc:  # noqa: BLE001 - what could not be checked is not shown
            logger.warning("after-image: check %s failed: %s", move.number, exc or type(exc).__name__)
            record.problem, fault = "It could not be checked.", "check"
        record.check_seconds, record.cost_usd = time.monotonic() - begun, record.cost_usd + cost
        # Only what was wrong is done again. If there is nothing left to try, the place stays.
        new_edit = state["edits"] < EDITS
        another = {
            "new_place": bool(better), "old_place": new_edit, "left_over": new_edit or not state["loose"],
            "idea": False,
        }.get(fault, True)
        return {
            "reason": "no_gain" if fault == "idea" else "changed",
            "verdict": verdict(record, another=another), "problem": record.problem or "It does not match.",
            "fault": fault, "better": [(b[0] + x0, b[1] + y0, b[2] + x0, b[3] + y0) for b in better],
            "cost_usd": cost, "drawn": [drawing] if record.fine else [],
        }

    def retry(state: PlaceState) -> dict:
        return {"attempt": state["attempt"] + 1}

    def leave(state: PlaceState) -> dict:
        """The point is not shown. If something else can be done at this place, that is next."""
        tried, *others = state["place"]
        refused = [(tried, state["reason"])]
        if others and in_time():
            return {**begin(others), "refused": refused, "verdict": "again"}
        return {"refused": refused + [(move, "conflict") for move in others], "verdict": "leave"}

    def keep(state: PlaceState) -> dict:
        return {"refused": [(move, "conflict") for move in state["place"][1:]]}

    worker = StateGraph(PlaceState, output_schema=PlaceResult)
    worker.add_node("measure", look_closer)
    worker.add_node("draw", draw)
    worker.add_node("check", check)
    worker.add_node("retry", retry)
    worker.add_node("leave", leave)
    worker.add_node("keep", keep)
    worker.add_edge(START, "measure")
    worker.add_conditional_edges("measure", lambda s: s["verdict"], {"fine": "draw", "leave": "leave"})
    worker.add_conditional_edges(
        "draw", lambda s: s["verdict"], {"fine": "check", "again": "retry", "leave": "leave"}
    )
    worker.add_conditional_edges(
        "check", lambda s: s["verdict"], {"fine": "keep", "again": "retry", "leave": "leave"}
    )
    worker.add_conditional_edges("retry", lambda s: s["fault"] == "thing", {True: "measure", False: "draw"})
    worker.add_conditional_edges("leave", lambda s: s["verdict"], {"again": "measure", "leave": END})
    worker.add_edge("keep", END)

    async def put_together(state: PictureState) -> dict:
        size, drawn, refused = (width, height), [], list(state.get("refused") or [])
        for drawing in sorted(state.get("drawn") or [], key=lambda drawing: drawing.move.number):
            # Each was checked alone. After measuring, two items could still meet.
            taken = [new for other in drawn for _, _, new in other.items]
            if any(_shared(new, there) > 0.03 for _, _, new in drawing.items for there in taken):
                refused.append((drawing.move, "conflict"))
            else:
                drawn.append(drawing)
        points = []
        for drawing in drawn:
            move, places = drawing.move, [new for _, _, new in drawing.items] or [None] * len(drawing.move.things)
            things = tuple(replace(thing, new=new) for thing, new in zip(move.things, places, strict=True))
            points.append(described(
                replace(move, things=things), size=size, drawn=True, gain=move.gain, as_advised=move.as_advised,
            ))
        for move, reason in [*state["left_out"], *((not_drawn(move), reason) for move, reason in refused)]:
            points.append(described(move, size=size, drawn=False, reason=reason))
        changes = {"size": list(size), "points": sorted(points, key=lambda point: point["n"])}
        return {"result": EditedImage(
            data=await asyncio.to_thread(lambda: spots.lossless(carry_out(photo, drawn))) if drawn else b"",
            mime_type="image/webp",
            cost_usd=state.get("cost_usd", 0.0), model=settings.image_edit_model, changes=changes,
        )}

    graph = StateGraph(PictureState)
    graph.add_node("plan", plan)
    graph.add_node("place", worker.compile())
    graph.add_node("paste", put_together)
    graph.add_edge(START, "plan")
    graph.add_conditional_edges("plan", to_places, ["place", "paste"])
    graph.add_edge("place", "paste")
    graph.add_edge("paste", END)
    return graph.compile()


async def rearrange_display(
    client: OpenRouterClient,
    *,
    photo: bytes,
    findings: list[dict[str, Any]],
    actions: list[dict[str, Any]],
    standards: dict[str, str] | None = None,
    on_try: Callable[[Try], None] | None = None,
    planned: Planned | None = None,
) -> EditedImage:
    """The user's photo with the review's points carried out where that needs nothing new.

    `data` is empty when no point could be shown truthfully; `changes` then still marks
    where in the photo each point belongs. Raises if the plan fails; a place that fails is
    left as it was. A plan that was made earlier (`planned`) is not made again.
    """
    points = points_of(findings, actions)
    if not points:
        raise ValueError("no points to show")
    pixels = await asyncio.to_thread(
        lambda: np.asarray(Image.open(io.BytesIO(photo)).convert("RGB"))
    )
    graph = build_graph(
        client, photo=pixels, points=points, standards=standards or {},
        on_try=on_try, planned=planned,
    )
    final = await graph.ainvoke({"drawn": [], "refused": [], "cost_usd": 0.0})
    return final["result"]
