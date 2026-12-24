"""The after-image that only moves what is really there (IMAGE_MODE=rearrange).

The earlier after-image ordered a reset of the whole display. It looked fuller and
tidier, and it was no longer the shop's display: in all eight saved pictures that were
looked at, real items had changed -- another plant, another outfit, six spray bottles
instead of three. The order caused it. Asked for one change, the same model changes 3%
of a photo instead of 43%.

So the review's advice is shown as a few small moves, and nothing reaches the picture
unchecked:

    plan -> one worker per place -> paste
              draw -> check -> (draw once more) -> keep it, or leave the place as it was

* `plan` looks at the photo with every point of the review and the standards it names,
  and chooses points that only need moving, turning, regrouping or taking away. Points
  that would add or replace something are not drawn. They are listed with the reason.
* `draw` sends one part of the photo to the image model with one order.
* `check` compares that part before and after: same items, same number, same look.
* `paste` puts only the changed spots into the photo (vmlab.graph.spots). Everything
  else is the original, pixel by pixel.
"""

from __future__ import annotations

import asyncio
import base64
import io
import logging
import operator
import time
from collections.abc import Callable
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
from vmlab.graph.nodes.visualise import EditedImage, _words, clean_action
from vmlab.graph.spots import Box, Spot
from vmlab.models.openrouter import OpenRouterClient, strict_schema

logger = logging.getLogger(__name__)

# An edit that changed less than this share of its place did nothing.
NOTHING = 0.02
# An edit that is further than this from the photo where nothing should have changed (of
# 255) redrew the scene. The one-change edits of December 2026 were at 4 to 6.
REDRAWN = 15.0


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


# ------------------------------------------------------------------- plan ----

PLAN_PROMPT = """You prepare the "after" picture of a shop display review. It is the shop's own photograph with some of the review's advice carried out, only by moving things that are already in it. The shop must recognise every item as its own: nothing is added, exchanged or restyled.

THE ADVICE, the most important first
{points}

WHAT THE STANDARDS NAMED THERE SAY
{standards}

Answer for EVERY number whether and how the picture can show it.

It CAN be shown when it only asks for things in the photograph to be
- moved to a place that can be seen in the photograph, is large enough, carries them and is free or becomes free in the same step ("move")
- turned or straightened where they stand, if the side that then faces the camera can be seen now, on this item or on an identical one ("turn")
- put in another order or spacing, two to six items on one surface ("regroup")
- taken away, because the advice itself says so ("take_away")

It can NOT be shown ("not_shown") when
- it adds something that is not in the photograph, such as a ticket, sign, price, label, stand, riser, panel, light, more stock or another product: why_not "adds"
- it replaces, reprints, recolours, repairs or rebuilds something: why_not "replaces"
- it needs a front, print or part that nobody can see in the photograph: why_not "hidden"
- the item or its new place is too small, too dark or too unclear to show the change: why_not "unclear"
- it moves the same items as a more important point, or undoes it: why_not "conflict"
If only one part of the advice can be shown truthfully, show that part.

Show at most {limit} points: the most important first, and between equals the one that is easiest to see.

For a point that is shown give
- items: exactly which items move: how many, colour, kind, and where they stand
- now: the box around these items where they stand now, tight, as {box_rule}
- new: the box they fill afterwards, in the same form. It has the size of "now", larger or smaller only if they come nearer or go further away, and it rests on a surface. For "turn" and "take_away" it is the same as "now".
- order: one to three plain sentences for a photo retoucher who sees only this part of the photograph: which items, where they go, next to what, and what then comes into view where they stood. Say how far with things in the picture ("until its left edge is clear of the poster"), not in centimetres.
- caption: for the shop owner, at most 14 words, what was done, in the past tense ("Moved the black planter to the right, clear of the poster")
- why_not: empty

For a point that is not shown give
- why_not, and as caption the advice in at most 12 words ("Add a small price ticket below the chair")
- now: the box of the place it concerns, or an empty list if it cannot be pointed at
- items, order: empty. new: an empty list"""


class PlannedPoint(BaseModel):
    point: int = Field(description="The number of the advice")
    how: Literal["move", "turn", "regroup", "take_away", "not_shown"]
    why_not: Literal["", "adds", "replaces", "hidden", "unclear", "conflict"]
    items: str
    now: list[int]
    new: list[int]
    order: str
    caption: str


class PicturePlan(BaseModel):
    points: list[PlannedPoint]


@dataclass(frozen=True)
class Move:
    """A planned point that is drawn, with its boxes in pixels of the photo."""

    number: int  # the point's place in the list of points
    point: Point
    how: str
    items: str
    order: str
    caption: str
    now: Box
    new: Box

    @property
    def zones(self) -> list[Box]:
        return [self.now] if self.new == self.now else [self.now, self.new]


@dataclass(frozen=True)
class Place:
    """One part of the photo that is edited in one go, with the moves that meet in it."""

    moves: tuple[Move, ...]
    crop: Box
    others: tuple[Box, ...] = ()  # zones that belong to other places


def _box(raw: list[int], scale: float, width: int, height: int) -> Box | None:
    if len(raw) != 4:
        return None
    x0, y0, x1, y1 = (value * scale for value in raw)
    box = spots.clip((min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)), width, height)
    return box if box[2] - box[0] >= 8 and box[3] - box[1] >= 8 else None


def _zones(move: Move, width: int, height: int) -> list[Box]:
    return [spots.grow(box, 0.08, 10, width, height) for box in move.zones]


def places_of(moves: list[Move], width: int, height: int) -> list[Place]:
    """The moves in groups: two that share a part of the photo are drawn together."""
    groups: list[list[Move]] = []
    for move in moves:
        mine = _zones(move, width, height)
        joined, apart = [move], []
        for group in groups:
            theirs = [zone for other in group for zone in _zones(other, width, height)]
            if any(spots.touch(a, b) for a in mine for b in theirs):
                joined = [*group, *joined]
            else:
                apart.append(group)
        groups = [*apart, joined]
    groups = [sorted(group, key=lambda m: m.number) for group in groups]
    groups.sort(key=lambda group: group[0].number)
    zones = [[z for move in group for z in _zones(move, width, height)] for group in groups]
    return [
        Place(
            moves=tuple(group),
            crop=spots.crop_around(zones[n], width, height),
            others=tuple(z for m, other in enumerate(zones) if m != n for z in other),
        )
        for n, group in enumerate(groups)
    ]


def plan_prompt(
    points: list[Point], standards: dict[str, str], *, width: int, height: int, limit: int
) -> str:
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
        points="\n".join(lines), standards="\n".join(texts) or "(none)", limit=limit,
        box_rule=PIXEL_RULE.format(width=width, height=height),
    )


def _picture_part(picture: Image.Image, quality: int = 90) -> dict[str, Any]:
    buffer = io.BytesIO()
    picture.save(buffer, "JPEG", quality=quality)
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    return {"type": "image_url", "image_url": {
        "url": f"data:image/jpeg;base64,{encoded}", "detail": "high",
    }}


async def plan_moves(
    client: OpenRouterClient, *, photo: np.ndarray, points: list[Point],
    standards: dict[str, str],
) -> tuple[list[Move], list[dict[str, Any]], float]:
    """What the picture shows, what it leaves out and why, and what the call cost."""
    settings = get_settings()
    height, width = photo.shape[:2]
    seen = Image.fromarray(photo)
    seen.thumbnail((INVENTORY_MAX_PX, INVENTORY_MAX_PX))
    completion = await client.complete(
        model=settings.reasoning_model,
        messages=[{"role": "user", "content": [
            {"type": "text", "text": plan_prompt(
                points, standards, width=seen.width, height=seen.height,
                limit=settings.rearrange_max_changes,
            )},
            _picture_part(seen),
        ]}],
        max_tokens=4000 + settings.reasoning_token_headroom,
        json_object=True,
        json_schema=strict_schema(PicturePlan.model_json_schema()),
        schema_name="pictureplan",
        reasoning={"effort": settings.rearrange_effort} if settings.rearrange_effort else None,
    )
    plan = PicturePlan.model_validate(completion.as_json())
    moves, left_out = read_plan(
        plan, points, scale=width / seen.width, width=width, height=height,
        limit=settings.rearrange_max_changes,
    )
    return moves, left_out, completion.cost_usd


def read_plan(
    plan: PicturePlan, points: list[Point], *, scale: float, width: int, height: int, limit: int
) -> tuple[list[Move], list[dict[str, Any]]]:
    moves: list[Move] = []
    left_out: list[dict[str, Any]] = []
    answered: set[int] = set()
    for planned in sorted(plan.points, key=lambda p: p.point):
        number = planned.point
        if not 1 <= number <= len(points) or number in answered:
            continue
        answered.add(number)
        point = points[number - 1]
        now = _box(planned.now, scale, width, height)
        new = now if planned.how in ("turn", "take_away") else _box(planned.new, scale, width, height)
        if planned.how == "not_shown":
            reason = planned.why_not or "unclear"
        elif now is None or new is None or not planned.order.strip():
            reason = "unclear"
        elif len(moves) >= limit:
            reason = "enough"
        else:
            moves.append(Move(
                number=number, point=point, how=planned.how, items=planned.items.strip(),
                order=clean_action(planned.order), caption=planned.caption.strip(), now=now, new=new,
            ))
            continue
        left_out.append(_left_out(number, point, planned.caption, reason, now, width, height))
    return moves, left_out


# ------------------------------------------------------------------- draw ----

DRAW_PROMPT = """This is a part of a photograph of a real shop display. {orders}
{marks}
The items that move are real products of this shop and must stay the very same ones: the same number, shape, size, colour, pattern, print, label and material. Move them, do not redesign them. Where they stood, continue the surface and background that are already around that spot, and put nothing else there.

Keep everything else exactly as it is: every other item and its place, all words, prices and signs, the shelves and furniture, the walls, the light, the camera angle and the framing. Add nothing: no product, sign, ticket, prop or person. The result is a photograph, without any drawn line, circle or arrow."""

_COLOURS = {"red": (230, 20, 20), "blue": (20, 80, 240), "yellow": (250, 200, 0), "green": (0, 160, 60)}


def draw_prompt(moves: list[Move], *, marked: bool, problem: str = "") -> str:
    if len(moves) == 1:
        orders = f"Make exactly one change: {moves[0].order}"
    else:
        steps = "\n".join(f"{n}. {move.order}" for n, move in enumerate(moves, 1))
        orders = f"Make exactly these {len(moves)} changes:\n{steps}"
    marks = ""
    if marked:
        lines = []
        for move, colour in zip(moves, _COLOURS, strict=False):
            what = {
                "take_away": f"The {colour} box marks what is taken away.",
                "turn": f"The {colour} box marks what is turned.",
            }.get(move.how) or (
                f"The {colour} box marks what moves, and the {colour} arrow ends where it goes."
            )
            lines.append(what)
        marks = "\n" + " ".join(lines) + " Remove these marks from the finished photo.\n"
    again = f"\n\nAn earlier attempt was refused: {problem} Do it right this time." if problem else ""
    return DRAW_PROMPT.format(orders=orders, marks=marks) + again


def draw_marks(moves: list[Move], crop: Box, size: tuple[int, int]) -> bytes:
    """Boxes and arrows on a transparent picture as large as the one that is sent."""
    layer = Image.new("RGBA", size, (0, 0, 0, 0))
    pen = ImageDraw.Draw(layer)
    sx, sy = size[0] / (crop[2] - crop[0]), size[1] / (crop[3] - crop[1])
    line = max(4, round(max(size) / 200))
    for move, colour in zip(moves, _COLOURS.values(), strict=False):
        now, new = ([
            box[0] * sx, box[1] * sy, box[2] * sx, box[3] * sy,
        ] for box in (spots.moved(move.now, crop), spots.moved(move.new, crop)))
        pen.rectangle(now, outline=(*colour, 255), width=line)
        if move.new == move.now:
            continue
        start = np.array([(now[0] + now[2]) / 2, (now[1] + now[3]) / 2])
        end = np.array([(new[0] + new[2]) / 2, (new[1] + new[3]) / 2])
        way = end - start
        length = float(np.hypot(*way))
        if length < 6 * line:
            continue
        way = way / length
        head = min(6 * line, length / 2)
        side = np.array([-way[1], way[0]])
        base = end - way * head
        pen.line([*start, *base], fill=(*colour, 255), width=line)
        pen.polygon(
            [tuple(end), tuple(base + side * head / 2), tuple(base - side * head / 2)],
            fill=(*colour, 255),
        )
    buffer = io.BytesIO()
    layer.save(buffer, "PNG")
    return buffer.getvalue()


@dataclass
class Try:
    """One attempt at one place, for whoever wants to look at it: the tests do."""

    moves: list[int]
    attempt: int
    crop: Box
    fine: bool = False
    problem: str = ""
    prompt: str = ""
    verdict: dict[str, Any] = field(default_factory=dict)
    changed: float = 0.0
    drift: float = 0.0
    draw_seconds: float = 0.0
    check_seconds: float = 0.0
    cost_usd: float = 0.0
    edit: np.ndarray | None = field(default=None, repr=False)
    after: np.ndarray | None = field(default=None, repr=False)


async def draw_place(
    client: OpenRouterClient, *, photo: np.ndarray, place: Place, problem: str = ""
) -> tuple[Spot, np.ndarray, str, float]:
    """One edit of one part of the photo, reduced to the spots that were meant to change."""
    settings = get_settings()
    height, width = photo.shape[:2]
    x0, y0, x1, y1 = place.crop
    part = photo[y0:y1, x0:x1]
    size = spots.edit_size(x1 - x0, y1 - y0, settings.rearrange_edit_pixels)
    moves = list(place.moves)
    marks = draw_marks(moves, place.crop, size) if settings.rearrange_marks else None
    prompt = draw_prompt(moves, marked=marks is not None, problem=problem)
    sent = io.BytesIO()
    Image.fromarray(part).resize(size, Image.LANCZOS).save(sent, "JPEG", quality=95, subsampling=0)
    data, _, completion = await client.generate_image(
        model=settings.image_edit_model, prompt=prompt, image_bytes=sent.getvalue(),
        mime_type="image/jpeg", size=f"{size[0]}x{size[1]}", quality=settings.rearrange_quality,
        complexity=settings.rearrange_complexity or None, markup=marks,
    )

    def lay_over() -> tuple[Spot, np.ndarray]:
        edited = Image.open(io.BytesIO(data)).convert("RGB")
        edit = np.asarray(edited.resize((x1 - x0, y1 - y0), Image.LANCZOS))
        zones = [spots.moved(z, place.crop) for m in moves for z in _zones(m, width, height)]
        others = [spots.moved(z, place.crop) for z in place.others if spots.touch(z, place.crop)]
        return spots.take_over(part, edit, crop=place.crop, zones=zones, others=others), edit

    spot, edit = await asyncio.to_thread(lay_over)
    return spot, edit, prompt, completion.cost_usd


# ------------------------------------------------------------------ check ----

CHECK_PROMPT = """You see the same part of a shop's photograph twice. The first picture, BEFORE, is the real photograph. The second, AFTER, was edited. This is all that was asked for:
{orders}

The shop sells these things, so AFTER must show the very same ones. Go through both pictures slowly. First write down what stands in and around the changed place, item by item with number, shape, colour, pattern and any print that can be read: "before" for the first picture, "after" for the second.

Then answer strictly:
- same_items: everything in BEFORE is still in AFTER, apart from what the order takes away, and AFTER has nothing that was not there before
- same_number: the number of each kind of item is the same, apart from what the order takes away
- same_look: the moved items, and those next to them, have the same shape, proportions, colour, pattern, material, print and label as before, and the same size compared with their neighbours
- clean: nothing is cut off, doubled, floating, half transparent or grown into something else, and no drawn mark is left
- done: what was asked for has been done and can be seen without searching for it

Do not mind a slightly different light, shadow, sharpness or grain, or that the surface, wall or item behind a moved item now comes into view.
- problem: if any answer is false, say in one sentence what exactly is wrong. Otherwise leave it empty."""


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


def _enlarged(part: np.ndarray, edge: int = 1024) -> Image.Image:
    picture = Image.fromarray(part)
    scale = edge / max(picture.size)
    return picture.resize((round(picture.width * scale), round(picture.height * scale)), Image.LANCZOS)


async def compare(
    client: OpenRouterClient, *, before: np.ndarray, after: np.ndarray, orders: list[str]
) -> tuple[Comparison, float]:
    """Are these the same items? Both parts are shown enlarged."""
    settings = get_settings()
    completion = await client.complete(
        model=settings.rearrange_check_model or settings.reasoning_model,
        messages=[{"role": "user", "content": [
            {"type": "text", "text": CHECK_PROMPT.format(orders="\n".join(f"- {o}" for o in orders))},
            {"type": "text", "text": "BEFORE"}, _picture_part(_enlarged(before)),
            {"type": "text", "text": "AFTER"}, _picture_part(_enlarged(after)),
        ]}],
        max_tokens=1500 + settings.reasoning_token_headroom,
        json_object=True,
        json_schema=strict_schema(Comparison.model_json_schema()),
        schema_name="picturecheck",
        reasoning={"effort": settings.rearrange_effort} if settings.rearrange_effort else None,
    )
    return Comparison.model_validate(completion.as_json()), completion.cost_usd


# ------------------------------------------------------------------ graph ----


class PlaceState(TypedDict, total=False):
    place: Place
    attempt: int
    problem: str
    spot: Spot | None
    record: Try
    verdict: Literal["fine", "again", "leave"]
    # What the worker hands back. Several workers end at the same time, so all of it adds up.
    drawn: Annotated[list[tuple[Place, Spot]], operator.add]
    refused: Annotated[list[Move], operator.add]
    cost_usd: Annotated[float, operator.add]


class PlaceResult(TypedDict, total=False):
    drawn: Annotated[list[tuple[Place, Spot]], operator.add]
    refused: Annotated[list[Move], operator.add]
    cost_usd: Annotated[float, operator.add]


class PictureState(PlaceResult, total=False):
    places: list[Place]
    left_out: list[dict[str, Any]]
    result: EditedImage


def _percent(box: Box, width: int, height: int) -> list[float]:
    """[left, top, right, bottom] in percent of the photo, as the page places its dots."""
    x0, y0, x1, y1 = box
    return [
        round(100 * x0 / width, 1), round(100 * y0 / height, 1),
        round(100 * x1 / width, 1), round(100 * y1 / height, 1),
    ]


def _described(point: Point) -> dict[str, Any]:
    return {
        "why": point.observation, "advice": point.advice, "perspective": point.perspective,
        "action": point.action, "sources": list(point.sources),
    }


def _left_out(
    number: int, point: Point, caption: str, reason: str, box: Box | None, width: int, height: int
) -> dict[str, Any]:
    return {
        "point": number, "caption": caption.strip() or point.advice, "reason": reason,
        "box": _percent(box, width, height) if box else None, **_described(point),
    }


def build_graph(
    client: OpenRouterClient, *, photo: np.ndarray, source: bytes, points: list[Point],
    standards: dict[str, str], on_try: Callable[[Try], None] | None = None,
):
    settings = get_settings()
    height, width = photo.shape[:2]
    started = time.monotonic()

    def left() -> float:
        return settings.rearrange_timeout_seconds - (time.monotonic() - started)

    async def plan(state: PictureState) -> dict:
        moves, left_out, cost = await asyncio.wait_for(
            plan_moves(client, photo=photo, points=points, standards=standards), left()
        )
        logger.info("after-image plan: %d of %d points drawn", len(moves), len(points))
        return {"places": places_of(moves, width, height), "left_out": left_out, "cost_usd": cost}

    def to_places(state: PictureState):
        return [
            Send("place", {"place": place, "attempt": 1}) for place in state["places"]
        ] or "paste"

    def verdict(record: Try) -> str:
        """Keep it, once more if there is a try and time left, or leave the place as it was."""
        if on_try:
            on_try(record)
        if record.fine:
            return "fine"
        in_time = time.monotonic() - started < settings.rearrange_retry_within_seconds
        return "again" if record.attempt < 2 and in_time else "leave"

    async def draw(state: PlaceState) -> dict:
        place = state["place"]
        record = Try([m.number for m in place.moves], state["attempt"], place.crop)
        spot, begun = None, time.monotonic()
        try:
            spot, record.edit, record.prompt, record.cost_usd = await asyncio.wait_for(
                draw_place(client, photo=photo, place=place, problem=state.get("problem", "")), left()
            )
            record.after, record.changed, record.drift = spot.pixels, spot.changed, spot.drift
            if spot.changed < NOTHING:
                record.problem = "Nothing changed. The change has to be easy to see."
            elif spot.drift > REDRAWN:
                record.problem = "The rest of the photograph was drawn anew. Only the change may differ."
        except Exception as exc:  # noqa: BLE001 - one place may fail, the others are still good
            logger.warning("after-image: edit %s failed: %s", record.moves, exc or type(exc).__name__)
            record.problem = "It was not finished."
        record.draw_seconds = time.monotonic() - begun
        return {
            "spot": spot, "record": record, "problem": record.problem, "cost_usd": record.cost_usd,
            "verdict": verdict(record) if record.problem else "fine",
        }

    async def check(state: PlaceState) -> dict:
        place, spot, record = state["place"], state["spot"], state["record"]
        x0, y0, x1, y1 = place.crop
        zones = [spots.moved(z, place.crop) for m in place.moves for z in _zones(m, width, height)]
        vx0, vy0, vx1, vy1 = spots.grow(spots.around(zones), 0.2, 48, x1 - x0, y1 - y0)
        begun, cost = time.monotonic(), 0.0
        try:
            seen, cost = await asyncio.wait_for(compare(
                client, before=photo[y0:y1, x0:x1][vy0:vy1, vx0:vx1],
                after=spot.pixels[vy0:vy1, vx0:vx1], orders=[move.order for move in place.moves],
            ), left())
            record.fine, record.problem, record.verdict = seen.fine, seen.problem, seen.model_dump()
        except Exception as exc:  # noqa: BLE001 - what could not be checked is not shown
            logger.warning("after-image: check %s failed: %s", record.moves, exc or type(exc).__name__)
            record.problem = "It could not be checked."
        record.check_seconds, record.cost_usd = time.monotonic() - begun, record.cost_usd + cost
        return {
            "verdict": verdict(record), "problem": record.problem or "It does not match.",
            "cost_usd": cost, "drawn": [(place, spot)] if record.fine else [],
        }

    def retry(state: PlaceState) -> dict:
        """The second try. Moves that were drawn together are cut down to the most important."""
        place = state["place"]
        dropped = list(place.moves[1:])
        if dropped:
            alone = places_of([place.moves[0]], width, height)[0]
            place = replace(alone, others=place.others)
        return {"place": place, "attempt": state["attempt"] + 1, "refused": dropped}

    def leave(state: PlaceState) -> dict:
        return {"refused": list(state["place"].moves)}

    worker = StateGraph(PlaceState, output_schema=PlaceResult)
    worker.add_node("draw", draw)
    worker.add_node("check", check)
    worker.add_node("retry", retry)
    worker.add_node("leave", leave)
    worker.add_edge(START, "draw")
    worker.add_conditional_edges(
        "draw", lambda s: s["verdict"], {"fine": "check", "again": "retry", "leave": "leave"}
    )
    worker.add_conditional_edges(
        "check", lambda s: s["verdict"], {"fine": END, "again": "retry", "leave": "leave"}
    )
    worker.add_edge("retry", "draw")
    worker.add_edge("leave", END)

    async def put_together(state: PictureState) -> dict:
        drawn = sorted(state.get("drawn") or [], key=lambda pair: pair[0].moves[0].number)
        shown = sorted((move for place, _ in drawn for move in place.moves), key=lambda m: m.number)
        left_out = [
            *state["left_out"],
            *(_left_out(m.number, m.point, m.point.advice, "changed", m.now, width, height)
              for m in state.get("refused") or []),
        ]
        changes = {
            "changes": [
                {
                    "n": n, "point": move.number, "how": move.how, "caption": move.caption,
                    "box": _percent(move.new, width, height), "from": _percent(move.now, width, height),
                    **_described(move.point),
                }
                for n, move in enumerate(shown, 1)
            ],
            "not_shown": sorted(left_out, key=lambda item: item["point"]),
        }
        data = b""
        if drawn:
            data = await asyncio.to_thread(
                lambda: spots.jpeg_like(spots.paste(photo, [spot for _, spot in drawn]), source)
            )
        return {"result": EditedImage(
            data=data, mime_type="image/jpeg", cost_usd=state.get("cost_usd", 0.0),
            model=settings.image_edit_model, changes=changes,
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
) -> EditedImage:
    """The user's photo with the review's points carried out where that needs nothing new.

    `data` is empty when no point could be shown truthfully; `changes` then still says
    where in the photo each point applies. Raises if the plan fails; a place that fails is
    left as it was.
    """
    points = points_of(findings, actions)
    if not points:
        raise ValueError("no points to show")
    pixels = await asyncio.to_thread(
        lambda: np.asarray(Image.open(io.BytesIO(photo)).convert("RGB"))
    )
    graph = build_graph(
        client, photo=pixels, source=photo, points=points, standards=standards or {}, on_try=on_try
    )
    final = await graph.ainvoke({"drawn": [], "refused": [], "cost_usd": 0.0})
    return final["result"]
