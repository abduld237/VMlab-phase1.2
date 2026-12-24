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

The prompt alone did not hold that line. The ranked actions often quote the
wording a sign should carry, or a price, and the model copies what it is given:
an end-to-end run drew a "24499" ticket and a misspelt "Complete the look"
banner, plus dashed arrows pointing at its own changes. So quoted wording and
price-like figures are stripped from the actions before they reach the model
(`clean_action`), and the prompt forbids annotations.
"""

from __future__ import annotations

import asyncio
import io
import logging
import re
from dataclasses import dataclass
from typing import Any

from PIL import Image

from vmlab.config import get_settings
from vmlab.models.openrouter import OpenRouterClient

logger = logging.getLogger(__name__)

# Rewritten 2026-12-02. The first prompt said "change as little as the actions
# require" and carried only the three ranked actions -- often signage or pricing,
# which the no-text rule then reduced to a blank ticket. The result was an
# "after" that looked like the "before" with a few white cards on it, and on one
# photo the model still swapped the table and invented gnomes. So the edit now
# also applies a standard merchandiser reset with the products already there,
# carries the Creative specialist's physical fixes, and says plainly that the
# scene stays while the arrangement changes.
PROMPT = """Edit this photograph of a retail display to show it after a professional
visual merchandiser has reset it.

THE DISPLAY
This is a photograph of a real retail display.{about}

MAKE THESE CHANGES
Where a change asks for a sign, ticket, label, card or menu, draw a plain blank card
in that place with no words on it at all -- even when the change says what it
should say.
{actions}

THEN RESET THE DISPLAY LIKE A VISUAL MERCHANDISER, using only the products that are
already in the photograph:
- Turn every product so its front, label or print faces the camera; nothing
  side-on, upside down or hidden behind another item.
- Pull stock forward to the front edge of each shelf, table or tier and close any
  gaps, so rows and stacks look full and neat.
- Straighten rows, stacks and hangers; line them up level, with even spacing.
- Keep like products together, and keep colours together in clear blocks.
- Remove transit cartons, open boxes, loose packaging, shipping labels and clutter
  completely -- they must not appear anywhere in the picture.
- Keep the decorations and props, but place them tidily so they frame the products
  instead of covering them.

KEEP THE SCENE
The same camera position and angle, the same shop, walls, floor, ceiling and
lighting, and the same fixtures and furniture in the same places, shapes and
colours. Use the same products: do not add new products, decorations, props,
brands or fixtures, and do not change what the products are. Change the
arrangement, not the scene.

NEVER
Any sign, price ticket, card or label you add must be blank or carry only soft,
unreadable placeholder lines. Never write any words, letters, prices, numbers,
currencies, brand names, product names or offers on anything you add -- the
retailer will supply their own. Text already in the photograph stays as it is.
Do not draw arrows, lines, circles, callouts or any other annotation, and do not
add people.

RESULT
A photorealistic photograph of the same display, clearly tidier, fuller and more
organised than the original -- the difference should be obvious side by side --
as if a visual merchandiser had spent half an hour on it. Not an illustration."""

# Re-encoded to JPEG before storage: the model returns multi-megabyte PNGs, and
# this is viewed on phones in shops.
_JPEG_QUALITY = 85


@dataclass(frozen=True)
class EditedImage:
    data: bytes
    mime_type: str
    cost_usd: float
    model: str
    # Only from vmlab.graph.rearrange: which places changed, and what was left out and why.
    changes: dict[str, Any] | None = None


# Quoted wording in any of the usual quote styles, and price-like figures: a
# currency mark or code next to a number, a percentage, or a long number.
_QUOTED = re.compile(r"[\"“”][^\"“”]{1,120}[\"“”]|(?<!\w)['‘’][^'‘’]{2,120}['‘’](?!\w)")
_PRICE = re.compile(
    r"(?:[$£€₹৳¥R]|\b(?:USD|GBP|EUR|INR|BDT|ZAR|Rs\.?|Tk\.?))\s?\d[\d,.]*"
    r"|\d[\d,.]*\s?%|\b\d[\d,.]{3,}\b"
)


def clean_action(action: str) -> str:
    """An action with the wording and figures the image model would copy removed."""
    action = _QUOTED.sub("(wording omitted)", action)
    action = _PRICE.sub("(figure omitted)", action)
    return re.sub(r"\s{2,}", " ", action).strip()


def describe_display(display_type: str | None, hero_product: str | None) -> str:
    """One sentence on what the display is, when the user said.

    Tells the model what the changes are for -- "move the hero item to eye
    level" means little without knowing the hero is the linen dress -- so the
    edit lands on the right products. Cleaned like the actions: a product name
    in quotes or with a price would otherwise be copied onto a sign, so both
    are dropped here rather than marked as omitted.
    """
    def clean(text: str | None) -> str:
        text = _QUOTED.sub("", text or "")
        text = _PRICE.sub("", text)
        return re.sub(r"\s{2,}", " ", text).strip(" .,-")

    kind = clean(display_type)
    hero = clean(hero_product)
    if kind and hero:
        return f" It is a {kind} display whose hero product is {hero}."
    if kind:
        return f" It is a {kind} display."
    if hero:
        return f" Its hero product is {hero}."
    return ""


# How many of the Creative specialist's recommendations join the actions. They
# are the physical, drawable fixes; more than a few makes the edit lose focus.
MAX_VM_FIXES = 3


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z]{4,}", text.lower())}


def _overlaps(text: str, others: list[str]) -> bool:
    """True when `text` largely repeats one of `others` (shared content words)."""
    mine = _words(text)
    if not mine:
        return True
    return any(len(mine & _words(o)) / len(mine) >= 0.6 for o in others)


def build_prompt(
    actions: list[str],
    *,
    display_type: str | None = None,
    hero_product: str | None = None,
    vm_fixes: list[str] | None = None,
) -> str:
    """The edit instruction: the ranked actions, then the Creative specialist's fixes.

    Both are cleaned of quoted wording and figures. A fix that repeats an action
    is left out rather than asking for the same change twice.
    """
    steps = [c for c in (clean_action(a) for a in actions) if c]
    for fix in vm_fixes or []:
        cleaned = clean_action(fix)
        if len(steps) >= len(actions) + MAX_VM_FIXES:
            break
        if cleaned and not _overlaps(cleaned, steps):
            steps.append(cleaned)
    lines = "\n".join(f"{n}. {step}" for n, step in enumerate(steps, 1))
    return PROMPT.format(about=describe_display(display_type, hero_product), actions=lines)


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
    display_type: str | None = None,
    hero_product: str | None = None,
    vm_fixes: list[str] | None = None,
) -> EditedImage:
    """Apply the actions to the photo. Raises on any failure; the caller records it."""
    settings = get_settings()
    if not actions:
        raise ValueError("no actions to apply")
    data, _mime, completion = await asyncio.wait_for(
        client.generate_image(
            model=settings.image_edit_model,
            prompt=build_prompt(
                actions, display_type=display_type, hero_product=hero_product, vm_fixes=vm_fixes
            ),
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
