"""The marked photo: every point of the review where it belongs, and nothing changed."""

from __future__ import annotations

import json

import pytest

from tests.test_rearrange import (
    ACTIONS,
    BLUE_AT,
    FINDINGS,
    HEIGHT,
    RED_AT,
    RED_TO,
    WIDTH,
    Models,
    jpeg,
    shop,
    thing,
)
from vmlab.graph import marks
from vmlab.models.openrouter import Completion


class Finder(Models):
    """Stands in for the model: `found` is what it sees in the whole photo."""

    def __init__(self, found, **kwargs):
        super().__init__([], **kwargs)
        self.found, self.asked = found, ""

    async def complete(self, **kwargs):
        if kwargs["schema_name"] == "marks":
            self.asked = kwargs["messages"][0]["content"][0]["text"]
            return Completion(text=json.dumps({"points": self.found}), model="m", cost_usd=0.02)
        return await super().complete(**kwargs)


def found(point, *boxes, kind="move", caption="Slide the red box right", whole=True):
    return {"point": point, "kind": kind, "caption": caption, "marks": [
        {"what": item["what"], "at": item["now"], "whole": whole, "to": item["new"]} for item in boxes
    ]}


SLIDE = found(1, thing(RED_AT, RED_TO))
TICKET = found(2, thing(BLUE_AT), kind="add", caption="Add a price ticket")


async def mark(models, findings=FINDINGS, actions=ACTIONS):
    return await marks.mark_display(models, photo=jpeg(shop()), findings=findings, actions=actions)


async def test_every_point_gets_its_place_and_no_picture_is_drawn():
    models = Finder([TICKET, SLIDE])
    marked = await mark(models)
    assert marked.data == b"" and not models.images, "the photo has to stay as it is"
    assert marked.changes["size"] == [WIDTH, HEIGHT]
    first, second = marked.changes["points"]
    assert (first["n"], first["kind"], first["action"], first["sources"]) == (1, "move", 1, ["VM-004.26"])
    assert first["caption"] == "Slide the red box right" and first["advice"] == ACTIONS[0]["action"]
    assert first["marks"][0]["at"] == [12.5, 33.3, 19.2, 46.7]
    assert (second["n"], second["kind"]) == (2, "add") and second["marks"][0]["to"] is None
    assert marked.cost_usd == pytest.approx(0.02 + 0.005)


async def test_what_moves_gets_its_outline_and_the_exact_place():
    lower = [200, 400, 500, 860]  # on the enlarged picture, its foot a little lower than planned
    marked = await mark(Finder([SLIDE], measured={1: {"new": lower}}))
    (shown,) = marked.changes["points"][0]["marks"]
    assert shown["shape"] == [[[12.49, 33.33], [19.16, 33.33], [19.16, 46.67], [12.49, 46.67]]]
    assert shown["to"] != [25.0, 33.3, 31.7, 46.7]
    assert shown["to"][2] - shown["to"][0] == pytest.approx(shown["at"][2] - shown["at"][0], abs=0.2)


@pytest.mark.parametrize("answer", [{"whole": False}, {"fits": False}, {"room": [400, 460]}])
async def test_what_cannot_slide_keeps_its_arrow(answer):
    marked = await mark(Finder([SLIDE], measured={1: answer}))
    assert marked.changes["points"][0]["marks"] == [
        {"at": [12.5, 33.3, 19.2, 46.7], "to": [25.0, 33.3, 31.7, 46.7], "shape": None}
    ]


async def test_what_is_partly_covered_gets_its_arrow_without_a_closer_look():
    models = Finder([found(1, thing(RED_AT, RED_TO), whole=False)])
    marked = await mark(models)
    assert not models.looks and marked.cost_usd == pytest.approx(0.02)
    (shown,) = marked.changes["points"][0]["marks"]
    assert shown["to"] == [25.0, 33.3, 31.7, 46.7] and shown["shape"] is None


async def test_a_closer_look_that_fails_costs_only_the_outline():
    def broken(_):
        raise TimeoutError

    marked = await mark(Finder([SLIDE, TICKET], measured={1: broken}))
    assert [p["n"] for p in marked.changes["points"]] == [1, 2]
    assert marked.changes["points"][0]["marks"][0]["to"] and not marked.changes["points"][0]["marks"][0]["shape"]


async def test_a_thing_that_stays_does_not_stop_the_other_one_from_sliding():
    marked = await mark(Finder([found(1, thing(BLUE_AT), thing(RED_AT, RED_TO))]))
    stays, slides = marked.changes["points"][0]["marks"]
    assert stays == {"at": [70.8, 33.3, 77.5, 46.7], "to": None, "shape": None}
    assert slides["at"] == [12.5, 33.3, 19.2, 46.7] and slides["to"] and slides["shape"]


async def test_two_things_for_the_same_spot_do_not_slide_there_together():
    """Photo 8: a small pot went to the free third of a shelf, and a large one right on top of it."""
    marked = await mark(Finder([SLIDE, found(3, thing(BLUE_AT, RED_TO)), TICKET]))
    assert [(p["n"], p["alone"]) for p in marked.changes["points"]] == [(1, False), (2, False), (3, True)]
    assert marked.changes["points"][2]["marks"][0]["shape"], "looked at alone, it still slides"


async def test_only_something_that_moves_gets_an_arrow():
    for kind in ("take_away", "add", "turn", "replace"):
        models = Finder([found(1, thing(RED_AT, RED_TO), kind=kind)])
        marked = await mark(models)
        assert marked.changes["points"][0]["marks"][0]["to"] is None and not models.looks


async def test_nonsense_is_ignored_and_a_point_without_a_place_is_still_listed():
    marked = await mark(Finder([
        SLIDE, found(1, thing(BLUE_AT)), found(99, thing(BLUE_AT)), found(3, thing([5, 5, 6, 6]), kind="turn"),
    ]))
    assert [(p["n"], len(p["marks"])) for p in marked.changes["points"]] == [(1, 1), (3, 0)]


async def test_without_points_or_without_an_answer_it_says_so():
    with pytest.raises(ValueError):
        await mark(Finder([SLIDE]), findings=[], actions=[])
    broken = Finder([{"point": 1}])
    with pytest.raises(ValueError):
        await mark(broken)


async def test_the_model_reads_every_point_and_the_size_it_measures_on():
    models = Finder([SLIDE])
    await mark(models)
    assert all(item["observation"] in models.asked for item in FINDINGS)
    assert f"{WIDTH} pixels wide and {HEIGHT} pixels tall" in models.asked
