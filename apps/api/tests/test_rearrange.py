"""The after-image that only moves what is really there.

The promise to the shop is simple: every item in the picture is its own photo, what was
not meant to change stays as it is, and what was refused is not shown. All of it is
checked here on pixels, with a stand-in for the image model that does exactly what a test
tells it to.
"""

from __future__ import annotations

import io
import json
import re

import httpx
import numpy as np
import pytest
from PIL import Image, ImageFilter

from vmlab.config import get_settings
from vmlab.graph import rearrange, spots
from vmlab.graph.rearrange import Point, points_of, rearrange_display
from vmlab.models.openrouter import Completion, OpenRouterClient, OpenRouterError

WIDTH, HEIGHT = 1200, 900
RNG = np.random.default_rng(7)
# A shop wall with some grain, and two boxes with a pattern of their own.
WALL = np.clip(150 + RNG.normal(0, 4, (HEIGHT, WIDTH, 1)) + np.linspace(-20, 20, WIDTH)[None, :, None], 0, 255)
WALL = np.repeat(WALL, 3, axis=2).astype(np.uint8)
RED, BLUE = (200, 40, 40), (30, 60, 190)
RED_AT, BLUE_AT = (150, 300, 230, 420), (850, 300, 930, 420)  # x0, y0, x1, y1
RED_TO, BLUE_TO = (300, 300, 380, 420), (1000, 300, 1080, 420)


def block(picture: np.ndarray, box, colour) -> None:
    """A box with a print: a light stripe a third from its left, so that it has a left and a right."""
    x0, y0, x1, y1 = box
    picture[y0:y1, x0:x1] = colour
    third = (x1 - x0) // 3
    picture[y0 + 10:y1 - 10, x0 + third:x0 + third + max(2, third // 3)] = (235, 225, 200)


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


def corners(box) -> list[list[int]]:
    x0, y0, x1, y1 = box
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


def thing(now, new=(), what="the red box"):
    return {"what": what, "now": list(now), "new": list(new)}


def planned(point, *things, how="move", why_not="", order="Slide the box right.", caption="Moved it", not_with=()):
    return {"point": point, "how": how, "as_advised": True, "why_not": why_not, "items": list(things),
            "behind": "the wall", "order": order, "caption": caption, "gain": "It stands free",
            "not_with": list(not_with)}


TICKET = planned(2, thing(BLUE_AT), how="not_shown", why_not="adds", order="", caption="Add a small price ticket")
RED_MOVE = planned(1, thing(RED_AT, RED_TO))
BLUE_MOVE = planned(3, thing(BLUE_AT, BLUE_TO, "the blue box"), caption="Moved the blue box")


class Models:
    """Stands in for both models. `paint` gets the enlarged crop and its place in the photo.

    `answers` changes what the check says, by the number of the call, and `measured` what
    the closer look finds; without them everything is fine and stands where it was planned.
    """

    def __init__(self, plan, paint=None, answers=None, measured=None):
        self.plan, self.paint, self.answers = plan, paint or empty, answers or {}
        self.measured = measured or {}
        self.images, self.checks, self.looks, self.plan_text = [], [], [], ""

    async def complete(self, **kwargs):
        content = kwargs["messages"][0]["content"]
        if kwargs["schema_name"] == "pictureplan":
            self.plan_text = content[0]["text"]
            return Completion(text=json.dumps({"points": self.plan}), model="m", cost_usd=0.02)
        if kwargs["schema_name"] == "picturemeasure":
            self.looks.append(content[0]["text"])
            found = []
            for line in re.findall(r"^\d+\. .*$", content[0]["text"], re.M):
                boxes = [json.loads(box) for box in re.findall(r"\[\d+, \d+, \d+, \d+\]", line)]
                other = self.measured.get(len(self.looks), {})
                found.append({
                    "whole": True, "solid": True, "outlines": [corners(boxes[0])], "room": [],
                    "new": boxes[1] if len(boxes) > 1 else [], "fits": True,
                } | (other(boxes[0]) if callable(other) else other))
            return Completion(text=json.dumps({"things": found}), model="m", cost_usd=0.005)
        self.checks.append(content[0]["text"])
        answer = {"before": "", "after": "", "same_items": True, "same_number": True, "same_look": True,
                  "clean": True, "done": True, "problem": "", "eases": True, "stands": True, "fault": "", "better": []}
        answer |= self.answers.get(len(self.checks), {})
        return Completion(text=json.dumps(answer), model="m", cost_usd=0.01)

    async def generate_image(self, **kwargs):
        self.images.append(kwargs)
        sent = Image.open(io.BytesIO(kwargs["image_bytes"]))
        assert f"{sent.width}x{sent.height}" == kwargs["size"]
        gone = [BLUE_AT] if "blue box" in kwargs["prompt"] else [RED_AT]
        crop = spots.crop_around([RED_AT, BLUE_AT] if "these 2" in kwargs["prompt"] else gone, WIDTH, HEIGHT)
        edited = self.paint(np.asarray(sent.convert("RGB")).copy(), crop, gone, len(self.images))
        buffer = io.BytesIO()
        Image.fromarray(edited).save(buffer, "PNG")
        return buffer.getvalue(), "image/png", Completion(text="", model="image", cost_usd=0.05)


def empty(sent: np.ndarray, crop, gone, call) -> np.ndarray:
    """A good edit: the wall where the boxes were, everything else as it was sent."""
    x0, y0, x1, y1 = crop
    wall = np.asarray(Image.fromarray(WALL[y0:y1, x0:x1]).resize((sent.shape[1], sent.shape[0]), Image.LANCZOS))
    scale = sent.shape[1] / (x1 - x0)
    for box in gone:
        a, b, c, d = (round(v * scale) for v in spots.moved(box, crop))
        sent[b - 3:d + 3, a - 3:c + 3] = wall[b - 3:d + 3, a - 3:c + 3]
    return sent


REFUSED = {"same_look": False, "problem": "Another box.", "fault": "old_place"}
WHOLE = (0, 0, WIDTH, HEIGHT)


def cut(before, without, item=RED_AT, **kwargs):
    kwargs.setdefault("outlines", [corners(item)])
    return spots.cut_out(before, without, item, **kwargs)


def emptied(before, after, item=RED_AT):
    """The spot that one edit of the whole picture leaves emptied."""
    edit = spots.fit(before, after, [item])
    return spots.empty(before, edit, [cut(before, edit.pixels, item)], crop=WHOLE)


def drawn(edited) -> list[dict]:
    return [point for point in edited.changes["points"] if point["drawn"]]


def marked(edited) -> list[dict]:
    return [point for point in edited.changes["points"] if not point["drawn"]]


async def run(models, photo=None, **kwargs):
    photo = jpeg(shop()) if photo is None else photo
    return await rearrange_display(models, photo=photo, findings=FINDINGS, actions=ACTIONS, **kwargs)


def pixels(data: bytes) -> np.ndarray:
    return np.asarray(Image.open(io.BytesIO(data)).convert("RGB")).astype(int)


def part(picture: np.ndarray, box, inner: int = 6) -> np.ndarray:
    x0, y0, x1, y1 = box
    return picture[y0 + inner:y1 - inner, x0 + inner:x1 - inner].astype(int)


# ------------------------------------------------ the photo stays the photo ----


def test_only_what_the_item_covered_is_taken_from_the_edit():
    before = shop()
    after = WALL.copy()
    block(after, BLUE_AT, (0, 200, 0))  # nobody asked for that
    spot = emptied(before, after)
    result = spots.paste(before, [spot])
    assert (result[spot.weight == 0] == before[spot.weight == 0]).all()
    assert (part(result, BLUE_AT, 0) == part(before, BLUE_AT, 0)).all(), "the unasked change was taken over"
    assert np.abs(part(result, RED_AT) - part(WALL, RED_AT)).max() <= 12, "the box is still there"
    assert (spot.weight > 0).mean() < 0.02


def test_an_edit_that_came_back_shifted_and_darker_still_fits():
    before = shop()
    after = np.clip(WALL.astype(int) - 12, 0, 255).astype(np.uint8)
    block(after, BLUE_AT, [c - 12 for c in BLUE])
    after = np.roll(after, (3, -4), (0, 1))
    result = spots.paste(before, [emptied(before, after)]).astype(int)
    assert np.abs(part(result, RED_AT).mean((0, 1)) - part(WALL, RED_AT).mean((0, 1))).max() < 2, "a dark patch"


def test_what_another_edit_took_away_is_not_brought_back():
    """Two items side by side: each edit still shows the other one."""
    before = shop()
    neighbour = (234, 300, 290, 420)
    block(before, neighbour, BLUE)
    without_red, without_blue = before.copy(), before.copy()
    without_red[300:420, 150:230] = WALL[300:420, 150:230]
    without_blue[300:420, 234:290] = WALL[300:420, 234:290]
    both = [emptied(before, without_red), emptied(before, without_blue, neighbour)]
    for order in (both, both[::-1]):
        result = spots.paste(before, order).astype(int)
        assert np.abs(result[306:414, 156:284] - WALL[306:414, 156:284]).max() <= 25


def test_the_whole_shadow_goes_with_the_item():
    floor = np.full((HEIGHT, WIDTH, 3), 200, np.uint8)
    before = floor.copy()
    before[420:440, 120:290] = 150  # even, and falling far to the right
    block(before, RED_AT, RED)
    result = spots.paste(before, [emptied(before, floor)])
    assert result[424:436, 125:285].min() > 190, "a rest of the shadow is left"


def test_a_reddish_item_does_not_tint_the_wall_behind_it():
    """The light is compared where nothing changed, not where the item stood."""
    wall = np.full((HEIGHT, WIDTH, 3), (150, 140, 125), np.uint8)
    before = wall.copy()
    block(before, RED_AT, (165, 135, 115))  # so near the wall's colour that it looks unchanged
    fitted = spots.fit(before, wall, [RED_AT]).pixels.astype(int)
    assert np.abs(fitted[300:420, 150:230] - (150, 140, 125)).max() <= 1


def test_a_faint_shadow_is_taken_away_faintly():
    wall = np.full((HEIGHT, WIDTH, 3), 200, np.uint8)
    before = wall.copy()
    before[380:470, 100:280] = 197
    block(before, RED_AT, RED)
    spot = emptied(before, wall)
    result = spots.paste(before, [spot]).astype(int)
    steps = np.abs(np.diff(result[450], axis=0)).max()
    assert steps <= 3, "the faint shadow's place shows as a patch"


def test_an_edit_that_is_too_crisp_is_softened():
    soft = np.asarray(Image.fromarray(shop()).resize((400, 300), Image.BOX).resize((WIDTH, HEIGHT), Image.BICUBIC))
    crisp = np.where(np.indices((HEIGHT, WIDTH)).sum(0)[..., None] % 6 < 3, soft.astype(int) + 9, soft.astype(int) - 9)
    crisp = np.clip(crisp, 0, 255).astype(np.uint8)

    def detail(picture):
        return np.abs(np.diff(picture[500:, :, 0].astype(int), axis=1)).mean()

    assert detail(spots.fit(soft, crisp, [RED_AT]).pixels) < 0.4 * detail(crisp)


def test_saving_changes_no_pixel():
    assert (pixels(spots.lossless(shop())) == shop()).all()


@pytest.mark.parametrize("item", [(5, 5, 30, 30), (1150, 850, 1199, 899), (0, 400, 1200, 430), (590, 0, 610, 900)])
def test_a_crop_stays_in_the_photo_and_takes_a_size_the_model_accepts(item):
    x0, y0, x1, y1 = spots.crop_around([item], WIDTH, HEIGHT)
    assert 0 <= x0 <= item[0] and item[2] <= x1 <= WIDTH
    assert 0 <= y0 <= item[1] and item[3] <= y1 <= HEIGHT
    w, h = spots.edit_size(x1 - x0, y1 - y0, 700_000)
    assert w % 16 == 0 and h % 16 == 0 and w * h >= 655_360 and 1 / 3 <= w / h <= 3
    assert abs(w / h - (x1 - x0) / (y1 - y0)) < 0.05 * w / h


# ----------------------------------------------- an item with its own pixels ----


def test_an_item_is_cut_out_and_laid_down_pixel_for_pixel():
    before = shop()
    item = cut(before, WALL)
    canvas = WALL.copy()
    spots.lay(canvas, item, RED_AT, RED_TO)
    assert (part(canvas, RED_TO, 3) == part(before, RED_AT, 3)).all(), "not the photo's own pixels"
    beside = np.ones((HEIGHT, WIDTH), bool)
    beside[294:426, 294:386] = False
    assert (canvas[beside] == WALL[beside]).all(), "something beside the item was laid down too"


def test_a_part_that_looks_like_the_wall_belongs_to_a_solid_item_only():
    before = shop()
    before[340:380, 170:210] = WALL[340:380, 170:210]
    solid, open_ = cut(before, WALL), cut(before, WALL, solid=False)
    x, y = 190 - solid.box[0], 360 - solid.box[1]
    assert solid.cover[y, x] > 0.95 and open_.cover[y, x] < 0.05


@pytest.mark.parametrize(("redrawn", "rim"), [((72, 142, 74), 2), ((60, 120, 70), 8)])
def test_a_neighbour_is_not_cut_along(redrawn, rim):
    """It touches the item. A shade off: only the item. Redrawn: no more than the margin."""
    before, without, neighbour = shop(), WALL.copy(), (229, 340, 290, 420)
    block(before, neighbour, (90, 160, 90))
    block(without, neighbour, redrawn)
    item = cut(before, without)
    x0, y0, _, _ = item.box
    row = item.cover[350 - y0:410 - y0]
    assert row[:, 152 - x0:226 - x0].min() > 0.95 and row[:, 230 + rim - x0:].max() < 0.05


def test_its_shadow_goes_along():
    floor = np.full((HEIGHT, WIDTH, 3), 200, np.uint8)
    before = floor.copy()
    before[420:432, 140:240] = 150  # an even shadow below the box
    block(before, RED_AT, RED)
    item = cut(before, floor)
    canvas = floor.copy()
    spots.lay(canvas, item, RED_AT, RED_TO)
    assert canvas[426, 340, 0] < 175, "no shadow at the new place"
    assert canvas[460, 340, 0] == 200


def test_an_item_keeps_its_size_wherever_it_stands():
    """Photo 14: a can that went half a metre further back came out a fifth smaller."""
    item = cut(shop(), WALL)
    canvas = WALL.copy()
    spots.lay(canvas, item, RED_AT, (400, 500, 520, 680))

    def red(picture):
        ys, xs = np.where((picture[..., 0] > 170) & (picture[..., 1] < 80))
        return xs.max() - xs.min() + 1, ys.max() + 1

    assert red(canvas) == pytest.approx((80, 680), abs=2)


def test_a_dark_item_before_a_dark_wall_keeps_the_shape_of_its_outline():
    wall = np.full((HEIGHT, WIDTH, 3), 30, np.uint8)
    before = wall.copy()
    before[300:420, 150:230] = 34  # nothing the eye could tell apart
    before[330:390, 170:210] = 90
    item = cut(before, wall)
    x0, y0, _, _ = item.box
    assert item.cover[304 - y0:416 - y0, 154 - x0:226 - x0].min() > 0.75
    assert item.cover[308 - y0:412 - y0, 158 - x0:222 - x0].min() == 1
    assert item.cover[:, :140 - x0].max() < 0.05


def test_an_outline_that_is_a_little_off_is_laid_on_the_real_edge():
    before = shop()
    x0, y0, x1, y1 = RED_AT
    wobbly = [(x0 + 2, y0 - 2), (x0 + 40, y0 + 2), (x1 - 2, y0 - 2), (x1 + 2, y0 + 60),
              (x1 - 1, y1 + 2), (x0 + 30, y1 - 2), (x0 - 2, y1 + 1), (x0 + 2, y0 + 70)]
    item = cut(before, WALL, outlines=[wobbly])
    truth = np.zeros((HEIGHT, WIDTH), np.float32)
    truth[y0:y1, x0:x1] = 1
    found = np.zeros_like(truth)
    a, b, c, d = item.box
    found[b:d, a:c] = item.cover
    around = 2 * (x1 - x0 + y1 - y0)
    assert np.abs(found - truth).sum() < 0.02 * truth.sum() + 0.5 * around, "it stops half a pixel before the edge"


def test_no_line_in_the_colour_of_the_old_wall_goes_along():
    orange = np.full((HEIGHT, WIDTH, 3), (230, 130, 60), np.uint8)
    blue = np.full((HEIGHT, WIDTH, 3), (40, 50, 140), np.uint8)
    before = orange.copy()
    before[300:420, 150:230] = 245
    before = np.asarray(Image.fromarray(before).filter(ImageFilter.GaussianBlur(1.2)))  # as a camera sees it
    canvas = blue.copy()
    spots.lay(canvas, cut(before, orange), RED_AT, RED_TO)
    redder = canvas[..., 0].astype(int) - canvas[..., 2]
    assert redder.max() <= 14, "an orange rim"
    assert (part(canvas, RED_TO, 12) == 245).all()


def test_a_dark_line_beside_the_item_stays_behind():
    """Photo 14: the dark gap between two jars went along as dashes on the rim."""
    before = np.full((HEIGHT, WIDTH, 3), 190, np.uint8)
    without = before.copy()
    block(before, RED_AT, (235, 230, 225))
    x0, y0, x1, y1 = RED_AT
    before[y0:y1, x1:x1 + 1] = 40
    before = np.asarray(Image.fromarray(before).filter(ImageFilter.GaussianBlur(0.5)))  # as a camera sees it
    item = cut(before, without)
    canvas = np.full((HEIGHT, WIDTH, 3), 190, np.uint8)
    spots.lay(canvas, item, RED_AT, RED_TO)
    beside = canvas[RED_TO[1] + 8:RED_TO[3] - 8, RED_TO[2] - 4:RED_TO[2] + 4]
    assert beside.min() > 165, "a rest of the dark line"


def test_a_dark_bar_at_the_photos_edge_does_not_hide_that_the_item_is_gone():
    """Photo 14: the edit filled the bar in, and the box was thought to be still there."""
    before = shop()
    block(before, RED_AT, (175, 150, 130))  # not far from the wall's colour
    after = WALL.copy()
    before[700:] = 0
    assert cut(before, after) is not None


def test_nothing_to_cut_out_is_said():
    assert cut(shop(), shop()) is None


# ------------------------------------------------------ points and planning ----


def test_an_action_takes_its_finding_along_and_comes_first():
    points = points_of(FINDINGS, ACTIONS)
    assert len(points) == 3, "the action's own finding is listed twice"
    assert points[0].action == 1 and points[0].observation.startswith("The red box hides")
    assert points[0].sources == ("VM-004.26",) and points[0].perspective == "creative_vm"


def test_an_action_without_a_finding_stands_alone():
    points = points_of(FINDINGS, [{"rank": 1, "action": "Dim the spotlights near the window", "rationale": "Glare"}])
    assert len(points) == 4 and points[0].observation == "Glare"


def read(*points, limit=4):
    advice = [Point(f"seen {n}", f"do {n}") for n in range(1, 8)]
    plan = rearrange.PicturePlan.model_validate({"points": list(points)})
    places, left_out = rearrange.read_plan(plan, advice, scale=1.0, width=WIDTH, height=HEIGHT, limit=limit)
    return [[m.number for m in place] for place in places], [(move.number, reason) for move, reason in left_out]


async def test_a_step_that_was_not_carried_out_leaves_the_advice_and_no_false_arrow():
    """The advice was to raise the board. An arrow at the vase before it would say something else."""
    for as_advised, arrow in ((True, [25.0, 33.3, 31.7, 46.7]), (False, None)):
        models = Models([RED_MOVE | {"as_advised": as_advised}], measured={1: {"fits": False}})
        (point,) = marked(await run(models))
        assert point["reason"] == "no_room" and point["marks"][0]["to"] == arrow
        assert point["caption"] == point["advice"], "it says what was done, but nothing was done"


def test_what_cannot_be_carried_out_is_left_out_with_its_reason():
    far = [(100 + 200 * n, 600, 150 + 200 * n, 650) for n in range(5)]
    assert read(planned(1, thing([5, 5, 6, 6], [8, 8, 9, 9]))) == ([], [(1, "unclear")])
    assert read(planned(1, thing(RED_AT, (154, 300, 234, 420)))) == ([], [(1, "unclear")]), "too short to be seen"
    assert read(
        *(planned(n + 1, thing(box, (box[0], 700, box[2], 750))) for n, box in enumerate(far))
    ) == ([[1], [2], [3], [4]], [(5, "enough")])
    assert read(planned(1, thing(RED_AT), how="take_away", caption="Took it away")) == ([[1]], [])


def test_points_in_each_others_way_share_a_place():
    red, blue = planned(1, thing(RED_AT, RED_TO)), planned(2, thing(BLUE_AT, BLUE_TO))
    assert read(red, blue) == ([[1], [2]], [])
    assert read(red, planned(2, thing(BLUE_AT, RED_TO))) == ([[1, 2]], []), "both want the same spot"
    assert read(red, planned(2, thing(BLUE_AT, BLUE_TO), not_with=[1])) == ([[1, 2]], []), "one undoes the other"
    both = planned(3, thing(RED_AT, BLUE_TO))
    assert read(red, blue, both) == ([[1], [2]], [(3, "conflict")]), "it is in the way of two"


def test_an_outline_that_belongs_elsewhere_is_not_used():
    assert [len(piece) for piece in rearrange._outlines([corners(RED_AT)], 1.0, 0, 0, RED_AT)] == [4]
    assert rearrange._outlines([corners(BLUE_AT)], 1.0, 0, 0, RED_AT) == ()
    assert rearrange._outlines([[[1, 2], [3, 4]]], 1.0, 0, 0, RED_AT) == ()
    assert rearrange._outlines([], 1.0, 0, 0, RED_AT) == ()
    broken = [*corners(RED_AT), [-1, -1], *corners(RED_AT)]  # what a model once put between two pieces
    assert rearrange._outlines([broken], 1.0, 0, 0, RED_AT) == ()


def test_an_item_keeps_its_size_and_stands_free():
    assert rearrange._put_in(RED_AT, (300, 296, 384, 420), (0, 1200)) == (302, 300, 382, 420)
    assert rearrange._put_in(RED_AT, (300, 300, 380, 420), (310, 1200)) == (315, 300, 395, 420), "too close"
    assert rearrange._put_in(RED_AT, (300, 300, 380, 420), (300, 370)) is None, "it does not fit"
    assert rearrange._put_in(RED_AT, (300, 310, 372, 420), (300, 375)) is None, "it is not shrunk to fit"
    assert rearrange._put_in(RED_AT, (300, 300, 460, 540), (0, 1200)) == (340, 420, 420, 540), "nor made larger"


async def test_the_standard_behind_a_point_reaches_the_planner():
    models = Models([RED_MOVE])
    await run(models, standards={"VM-004.26": "Keep sight lines free.", "VM-009.1": "Unrelated."})
    assert "VM-004.26: Keep sight lines free." in models.plan_text
    assert "Unrelated" not in models.plan_text


async def test_prices_and_wording_never_reach_the_image_model():
    models = Models([planned(1, thing(RED_AT, RED_TO, 'the red box below the "Summer Edit" sign priced £40'))])
    await run(models)
    assert "Summer Edit" not in models.images[0]["prompt"] and "£40" not in models.images[0]["prompt"]
    assert "write no word, number or price" in models.images[0]["prompt"], "photo 14 got a label nobody ever printed"
    assert "no word, number or price can be read in AFTER" in models.checks[0]


# ------------------------------------------------------------- the picture ----


async def test_a_move_shows_the_shops_own_item_and_the_rest_is_the_photo():
    photo = jpeg(shop())
    models = Models([RED_MOVE, TICKET, BLUE_MOVE])
    edited = await run(models, photo)
    result, original = pixels(edited.data), pixels(photo)
    for now, new in ((RED_AT, RED_TO), (BLUE_AT, BLUE_TO)):
        assert np.abs(part(result, new) - part(original, now)).mean() < 5, "not the same item at the new place"
        assert np.abs(part(result, now).mean((0, 1)) - part(WALL, now).mean((0, 1))).max() < 4, "the old place is not empty"
    away = np.ones(result.shape[:2], bool)
    away[240:480, 90:440] = away[240:480, 790:1140] = False
    assert (result[away] == original[away]).all(), "something else changed"
    shown = drawn(edited)
    assert [c["n"] for c in shown] == [1, 3] and shown[0]["sources"] == ["VM-004.26"]
    assert edited.changes["size"] == [WIDTH, HEIGHT]
    outline = [[12.49, 33.33], [19.16, 33.33], [19.16, 46.67], [12.49, 46.67]]
    assert shown[0]["marks"] == [
        {"at": [12.5, 33.3, 19.2, 46.7], "to": [25.0, 33.3, 31.7, 46.7], "shape": [outline]}
    ]
    assert shown[0]["kind"] == "move" and shown[0]["gain"] == "It stands free"
    left_out = marked(edited)
    assert [(p["n"], p["reason"], p["caption"], p["marks"]) for p in left_out] == [
        (2, "adds", "Add a small price ticket", [{"at": [70.8, 33.3, 77.5, 46.7], "to": None, "shape": None}])
    ]
    assert left_out[0]["kind"] == "add"
    assert edited.cost_usd == pytest.approx(0.02 + 2 * (0.005 + 0.05 + 0.01))
    assert len(models.images) == 2 and all(i["markup"] and i["complexity"] == "low" for i in models.images)


async def test_taking_away_leaves_the_place_empty():
    edited = await run(Models([planned(1, thing(RED_AT), how="take_away")]))
    result = pixels(edited.data)
    assert np.abs(part(result, RED_AT).mean((0, 1)) - part(WALL, RED_AT).mean((0, 1))).max() < 4
    assert drawn(edited)[0]["kind"] == "take_away"
    assert drawn(edited)[0]["marks"] == [{"at": [12.5, 33.3, 19.2, 46.7], "to": None, "shape": None}]


async def test_two_things_of_one_point_change_places():
    """Both are taken away in one edit, and each goes where the other one stood."""
    swap = planned(
        1, thing(RED_AT, BLUE_AT), thing(BLUE_AT, RED_AT, "the blue thing"), order="Swap the two boxes.",
    )

    def without(sent, crop, gone, call):
        return empty(sent, crop, [RED_AT, BLUE_AT], call)

    models = Models([swap], paint=without)
    edited = await run(models)
    assert len(models.images) == 1 and "exactly these 2 things" in models.images[0]["prompt"]
    after = pixels(edited.data)
    assert np.abs(part(after, BLUE_AT, 8) - part(pixels(jpeg(shop())), RED_AT, 8)).max() <= 2
    assert np.abs(part(after, RED_AT, 8) - part(pixels(jpeg(shop())), BLUE_AT, 8)).max() <= 2
    assert len(drawn(edited)) == 1 and len(drawn(edited)[0]["marks"]) == 2


@pytest.mark.parametrize(("found", "reason"), [
    ({"whole": False}, "hidden"), ({"room": [400, 460]}, "no_room"), ({"fits": False}, "no_room"),
])
async def test_what_the_closer_look_rules_out_costs_no_picture(found, reason):
    models = Models([RED_MOVE], measured={1: found})
    edited = await run(models)
    assert models.images == [] and edited.data == b""
    assert [p["reason"] for p in marked(edited)] == [reason]
    assert edited.cost_usd == pytest.approx(0.025)


async def test_the_next_point_gets_its_turn_if_the_first_is_impossible():
    """Both move the red box. The closer look rules out the first one, so nothing is paid twice."""
    other_way = planned(3, thing(RED_AT, (380, 300, 460, 420)), caption="Moved it further", not_with=[1])
    models = Models([RED_MOVE, other_way], measured={1: {"whole": False}})
    edited = await run(models)
    assert [c["n"] for c in drawn(edited)] == [3] and len(models.images) == 1
    assert [(p["n"], p["reason"]) for p in marked(edited)] == [(1, "hidden")]
    models = Models([RED_MOVE, other_way])
    edited = await run(models)
    assert [c["n"] for c in drawn(edited)] == [1] and len(models.looks) == 1
    assert [(p["n"], p["reason"]) for p in marked(edited)] == [(3, "conflict")]


async def test_two_items_never_end_up_on_the_same_spot():
    """The plan put them side by side, but the closer look brings them together."""
    beside = (420, 300, 500, 420)
    seen = spots.grow(spots.around([BLUE_AT, beside]), 0.15, 60, WIDTH, HEIGHT)
    scale = rearrange.MEASURE_EDGE / max(seen[2] - seen[0], seen[3] - seen[1])
    on_the_red_one = [round(v * scale) for v in spots.moved((340, 300, 420, 420), seen)]
    models = Models(
        [RED_MOVE, planned(3, thing(BLUE_AT, beside, "the blue box"))], measured={2: {"new": on_the_red_one}},
    )
    photo = jpeg(shop())
    edited = await run(models, photo)
    assert len(models.checks) == 2, "each was fine alone"
    assert [c["n"] for c in drawn(edited)] == [1], "the more important one stays"
    assert (3, "conflict") in [(p["n"], p["reason"]) for p in marked(edited)]
    assert (part(pixels(edited.data), BLUE_AT, 0) == part(pixels(photo), BLUE_AT, 0)).all(), "it stands where it stood"


async def test_without_the_closer_look_the_plan_has_to_do():
    models = Models([RED_MOVE], measured={1: {"outlines": "nonsense"}})
    edited = await run(models)
    assert len(drawn(edited)) == 1


async def test_an_item_that_only_stands_wrong_is_put_elsewhere_without_a_new_edit():
    view = spots.grow(spots.around([RED_AT, RED_TO]), 0.25, 90, WIDTH, HEIGHT)
    scale = 1024 / max(view[2] - view[0], view[3] - view[1])
    better = [round(v * scale) for v in spots.moved((340, 300, 420, 420), view)]
    wrong = {"stands": False, "problem": "It stands too far left.", "fault": "new_place", "better": [better]}
    models, tries = Models([RED_MOVE], answers={1: wrong}), []
    edited = await run(models, on_try=tries.append)
    assert len(models.images) == 1 and len(models.checks) == 2 and len(models.looks) == 1
    assert [(t.attempt, t.moved_again, t.fine) for t in tries] == [(1, False, False), (2, True, True)]
    assert drawn(edited)[0]["marks"][0]["to"][0] == pytest.approx(28.3, abs=0.2)


async def test_a_step_that_does_not_ease_the_problem_is_not_shown():
    no_gain = {"eases": False, "problem": "The poster is still covered.", "fault": "idea"}
    other_way = RED_MOVE | {"as_advised": False}
    models = Models([other_way], answers={1: no_gain})
    edited = await run(models)
    assert len(models.images) == 1 and len(models.checks) == 1, "trying again would not help"
    assert edited.data == b"" and marked(edited)[0]["reason"] == "no_gain"
    assert FINDINGS[0]["observation"] in models.checks[0]
    models = Models([RED_MOVE])
    await run(models)
    assert FINDINGS[0]["observation"] not in models.checks[0], "it is the advice itself, so that is not asked"


async def test_a_wrong_spot_without_a_better_one_is_left():
    wrong = {"stands": False, "problem": "It covers the lamp.", "fault": "new_place"}
    models = Models([RED_MOVE], answers={1: wrong})
    edited = await run(models)
    assert len(models.images) == 1 and edited.data == b""


async def test_a_badly_cut_item_is_traced_again_on_the_same_edit():
    torn = {"same_look": False, "problem": "Its rim is torn.", "fault": "thing"}
    models = Models([RED_MOVE], answers={1: torn})
    edited = await run(models)
    assert len(models.images) == 1 and len(models.looks) == 2 and "Its rim is torn." in models.looks[1]
    assert len(drawn(edited)) == 1


async def test_a_new_outline_of_another_size_still_fits_the_edit_there_is():
    """The part of the photo that was sent follows the first outline, and it stays that part."""
    torn = {"same_look": False, "problem": "Its rim is torn.", "fault": "thing"}

    def too_wide(box):
        return {"outlines": [corners((box[0] - 60, *box[1:]))]}

    def right(box):  # this time it is given the wide one
        return {"outlines": [corners((box[0] + 60, *box[1:]))]}

    models = Models([RED_MOVE], answers={1: torn}, measured={1: too_wide, 2: right})
    tries: list[rearrange.Try] = []
    edited, photo = await run(models, on_try=tries.append), pixels(jpeg(shop()))
    first, second = (t.things[0].now for t in tries)
    assert second[0] - first[0] > 10 and second == pytest.approx(RED_AT, abs=1)
    assert len(models.images) == 1 and [t.fine for t in tries] == [False, True]
    (box,) = tries[1].boxes
    assert np.abs(part(pixels(edited.data), box, 8) - part(photo, RED_AT, 8)).mean() < 5


async def test_a_group_with_a_gap_moves_with_what_is_behind_it_in_the_gap():
    upper, lower = (150, 300, 230, 345), (150, 375, 230, 420)  # both inside RED_AT
    before = WALL.copy()
    before[340:380, 140:240] = (40, 120, 60)  # a green strip that shows between the two
    behind = before.copy()
    for piece in (upper, lower):
        block(before, piece, RED)
    item = cut(before, behind, outlines=[corners(upper), corners(lower)])
    canvas = spots.paste(before, [spots.empty(
        before, spots.fit(before, behind, [RED_AT]), [item], crop=WHOLE,
    )])
    spots.lay(canvas, item, RED_AT, RED_TO)
    by = RED_TO[0] - RED_AT[0]
    for x_0, y_0, x_1, y_1 in (upper, lower):
        new = (x_0 + by, y_0, x_1 + by, y_1)
        assert np.abs(part(canvas, new) - part(before, (x_0, y_0, x_1, y_1))).max() <= 2
        assert np.abs(part(canvas, (x_0, y_0, x_1, y_1)) - part(behind, (x_0, y_0, x_1, y_1))).max() <= 12
    gap = (RED_TO[0], 345, RED_TO[2], 375)
    assert np.abs(part(canvas, gap) - part(WALL, gap)).mean() < 6, "the old strip went along"


async def test_a_badly_emptied_place_gets_one_more_edit_with_the_reason():
    wrong = {"same_items": False, "problem": "The lamp is gone.", "fault": "old_place"}
    models = Models([RED_MOVE], answers={1: wrong})
    edited = await run(models)
    assert len(models.images) == 2 and "The lamp is gone." in models.images[1]["prompt"]
    assert len(models.looks) == 1 and len(drawn(edited)) == 1


async def test_a_twig_nobody_traced_goes_without_a_new_edit():
    """The edit took it away, the first cut left it in, the second one is more generous."""
    twig = (240, 330, 252, 350)
    before = shop()
    block(before, twig, RED)
    buffer = io.BytesIO()
    Image.fromarray(before).save(buffer, "PNG")

    def without(sent, crop, gone, call):
        return empty(sent, crop, [RED_AT, twig], call)

    left_over = {"same_items": True, "clean": False, "problem": "A bit is left.", "fault": "left_over"}
    models, tries = Models([RED_MOVE], paint=without, answers={1: left_over}), []
    edited = await run(models, photo=buffer.getvalue(), on_try=tries.append)
    assert len(models.images) == 1 and [t.loose for t in tries] == [False, True]
    after = np.asarray(Image.open(io.BytesIO(edited.data)).convert("RGB")).astype(int)
    assert np.abs(part(after, twig, 2) - part(WALL, twig, 2)).max() <= 20


async def test_a_neighbour_the_edit_changed_needs_a_new_edit_even_if_more_could_be_cut():
    """Photo Ar_24: a garment behind the rack got shorter. A more generous cut made it worse."""
    neighbour = (240, 330, 252, 350)
    before = shop()
    block(before, neighbour, RED)
    buffer = io.BytesIO()
    Image.fromarray(before).save(buffer, "PNG")

    def careless(sent, crop, gone, call):
        return empty(sent, crop, [RED_AT, neighbour] if call == 1 else [RED_AT], call)

    changed = {"same_items": False, "problem": "The small red box is gone.", "fault": "old_place"}
    models, tries = Models([RED_MOVE], paint=careless, answers={1: changed}), []
    edited = await run(models, photo=buffer.getvalue(), on_try=tries.append)
    assert len(models.images) == 2 and [t.loose for t in tries] == [False, False]
    after = np.asarray(Image.open(io.BytesIO(edited.data)).convert("RGB")).astype(int)
    assert np.abs(part(after, neighbour, 3) - part(before, neighbour, 3)).max() <= 25


async def test_a_check_that_failed_is_asked_again_without_a_new_edit():
    models = Models([RED_MOVE], answers={1: {"same_items": "perhaps"}})
    edited = await run(models)
    assert len(models.images) == 1 and len(models.checks) == 2
    assert len(drawn(edited)) == 1


async def test_a_better_place_is_kept_when_the_item_is_traced_again():
    view = spots.grow(spots.around([RED_AT, RED_TO]), 0.25, 90, WIDTH, HEIGHT)
    scale = 1024 / max(view[2] - view[0], view[3] - view[1])
    better = [round(v * scale) for v in spots.moved((340, 300, 420, 420), view)]
    answers = {
        1: {"stands": False, "problem": "Too far left.", "fault": "new_place", "better": [better]},
        2: {"same_look": False, "problem": "Its rim is torn.", "fault": "thing"},
    }
    models = Models([RED_MOVE], answers=answers)
    edited = await run(models)
    assert len(models.images) == 1
    assert drawn(edited)[0]["marks"][0]["to"][0] == pytest.approx(28.3, abs=0.2)


async def test_a_place_refused_again_and_again_stays_as_it_was():
    models = Models([RED_MOVE, BLUE_MOVE], answers={n: REFUSED for n in range(1, 9)})
    edited = await run(models)
    assert edited.data == b"" and drawn(edited) == []
    assert {p["reason"] for p in marked(edited)} == {"changed"}
    assert len(models.images) == 4, "two places, two edits each, no more"
    torn = REFUSED | {"fault": "thing"}
    models = Models([RED_MOVE], answers={n: torn for n in range(1, 9)})
    await run(models)
    assert len(models.checks) == 3 and len(models.images) == 1


async def test_an_edit_that_did_nothing_is_not_shown():
    models = Models([RED_MOVE], lambda sent, crop, gone, call: sent)
    edited = await run(models)
    assert edited.data == b"" and models.checks == [], "nothing to compare, so no check is paid"
    assert len(models.images) == 2 and "An earlier attempt was refused" in models.images[1]["prompt"]


async def test_one_place_that_fails_does_not_cost_the_others():
    def paint(sent, crop, gone, call):
        if gone == [BLUE_AT]:
            raise OpenRouterError("no image")
        return empty(sent, crop, gone, call)

    edited = await run(Models([RED_MOVE, BLUE_MOVE], paint))
    assert [c["n"] for c in drawn(edited)] == [1]
    assert [p["n"] for p in marked(edited)] == [3]


async def test_nothing_to_draw_costs_no_picture():
    models = Models([planned(1, how="not_shown", why_not="replaces", order="", caption="Reprint the sign"), TICKET])
    edited = await run(models)
    assert edited.data == b"" and models.images == []
    assert [len(p["marks"]) for p in marked(edited)] == [0, 1]


async def test_no_second_try_when_time_is_short(monkeypatch):
    monkeypatch.setattr(get_settings(), "rearrange_retry_within_seconds", -1.0)
    models = Models([RED_MOVE], answers={1: REFUSED})
    edited = await run(models)
    assert len(models.images) == 1 and edited.data == b""


def test_an_item_laid_beside_anothers_old_place_is_not_painted_over():
    """All spots are emptied first, whatever the order of the points."""
    before = shop()
    without_red, without_blue = before.copy(), before.copy()
    without_red[300:420, 150:230] = WALL[300:420, 150:230]
    without_blue[290:430, 820:960] = WALL[290:430, 820:960]
    beside_blue = (775, 300, 845, 420)  # the red box goes right beside where the blue one stood

    def drawing(number, now, new, without):
        move = rearrange.Move(number, Point("s", "a"), (rearrange.Thing("box", now, new),), "", "", "")
        return rearrange.Drawing(move, emptied(before, without, now), 0.0, ((cut(before, without, now), now, new),))

    drawings = [drawing(1, RED_AT, beside_blue, without_red), drawing(2, BLUE_AT, BLUE_TO, without_blue)]
    one, other = rearrange.carry_out(before, drawings), rearrange.carry_out(before, drawings[::-1])
    assert (one == other).all()
    assert (one[330:390, 830:842] == RED).all(), "the red box was painted over"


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
