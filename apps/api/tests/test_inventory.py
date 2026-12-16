"""The traffic-light inventory: box hygiene and the percentage maths."""

from __future__ import annotations

import io
import json
import os
import sys

import pytest
from PIL import Image

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from vmlab.graph.nodes import inventory  # noqa: E402
from vmlab.graph.nodes.inventory import InventoryObject, clean, summarise  # noqa: E402
from vmlab.models.openrouter import Completion, OpenRouterError  # noqa: E402


def obj(i, box, status="green", uncertainty=""):
    return InventoryObject(
        id=i, box_2d=box, label=f"thing {i}", object_class="product",
        role="merchandise", status=status, uncertainty=uncertainty,
    )


def test_shares_use_one_denominator_and_total_100():
    objects = [{"status": s, "object_class": "product"} for s in ["green"] * 6 + ["amber"] * 3 + ["red"]]
    summary = summarise(objects)
    assert summary["total"] == 10
    assert summary["counts"] == {"green": 6, "amber": 3, "red": 1}
    assert summary["percent"] == {"green": 60.0, "amber": 30.0, "red": 10.0}
    assert sum(summary["percent"].values()) == pytest.approx(100.0)
    assert summary["basis"] == "ai_self_assessment", "not accuracy until an expert validates"


def test_an_empty_inventory_does_not_divide_by_zero():
    assert summarise([])["percent"] == {"green": 0.0, "amber": 0.0, "red": 0.0}


def test_undrawable_boxes_are_dropped_and_ids_renumbered():
    kept = clean([
        obj(1, [100, 100, 200, 200]),
        obj(2, [100, 100, 101, 300]),          # zero height
        obj(3, [10, 20, 30]),                  # three numbers
        obj(4, [500, 600, 400, 300], "amber", "cup: prop or merchandise?"),  # corners swapped
        obj(5, [-50, 0, 1200, 900]),           # off the grid
    ])
    assert [o["id"] for o in kept] == [1, 2, 3]
    assert kept[1]["box_2d"] == [400, 300, 500, 600], "corners put in order"
    assert kept[2]["box_2d"] == [0, 0, 1000, 900], "clamped to the grid"


def test_green_objects_carry_no_uncertainty_note():
    kept = clean([obj(1, [0, 0, 100, 100], "green", "stray note")])
    assert kept[0]["uncertainty"] == ""


class _Client:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    async def complete(self, **kwargs):
        self.calls.append(kwargs)
        return Completion(text=self.replies.pop(0), model=kwargs["model"], cost_usd=0.01)


def _photo() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (3000, 2000), (200, 200, 200)).save(buffer, "JPEG")
    return buffer.getvalue()


GOOD = json.dumps({"objects": [
    {"id": 7, "box_2d": [0, 0, 500, 500], "label": "vase", "object_class": "product",
     "role": "merchandise", "status": "green", "uncertainty": ""},
    {"id": 9, "box_2d": [500, 500, 900, 900], "label": "cup", "object_class": "other",
     "role": "unclear", "status": "amber", "uncertainty": "prop or a customer's cup"},
]})


async def test_build_retries_a_cut_off_answer_and_sums_the_cost():
    client = _Client(['{"objects": [{"id": 1, "box_2d": [0,', GOOD])
    result = await inventory.build_inventory(client, photo=_photo())
    assert len(client.calls) == 2
    assert result.cost_usd == pytest.approx(0.02)
    assert [o["id"] for o in result.objects] == [1, 2]
    assert result.summary["counts"] == {"green": 1, "amber": 1, "red": 0}
    # The photo sent is downsized for the call, never the stored original.
    url = client.calls[0]["messages"][0]["content"][1]["image_url"]["url"]
    assert url.startswith("data:image/jpeg;base64,")
    assert client.calls[0]["json_schema"]["additionalProperties"] is False


async def test_build_gives_up_after_two_bad_answers():
    client = _Client(["not json", "still not"])
    with pytest.raises(OpenRouterError):
        await inventory.build_inventory(client, photo=_photo())


def test_pixel_boxes_are_converted_to_the_grid():
    # x 100-300 of 1000 px wide, y 50-150 of 500 px tall
    kept = clean([obj(1, [100, 50, 300, 150])], pixel_size=(1000, 500))
    assert kept[0]["box_2d"] == [100, 100, 300, 300]


async def test_openai_models_are_asked_for_pixels_and_others_for_the_grid(monkeypatch):
    from vmlab.config import get_settings

    for model, expect in (("openai:gpt-6.2-sol", "PIXELS"), ("google/gemini-3.8-flash", "0 to 1000")):
        monkeypatch.setattr(get_settings(), "inventory_model", model)
        client = _Client([GOOD])
        await inventory.build_inventory(client, photo=_photo())
        prompt = client.calls[0]["messages"][0]["content"][0]["text"]
        assert expect in prompt and "{box_rule}" not in prompt
        detail = client.calls[0]["messages"][0]["content"][1]["image_url"].get("detail")
        assert (detail == "high") == model.startswith("openai:")
