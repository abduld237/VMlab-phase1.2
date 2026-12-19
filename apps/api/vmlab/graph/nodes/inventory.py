"""The traffic-light object inventory: Abdul's chapter 01 diagnostic.

His proposal of 9 December 2026 separates observation from interpretation: before
any recommendation is judged, the AI should show what it actually sees. On the
unchanged photograph, every visible product, fixture component, prop and sign
gets its own numbered frame, coloured by how well the AI recognised and
understood it -- not by merchandising quality:

* green -- detected, correctly identified, and its role in the display understood;
* amber -- detected, but identity, role or interpretation is ambiguous;
* red   -- detected but cannot be classified or understood; more information needed.

The percentages are each class's share of the boxed objects. They are the AI's
own rating, which is not proof of accuracy: the feasibility test on 15 December
showed models seldom use amber or red unprompted, and gemini-3.8-flash rated all
90 objects it found green. An expert validates the boxes and adds the objects
the AI missed; only then do the shares mean recognition accuracy (the pilot).

It runs after the review is saved, beside the after-image, so it never delays
the review and a failure costs the diagnostic and nothing else. Since 2026-12-19 it is
off by default: the view was taken out of the app.

The same green, amber and red now do a second job. `list_objects` gives the agents a
short list of what is on the display before they review it, without frames, because
framing 56 to 202 objects took 45 to 131 seconds. The agents make points about green
objects only; amber and red ones go into the note on what the photo could not show.
"""

from __future__ import annotations

import base64
import io
import logging
from dataclasses import dataclass
from typing import Any, Literal

from PIL import Image
from pydantic import BaseModel, Field, ValidationError

from vmlab.config import get_settings
from vmlab.models.openrouter import OpenRouterClient, OpenRouterError, is_openai, strict_schema

logger = logging.getLogger(__name__)

STATUSES = ("green", "amber", "red")

# Larger than the specialists' 1,024 px copy: small items such as price tickets
# are the first to be missed, and on a dense shelf every pixel helps.
INVENTORY_MAX_PX = 1536

# Box conventions differ by model family, and the wrong one is not a small error.
# Gemini and Qwen are trained on [ymin, xmin, ymax, xmax] over a 0-1000 grid.
# Asked for that, gpt-6.2-sol returned frames that bore no relation to the
# objects (2026-12-16, a fashion window); asked for pixel [x_min, y_min, x_max,
# y_max] of the image it was sent, the same model framed the same window
# accurately. So OpenAI models get pixels, converted to the grid here.
GRID_RULE = "[ymin, xmin, ymax, xmax] as integers from 0 to 1000 over the whole image"
PIXEL_RULE = (
    "[x_min, y_min, x_max, y_max] in PIXELS of this image, which is {width} pixels wide "
    "and {height} pixels tall, origin at the top-left corner"
)

PROMPT = """You are inspecting a photograph of a retail display for a visual merchandising audit.
This step is observation only: do not judge the merchandising and do not recommend anything.

List EVERY visible object separately:
- each product (every individual item; if there are many identical items, box each one),
- each fixture component (shelf, upright, table, plinth, rail, bay, hook),
- each prop, and each sign, poster or price ticket.
One box per physical item. Never draw one box around a group of products.
Ignore the shoppers, the ceiling and the floor unless they are part of the display.

For each object give:
- id: 1, 2, 3 ... in reading order (top to bottom, left to right)
- box_2d: {box_rule}
- label: what it is, specifically (e.g. "white ribbed ceramic vase", "black metal shelf")
- object_class: product, fixture, prop, signage or other
- role: its apparent role in the display (e.g. merchandise for sale, decorative prop, support, price communication)
- status:
    green = you are confident of BOTH what it is AND its role here;
    amber = you can see it but its identity or role is ambiguous -- e.g. a cup that could be
            merchandise, a prop or a customer's item;
    red   = you can see something but cannot classify or understand it.
  Be honest: amber and red are expected on real photos, and a wrong green is worse than an amber.
- uncertainty: for amber or red, the possible interpretations and what extra information would
  resolve them (a closer view, a label, context). Empty for green.
"""


class InventoryObject(BaseModel):
    id: int
    box_2d: list[int] = Field(description="the bounding box, in the format the prompt asks for")
    label: str
    object_class: Literal["product", "fixture", "prop", "signage", "other"]
    role: str
    status: Literal["green", "amber", "red"]
    uncertainty: str


class Inventory(BaseModel):
    objects: list[InventoryObject]


@dataclass
class InventoryResult:
    objects: list[dict[str, Any]]
    summary: dict[str, Any]
    model: str
    cost_usd: float

    def as_json(self) -> dict[str, Any]:
        return {"objects": self.objects, "summary": self.summary, "model": self.model}


def _valid_box(box: Any) -> list[int] | None:
    """A usable [ymin, xmin, ymax, xmax] on the 0-1000 grid, or None.

    Models occasionally return three numbers, swapped corners or a box of zero
    area; a frame that cannot be drawn is dropped rather than guessed at.
    """
    if not isinstance(box, list | tuple) or len(box) != 4:
        return None
    try:
        y0, x0, y1, x1 = (max(0, min(1000, int(round(float(v))))) for v in box)
    except (TypeError, ValueError):
        return None
    y0, y1 = sorted((y0, y1))
    x0, x1 = sorted((x0, x1))
    if y1 - y0 < 2 or x1 - x0 < 2:
        return None
    return [y0, x0, y1, x1]


def summarise(objects: list[dict[str, Any]]) -> dict[str, Any]:
    """Counts and green/amber/red shares, as in Abdul's percentage scoring.

    Shares are of the same denominator -- the objects boxed -- so they total
    100 (to rounding). Until an expert adds the missed objects this is the AI's
    self-assessment, and the summary says so.
    """
    total = len(objects)
    counts = {status: sum(1 for o in objects if o.get("status") == status) for status in STATUSES}
    by_class: dict[str, int] = {}
    for o in objects:
        by_class[o.get("object_class", "other")] = by_class.get(o.get("object_class", "other"), 0) + 1
    shares = {s: (round(100 * counts[s] / total, 1) if total else 0.0) for s in STATUSES}
    return {
        "total": total,
        "counts": counts,
        "percent": shares,
        "by_class": by_class,
        "basis": "ai_self_assessment",
    }


def pixels_to_grid(box: list[int], width: int, height: int) -> list[float] | None:
    """[x_min, y_min, x_max, y_max] in pixels -> [ymin, xmin, ymax, xmax] on 0-1000."""
    if not isinstance(box, list | tuple) or len(box) != 4 or not width or not height:
        return None
    try:
        x0, y0, x1, y1 = (float(v) for v in box)
    except (TypeError, ValueError):
        return None
    return [y0 * 1000 / height, x0 * 1000 / width, y1 * 1000 / height, x1 * 1000 / width]


def clean(
    objects: list[InventoryObject], *, pixel_size: tuple[int, int] | None = None
) -> list[dict[str, Any]]:
    """Drop undrawable boxes and renumber, so ids on screen run 1..n without gaps.

    With pixel_size (width, height), boxes arrived as pixel [x, y] and are put
    on the 0-1000 [y, x] grid first, so everything downstream sees one format.
    """
    kept: list[dict[str, Any]] = []
    for obj in objects:
        raw = pixels_to_grid(obj.box_2d, *pixel_size) if pixel_size else obj.box_2d
        box = _valid_box(raw)
        if box is None:
            continue
        item = obj.model_dump()
        item["box_2d"] = box
        item["uncertainty"] = item["uncertainty"] if item["status"] != "green" else ""
        kept.append(item)
    for number, item in enumerate(kept, start=1):
        item["id"] = number
    return kept


# ------------------------------------------- the short list for the agents ----

LIST_PROMPT = """You are looking at a photograph of a shop display before anyone reviews it. List what is on the display, so that the reviewers do not miss or misname anything. Observe only: do not judge and do not recommend.

Give at most {limit} lines, top to bottom and left to right. Put identical items that stand together on one line with their count. Give a line of its own to:
- the main product or focal item, each group of products, each sign, poster or price ticket, each prop and each main fixture;
- any SINGLE item that differs from the ones around it: turned, lying down, pushed back, leaning, hidden, in another colour or size, standing among different products, or with an empty space beside it. Look along every row, shelf and rail for these.

For each line, in as few words as will do:
- name: what it is, specifically (e.g. "white ribbed ceramic vase")
- where: its exact place (e.g. "second shelf, third from the left")
- count: how many
- irregular: as a plain fact, how it or its place differs from its neighbours. Empty when nothing does.
- status: green = you are sure what it is and what it is there for; amber = you can see it, but what it is or what it is there for is in doubt; red = you can see something but cannot make out what it is. A sign or ticket whose words cannot be read is amber.
- doubt: for amber and red, what is unclear. Empty for green.
Be honest: a wrong green is worse than an amber."""


class ListedObject(BaseModel):
    name: str
    where: str
    count: int
    irregular: str
    status: Literal["green", "amber", "red"]
    doubt: str


class ObjectList(BaseModel):
    objects: list[ListedObject]


async def list_objects(
    client: OpenRouterClient, *, photo: bytes, mime_type: str = "image/jpeg"
) -> tuple[list[dict[str, Any]], float]:
    """What is on the display, in one quick vision call. Raises on failure."""
    settings = get_settings()
    encoded = base64.b64encode(photo).decode("ascii")
    completion = await client.complete(
        model=settings.object_list_model or settings.reasoning_model,
        messages=[{
            "role": "user",
            "content": [
                {"type": "text", "text": LIST_PROMPT.replace("{limit}", str(settings.object_list_max))},
                {"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{encoded}"}},
            ],
        }],
        max_tokens=2500 + settings.reasoning_token_headroom,
        json_object=True,
        json_schema=strict_schema(ObjectList.model_json_schema()),
        schema_name="objectlist",
        hedge_after=settings.review_hedge_seconds,
        reasoning={"effort": settings.reasoning_effort} if settings.reasoning_effort else None,
    )
    listed = ObjectList.model_validate(completion.as_json())
    return [item.model_dump() for item in listed.objects[: settings.object_list_max]], completion.cost_usd


# ------------------------------------------------------ the framed inventory ----


def _prepare(photo: bytes) -> tuple[str, str, tuple[int, int]]:
    image = Image.open(io.BytesIO(photo)).convert("RGB")
    image.thumbnail((INVENTORY_MAX_PX, INVENTORY_MAX_PX))
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=88)
    return base64.b64encode(buffer.getvalue()).decode("ascii"), "image/jpeg", image.size


async def build_inventory(client: OpenRouterClient, *, photo: bytes) -> InventoryResult:
    """One vision call: every object boxed and rated. Raises on failure."""
    settings = get_settings()
    model = settings.inventory_model or settings.reasoning_model
    encoded, mime, (width, height) = _prepare(photo)
    pixels = is_openai(model)
    rule = PIXEL_RULE.format(width=width, height=height) if pixels else GRID_RULE
    image_part: dict[str, Any] = {"url": f"data:{mime};base64,{encoded}"}
    if pixels:
        # Without "high" OpenAI looks at a downscaled copy, and small items are
        # the first to go.
        image_part["detail"] = "high"
    messages = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": PROMPT.replace("{box_rule}", rule)},
                {"type": "image_url", "image_url": image_part},
            ],
        }
    ]
    cost = 0.0
    last_error: Exception | None = None
    # A dense shelf runs to 150+ objects; a cut-off answer is not valid JSON, so
    # one retry is worth it (the feasibility test lost one dense photo that way).
    for _attempt in range(2):
        completion = await client.complete(
            model=model,
            messages=messages,
            max_tokens=settings.inventory_max_tokens + settings.reasoning_token_headroom,
            json_object=True,
            json_schema=strict_schema(Inventory.model_json_schema()),
            schema_name="inventory",
            reasoning={"effort": settings.reasoning_effort} if settings.reasoning_effort else None,
            # Longer than either client's default read timeout: a dense shelf is
            # a long answer, and a cut-off one is retried from scratch.
            timeout=settings.inventory_timeout_seconds,
        )
        cost += completion.cost_usd
        try:
            parsed = Inventory.model_validate(completion.as_json())
        except (OpenRouterError, ValidationError) as exc:
            last_error = exc
            logger.warning("inventory response unusable (%s), retrying", exc)
            continue
        objects = clean(parsed.objects, pixel_size=(width, height) if pixels else None)
        return InventoryResult(
            objects=objects, summary=summarise(objects), model=model, cost_usd=cost
        )
    raise OpenRouterError(f"inventory failed after 2 attempts: {last_error}")
