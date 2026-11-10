"""The AI-edited image: the user's own display with the top actions applied.

The rules worth pinning down came from real photos, not from guessing: models
invented legible prices until told not to, and the cheaper model redrew whole
scenes. The prompt carries both lessons, and the client parses an image out of
a response format that differs from ordinary text completions.
"""

import base64
import io
import json

import httpx
import pytest
from PIL import Image

from vmlab.config import get_settings
from vmlab.graph.nodes import visualise
from vmlab.models.openrouter import Completion, OpenRouterClient, OpenRouterError


def png_bytes() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGBA", (64, 48), (200, 30, 60, 255)).save(buffer, format="PNG")
    return buffer.getvalue()


def test_the_prompt_carries_the_analysis_actions_in_order():
    prompt = visualise.build_prompt(["Add price tickets", "Clear the left shelf"])
    assert "1. Add price tickets" in prompt
    assert "2. Clear the left shelf" in prompt


def test_the_prompt_forbids_invented_prices_and_names():
    """Both models wrote "$199.99"-style prices until this rule existed."""
    prompt = visualise.build_prompt(["Add clear price tags"]).lower()
    assert "never write any words" in prompt and "prices" in prompt
    assert "brand names" in prompt and "product names" in prompt


def test_the_prompt_forbids_annotations():
    """An end-to-end run drew dashed arrows pointing at its own changes."""
    prompt = visualise.build_prompt(["x"]).lower()
    assert "do not draw arrows" in prompt


@pytest.mark.parametrize(
    ("action", "leaked"),
    [
        ('Add a banner reading "Complete the look with a denim jacket"', "complete the look"),
        ("Use a header such as ‘New Season’ in navy", "new season"),
        ("Show the price ₹2,499 on a ticket by the jacket", "2,499"),
        ("Price tickets at R6,499.00 and $199.99", "199.99"),
        ("Add a 20% off sign by the door", "20%"),
        ("Bring item 24499 forward", "24499"),
    ],
)
def test_wording_and_figures_in_an_action_never_reach_the_image_model(action, leaked):
    """The model copies what it is given; the prompt rule alone did not stop it."""
    prompt = visualise.build_prompt([action]).lower()
    assert leaked.lower() not in prompt


def test_an_ordinary_action_passes_through_unchanged():
    action = "Reposition the retailer's sign to eye level on the left"
    assert visualise.clean_action(action) == action


def test_the_prompt_asks_for_an_edit_not_a_redraw():
    prompt = visualise.build_prompt(["x"]).lower()
    assert "change as little as" in prompt
    assert "same camera position" in prompt


class EditStub:
    def __init__(self, *, fail=False, delay=0.0):
        self.fail, self.delay, self.prompts = fail, delay, []

    async def generate_image(self, *, model, prompt, image_bytes, mime_type):
        import asyncio

        self.prompts.append(prompt)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.fail:
            raise OpenRouterError("no image")
        return png_bytes(), "image/png", Completion(text="", model="stub-image", cost_usd=0.039)


async def test_an_edit_is_stored_as_jpeg():
    """The model returns multi-megabyte PNGs; this is viewed on phones in shops."""
    edited = await visualise.edit_display(
        EditStub(), photo=b"photo", mime_type="image/jpeg", actions=["Add signage"]
    )
    assert edited.mime_type == "image/jpeg"
    assert edited.data[:2] == b"\xff\xd8", "not a JPEG"
    assert edited.cost_usd == pytest.approx(0.039)


async def test_an_analysis_with_no_actions_is_not_sent_to_the_model():
    client = EditStub()
    with pytest.raises(ValueError):
        await visualise.edit_display(client, photo=b"p", mime_type="image/jpeg", actions=[])
    assert client.prompts == []


async def test_a_slow_image_is_abandoned(monkeypatch):
    monkeypatch.setattr(get_settings(), "image_timeout_seconds", 0.01)
    with pytest.raises(TimeoutError):
        await visualise.edit_display(
            EditStub(delay=1.0), photo=b"p", mime_type="image/jpeg", actions=["x"]
        )


def _client_answering(body: dict) -> OpenRouterClient:
    def handler(request: httpx.Request) -> httpx.Response:
        sent = json.loads(request.content)
        assert sent["modalities"] == ["image", "text"]
        part = sent["messages"][0]["content"][1]
        assert part["type"] == "image_url" and part["image_url"]["url"].startswith("data:image/jpeg;base64,")
        return httpx.Response(200, json=body)

    return OpenRouterClient(
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="https://openrouter.test")
    )


async def test_the_client_reads_the_image_from_message_images():
    data_url = "data:image/png;base64," + base64.b64encode(png_bytes()).decode()
    body = {
        "model": "google/gemini-2.5-flash-image",
        "choices": [{"message": {"content": "", "images": [{"type": "image_url", "image_url": {"url": data_url}}]}}],
        "usage": {"cost": 0.0393, "prompt_tokens": 1300, "completion_tokens": 1290},
    }
    data, mime, completion = await _client_answering(body).generate_image(
        model="m", prompt="p", image_bytes=b"jpeg", mime_type="image/jpeg"
    )
    assert data == png_bytes() and mime == "image/png"
    assert completion.cost_usd == pytest.approx(0.0393)
    assert "choices" not in completion.raw, "the base64 image must not be kept in memory twice"


async def test_a_text_only_answer_is_a_failure_not_a_result():
    """ "I can't edit this photo" is not an image."""
    body = {"choices": [{"message": {"content": "I can't edit this photo."}}], "usage": {}}
    with pytest.raises(OpenRouterError, match="no image"):
        await _client_answering(body).generate_image(
            model="m", prompt="p", image_bytes=b"jpeg", mime_type="image/jpeg"
        )


def test_the_prompt_says_what_the_display_is_selling():
    prompt = visualise.build_prompt(
        ["Move the hero to eye level"], display_type="window", hero_product="linen dress"
    )
    assert "It is a window display whose hero product is linen dress." in prompt


def test_display_context_never_carries_prices_or_quoted_names():
    about = visualise.describe_display("window", 'the "Riviera" linen dress £59')
    assert "£" not in about and "59" not in about and "Riviera" not in about
    assert "omitted" not in about
    assert "linen dress" in about


def test_no_display_context_leaves_the_prompt_as_before():
    assert visualise.describe_display(None, None) == ""
    assert visualise.build_prompt(["x"]).startswith(
        "Edit this photograph of a retail display. Apply ONLY these changes:"
    )

