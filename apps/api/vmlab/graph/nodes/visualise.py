"""The AI-edited image: the user's own display with the top three actions applied.

This is the "Before / After" view from the client's design. It runs after the
text review has been saved, never before, so the reviews are on screen while the
picture is still being made and a failure here costs the picture and nothing
else.

It is an illustration, and the interface says so. An image model asked to apply
"improve the price signage" will draw what improved signage might look like; it
has not measured anything and its picture is a suggestion, not a forecast.

Two rules in the prompt carry most of the weight, and both were learned from
real photos rather than assumed:

* **Change as little as possible.** The first model tried redrew the whole
  scene -- new place settings, no table runner, an invented brand logo. An edit
  that replaces the display is no longer the user's display. The default model
  was chosen because it edits rather than redraws (see config.py), and the
  prompt repeats the instruction.
* **No legible prices, names or offers.** Asked to add price tickets, both
  models wrote specific prices -- "$199.99", "R6,499.00" -- in whatever currency
  they guessed. A fabricated price on a suggested display reads as a
  recommendation, so added signs must be blank or carry placeholder lines only.
"""

from __future__ import annotations

import asyncio
import io
import logging
from dataclasses import dataclass

from PIL import Image

from vmlab.config import get_settings
from vmlab.models.openrouter import OpenRouterClient

logger = logging.getLogger(__name__)

PROMPT = """Edit this photograph of a retail display. Apply ONLY these changes:

{actions}

Keep everything else exactly as it is: the same camera position and angle, the same
shop, walls, floor, fixtures, furniture, tableware and products. Change as little as
the actions require.

Any sign, price ticket, card or label you add must be blank or carry only soft,
unreadable placeholder lines. Never write prices, numbers, currencies, brand names,
product names or offers -- the retailer will supply their own. Do not add people.

The result must look like a real photograph of the same display after a visual
merchandiser has made these changes -- photorealistic, not an illustration."""

# Re-encoded to JPEG before storage: the model returns multi-megabyte PNGs, and
# this is viewed on phones in shops.
_JPEG_QUALITY = 85


@dataclass(frozen=True)
class EditedImage:
    data: bytes
    mime_type: str
    cost_usd: float
    model: str


def build_prompt(actions: list[str]) -> str:
    """The edit instruction, carrying the analysis's own ranked actions."""
    lines = "\n".join(f"{n}. {action.strip()}" for n, action in enumerate(actions, 1) if action.strip())
    return PROMPT.format(actions=lines)


def _to_jpeg(data: bytes) -> bytes:
    image = Image.open(io.BytesIO(data))
    if image.mode not in ("RGB", "L"):
        image = image.convert("RGB")
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=_JPEG_QUALITY, optimize=True)
    return buffer.getvalue()


async def edit_display(
    client: OpenRouterClient,
    *,
    photo: bytes,
    mime_type: str,
    actions: list[str],
) -> EditedImage:
    """Apply the actions to the photo. Raises on any failure; the caller records it."""
    settings = get_settings()
    if not actions:
        raise ValueError("no actions to apply")
    data, _mime, completion = await asyncio.wait_for(
        client.generate_image(
            model=settings.image_edit_model,
            prompt=build_prompt(actions),
            image_bytes=photo,
            mime_type=mime_type,
        ),
        timeout=settings.image_timeout_seconds,
    )
    return EditedImage(
        data=_to_jpeg(data),
        mime_type="image/jpeg",
        cost_usd=completion.cost_usd,
        model=completion.model,
    )
