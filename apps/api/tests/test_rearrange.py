"""The after-image that only moves what is really there.

The promise to the shop is simple: what was not meant to change is its own photo, and
what was refused is not shown. Both are checked here on pixels, with a stand-in for the
image model that does exactly what a test tells it to.
"""

from __future__ import annotations

import io
import json

import httpx
import numpy as np
import pytest
from PIL import Image

from vmlab.config import get_settings
from vmlab.graph import rearrange, spots
from vmlab.graph.rearrange import Point, places_of, points_of, rearrange_display
from vmlab.models.openrouter import Completion, OpenRouterClient, OpenRouterError

WIDTH, HEIGHT = 1200, 900
RNG = np.random.default_rng(7)
# A shop wall with some pattern, and items as plain blocks in clear colours.
WALL = np.clip(150 + RNG.normal(0, 4, (HEIGHT, WIDTH, 1)) + np.linspace(-20, 20, WIDTH)[None, :, None], 0, 255)
WALL = np.repeat(WALL, 3, axis=2).astype(np.uint8)
RED, BLUE = (200, 40, 40), (30, 60, 190)
RED_AT, BLUE_AT = (150, 300, 230, 420), (850, 300, 930, 420)  # x0, y0, x1, y1
RED_TO, BLUE_TO = (300, 300, 380, 420), (1000, 300, 1080, 420)


def block(picture: np.ndarray, box, colour) -> None:
    x0, y0, x1, y1 = box
    picture[y0:y1, x0:x1] = colour


def shop() -> np.ndarray:
    picture = WALL.copy()
    block(picture, RED_AT, RED)
    block(picture, BLUE_AT, BLUE)
    return picture


def jpeg(picture: np.ndarray) -> bytes:
    buffer = io.BytesIO()
    Image.fromarray(picture).save(buffer, "JPEG", quality=85)
    return buffer.getvalue()


FINDINGS = [
    {"perspective": "creative_vm", "severity": "medium", "observation": "The red box hides the lamp behind it.",
     "recommendation": "Slide the red box right until the lamp is clear.", "supporting_rule_ids": ["VM-004.26"]},
    {"perspective": "commercial", "severity": "low", "observation": "The blue box has no price.",
     "recommendation": "Add a small price ticket below the blue box.", "supporting_rule_ids": []},
    {"perspective": "retail_psychology", "severity": "low", "observation": "The blue box stands too close to the edge.",
     "recommendation": "Slide the blue box right along the shelf.", "supporting_rule_ids": ["VM-005.10"]},
]
ACTIONS = [{"rank": 1, "action": "Slide the red box to the right until the lamp is clear.", "rationale": "x",
            "supporting_rule_ids": ["VM-004.26"]}]


def planned(point, how="move", now=RED_AT, new=RED_TO, why_not="", order="Slide the box right.", caption="Moved it"):
    return {"point": point, "how": how, "why_not": why_not, "items": "the box", "now": list(now),
            "new": list(new), "order": order, "caption": caption}


TICKET = planned(2, "not_shown", BLUE_AT, [], "adds", "", "Add a small price ticket")
RED_MOVE = planned(1)
BLUE_MOVE = planned(3, now=BLUE_AT, new=BLUE_TO, order="Slide the blue box right.", caption="Moved the blue box")


class Models:
    """Stands in for both models. `paint` gets the crop at its real size, with its place."""

    def __init__(self, plan, paint, verdicts=None):
        self.plan, self.paint, self.verdicts = plan, paint, verdicts or {}
        self.images, self.checks, self.plan_text = [], [], ""

    async def complete(self, **kwargs):
        content = kwargs["messages"][0]["content"]
        if kwargs["schema_name"] == "pictureplan":
            self.plan_text = content[0]["text"]
            return Completion(text=json.dumps({"points": self.plan}), model="m", cost_usd=0.02)
        self.checks.append(content[0]["text"])
        problem = self.verdicts.get(len(self.checks), "")
        answer = {"before": "", "after": "", "same_items": not problem, "same_number": True, "same_look": True,
                  "clean": True, "done": True, "problem": problem}
        return Completion(text=json.dumps(answer), model="m", cost_usd=0.01)

    async def generate_image(self, **kwargs):
        self.images.append(kwargs)
        sent = Image.open(io.BytesIO(kwargs["image_bytes"]))
        assert f"{sent.width}x{sent.height}" == kwargs["size"]
        edited = self.paint(np.asarray(sent.convert("RGB")).copy(), kwargs["prompt"], len(self.images))
        buffer = io.BytesIO()
        Image.fromarray(edited).save(buffer, "PNG")
        return buffer.getvalue(), "image/png", Completion(text="", model="image", cost_usd=0.05)


def repaint(edits):
    """An edit that changes boxes given in the photo's pixels, whatever crop it is sent."""
    def paint(crop: np.ndarray, prompt: str, call: int) -> np.ndarray:
        colour = BLUE if "blue box" in prompt else RED
        move = (BLUE_AT, BLUE_TO) if colour == BLUE else (RED_AT, RED_TO)
        place = places_of([_move(1, *move)], WIDTH, HEIGHT)[0].crop
        scale = crop.shape[1] / (place[2] - place[0])

        def there(box):
            x0, y0, x1, y1 = (round(v * scale) for v in spots.moved(box, place))
            return x0, y0, x1, y1

        wall = Image.fromarray(WALL[place[1]:place[3], place[0]:place[2]])
        clean = np.asarray(wall.resize((crop.shape[1], crop.shape[0]), Image.LANCZOS))
        edits(crop, clean, there, *move, colour, call)
        return crop
    return paint


def _move(number, now, new):
    return rearrange.Move(number, Point("seen", "do"), "move", "box", "order", "caption", tuple(now), tuple(new))


def slide(crop, clean, there, now, new, colour, call):
    x0, y0, x1, y1 = there(now)
    crop[y0:y1, x0:x1] = clean[y0:y1, x0:x1]
    block(crop, there(new), colour)


async def run(models, photo=None, **kwargs):
    photo = jpeg(shop()) if photo is None else photo
    return await rearrange_display(models, photo=photo, findings=FINDINGS, actions=ACTIONS, **kwargs)


def pixels(data: bytes) -> np.ndarray:
    return np.asarray(Image.open(io.BytesIO(data)).convert("RGB")).astype(int)


# ------------------------------------------------ the photo stays the photo ----


def test_only_the_changed_spot_is_taken_over():
    before = shop()
    after = before.copy()
    block(after, RED_AT, (150, 150, 150))
    block(after, RED_TO, RED)
    block(after, BLUE_AT, (0, 200, 0))  # nobody asked for that
    spot = spots.take_over(before, after, crop=(0, 0, WIDTH, HEIGHT), zones=[RED_AT, RED_TO])
    result = spots.paste(before, [spot])
    assert (result[spot.weight == 0] == before[spot.weight == 0]).all()
    assert (result[300:420, 850:930] == BLUE).all(), "the unasked change was taken over"
    assert np.abs(result[320:400, 320:360].astype(int) - RED).max() <= 3, "the move is missing"
    assert (spot.weight > 0).mean() < 0.06


def test_an_edit_that_came_back_shifted_and_darker_still_fits():
    before = shop()
    after = before.astype(int) - 12
    block(after, RED_AT, (138, 138, 138))
    block(after, RED_TO, [c - 12 for c in RED])
    after = np.roll(np.clip(after, 0, 255).astype(np.uint8), (3, -4), (0, 1))
    spot = spots.take_over(before, after, crop=(0, 0, WIDTH, HEIGHT), zones=[RED_AT, RED_TO])
    result = spots.paste(before, [spot]).astype(int)
    assert np.abs(result[330:390, 325:355] - RED).mean() < 3
    ring = result[290:298, 300:380] - before[290:298, 300:380].astype(int)
    assert np.abs(ring.mean()) < 2, "a seam in the colour above the moved box"


def test_a_place_never_paints_into_another_place():
    before, after = shop(), shop()
    after[:] = (90, 90, 90)
    spot = spots.take_over(
        before, after, crop=(0, 0, WIDTH, HEIGHT), zones=[RED_AT], others=[(240, 290, 400, 430)]
    )
    assert (spot.weight[290:430, 240:400] == 0).all()


def test_saving_keeps_the_untouched_pixels():
    source = jpeg(shop())
    photo = np.asarray(Image.open(io.BytesIO(source)).convert("RGB"))
    changed = photo.copy()
    block(changed, (400, 400, 480, 480), RED)
    saved = pixels(spots.jpeg_like(changed, source))
    off = np.abs(saved - photo.astype(int)).max(2)
    off[384:496, 384:496] = 0
    assert np.mean(off <= 2) > 0.99 and off.max() <= 16


@pytest.mark.parametrize("zone", [(5, 5, 30, 30), (1150, 850, 1199, 899), (0, 400, 1200, 430), (590, 0, 610, 900)])
def test_a_crop_stays_in_the_photo_and_takes_a_size_the_model_accepts(zone):
    x0, y0, x1, y1 = spots.crop_around([zone], WIDTH, HEIGHT)
    assert 0 <= x0 <= zone[0] and zone[2] <= x1 <= WIDTH
    assert 0 <= y0 <= zone[1] and zone[3] <= y1 <= HEIGHT
    w, h = spots.edit_size(x1 - x0, y1 - y0, 700_000)
    assert w % 16 == 0 and h % 16 == 0 and w * h >= 655_360 and 1 / 3 <= w / h <= 3
    assert abs(w / h - (x1 - x0) / (y1 - y0)) < 0.05 * w / h


# ------------------------------------------------------ points and planning ----


def test_an_action_takes_its_finding_along_and_comes_first():
    points = points_of(FINDINGS, ACTIONS)
    assert len(points) == 3, "the action's own finding is listed twice"
    assert points[0].action == 1 and points[0].observation.startswith("The red box hides")
    assert points[0].sources == ("VM-004.26",) and points[0].perspective == "creative_vm"


def test_an_action_without_a_finding_stands_alone():
    points = points_of(FINDINGS, [{"rank": 1, "action": "Dim the spotlights near the window", "rationale": "Glare"}])
    assert len(points) == 4 and points[0].observation == "Glare"


def test_moves_that_meet_are_drawn_together():
    near = _move(2, (390, 300, 440, 420), (470, 300, 520, 420))
    far = _move(3, BLUE_AT, BLUE_TO)
    places = places_of([_move(1, RED_AT, RED_TO), near, far], WIDTH, HEIGHT)
    assert [[m.number for m in p.moves] for p in places] == [[1, 2], [3]]
    assert places[0].others and not any(
        spots.touch(a, b) for a in places[0].others for b in places[1].others
    )


async def test_the_standard_behind_a_point_reaches_the_planner():
    models = Models([RED_MOVE], repaint(slide))
    await run(models, standards={"VM-004.26": "Keep sight lines free.", "VM-009.1": "Unrelated."})
    assert "VM-004.26: Keep sight lines free." in models.plan_text
    assert "Unrelated" not in models.plan_text


async def test_prices_and_wording_never_reach_the_image_model():
    order = 'Slide the box right below the "Summer Edit" sign priced £40.'
    models = Models([planned(1, order=order)], repaint(slide))
    await run(models)
    assert "Summer Edit" not in models.images[0]["prompt"] and "£40" not in models.images[0]["prompt"]


# ------------------------------------------------------------- the picture ----


async def test_a_move_is_shown_and_everything_else_is_the_photo():
    photo = jpeg(shop())
    models = Models([RED_MOVE, TICKET, BLUE_MOVE], repaint(slide))
    edited = await run(models, photo)
    result, original = pixels(edited.data), pixels(photo)
    assert np.abs(result[330:390, 320:360] - RED).mean() < 6, "the red box is not at its new place"
    assert np.abs(result[330:390, 1020:1060] - BLUE).mean() < 6
    assert np.abs(result[330:390, 170:210] - original[100:160, 170:210]).mean() < 8, "its old place is not cleared"
    away = np.ones(result.shape[:2], bool)
    away[240:480, 90:440] = away[240:480, 790:1140] = False
    off = np.abs(result - original).max(2)[away]
    assert np.mean(off <= 2) > 0.99 and off.max() <= 16
    shown = edited.changes["changes"]
    assert [c["n"] for c in shown] == [1, 2] and shown[0]["sources"] == ["VM-004.26"]
    assert shown[0]["box"] == [25.0, 33.3, 31.7, 46.7]
    assert [(p["reason"], p["caption"]) for p in edited.changes["not_shown"]] == [("adds", "Add a small price ticket")]
    assert edited.cost_usd == pytest.approx(0.02 + 2 * 0.05 + 2 * 0.01)
    assert len(models.images) == 2 and all(i["markup"] and i["complexity"] == "low" for i in models.images)


async def test_a_refused_place_gets_one_more_try_with_the_reason():
    models = Models([RED_MOVE], repaint(slide), {1: "The box has become round."})
    edited = await run(models)
    assert len(models.images) == 2 and "The box has become round." in models.images[1]["prompt"]
    assert len(edited.changes["changes"]) == 1


async def test_a_place_refused_twice_stays_as_it_was():
    models = Models([RED_MOVE, BLUE_MOVE], repaint(slide), {n: "Another box." for n in range(1, 9)})
    models.verdicts = {n: "Another box." for n in range(1, 9)}
    photo = jpeg(shop())
    edited = await run(models, photo)
    assert edited.data == b"" and edited.changes["changes"] == []
    assert {p["reason"] for p in edited.changes["not_shown"]} == {"changed"}
    assert len(models.images) == 4, "two places, two tries each, no more"


async def test_an_edit_that_did_nothing_is_not_shown():
    models = Models([RED_MOVE], lambda crop, prompt, call: crop)
    edited = await run(models)
    assert edited.data == b"" and models.checks == [], "nothing to compare, so no check is paid"
    assert len(models.images) == 2 and "Nothing changed" in models.images[1]["prompt"]


async def test_one_place_that_fails_does_not_cost_the_others():
    def paint(crop, prompt, call):
        if "blue box" in prompt:
            raise OpenRouterError("no image")
        return repaint(slide)(crop, prompt, call)

    edited = await run(Models([RED_MOVE, BLUE_MOVE], paint))
    assert [c["point"] for c in edited.changes["changes"]] == [1]
    assert [p["point"] for p in edited.changes["not_shown"]] == [3]


async def test_moves_drawn_together_are_cut_to_the_first_on_the_second_try():
    near = planned(3, now=(390, 300, 440, 420), new=(470, 300, 520, 420), order="Slide the small box right.")
    models = Models([RED_MOVE, near], repaint(slide), {1: "Too much changed."})
    edited = await run(models)
    assert "exactly these 2 changes" in models.images[0]["prompt"]
    assert "exactly one change" in models.images[1]["prompt"]
    assert [c["point"] for c in edited.changes["changes"]] == [1]
    assert [p["point"] for p in edited.changes["not_shown"]] == [3]


async def test_nothing_to_draw_costs_no_picture():
    models = Models([planned(1, "not_shown", [], [], "replaces", "", "Reprint the sign"), TICKET], repaint(slide))
    edited = await run(models)
    assert edited.data == b"" and models.images == []
    assert [p["box"] is None for p in edited.changes["not_shown"]] == [True, False]


async def test_no_second_try_when_time_is_short(monkeypatch):
    monkeypatch.setattr(get_settings(), "rearrange_retry_within_seconds", -1.0)
    models = Models([RED_MOVE], repaint(slide), {1: "Wrong."})
    edited = await run(models)
    assert len(models.images) == 1 and edited.data == b""


async def test_at_most_four_changes_and_a_useless_box_is_left_out():
    boxes = [(100 + 200 * n, 600, 150 + 200 * n, 650) for n in range(5)]
    findings = [
        {"perspective": "creative_vm", "severity": "low", "observation": f"Item {n}", "recommendation": f"Move {n}"}
        for n in range(6)
    ]
    plan = rearrange.PicturePlan.model_validate({"points": [
        planned(1, now=[5, 5, 6, 6], new=[8, 8, 9, 9]),
        *(planned(n + 2, now=box, new=box) for n, box in enumerate(boxes)),
    ]})
    moves, left_out = rearrange.read_plan(
        plan, points_of(findings, []), scale=1.0, width=WIDTH, height=HEIGHT, limit=4
    )
    assert [m.number for m in moves] == [2, 3, 4, 5]
    assert [(p["point"], p["reason"]) for p in left_out] == [(1, "unclear"), (6, "enough")]


# ------------------------------------------------------------- the request ----


def _capturing(sent: list) -> OpenRouterClient:
    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request.content)
        buffer = io.BytesIO()
        Image.new("RGB", (16, 16)).save(buffer, "PNG")
        import base64

        return httpx.Response(200, json={
            "data": [{"b64_json": base64.b64encode(buffer.getvalue()).decode()}], "usage": {},
        })

    return OpenRouterClient(openai_client=httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="https://openai.test"
    ))


def _fields(body: bytes) -> dict[str, bytes]:
    edge = body.split(b"\r\n", 1)[0]
    parts = {}
    for part in body.split(edge)[1:-1]:
        head, value = part.split(b"\r\n\r\n", 1)
        parts[head.split(b'name="')[1].split(b'"')[0].decode()] = value.removesuffix(b"\r\n")
    return parts


async def test_the_earlier_picture_still_sends_the_same_request():
    sent = []
    await _capturing(sent).generate_image(model="openai:gpt-image-2.6-flare", prompt="p", image_bytes=b"jpeg")
    assert _fields(sent[0]) == {
        "model": b"gpt-image-2.6-flare", "prompt": b"p", "size": b"auto",
        "quality": get_settings().openai_image_quality.encode(), "image[]": b"jpeg",
    }


async def test_the_options_of_an_edit_are_sent():
    sent = []
    await _capturing(sent).generate_image(
        model="openai:gpt-image-2.6-flare", prompt="p", image_bytes=b"jpeg", size="1024x768",
        quality="low", complexity="low", markup=b"png",
    )
    fields = _fields(sent[0])
    assert fields["size"] == b"1024x768" and fields["quality"] == b"low"
    assert fields["complexity"] == b"low" and fields["markup"] == b"png"
