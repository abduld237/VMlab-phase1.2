"""Generate the web app's lifestyle imagery with the image model the app already uses.

The client's design leans on warm retail-interior photography. Stock photos would
need licensing; these are generated once, reviewed by eye, and committed under
apps/web/public/images/, so they are ours to use. Re-run to regenerate one or all:

    python scripts/generate_ui_images.py            # all
    python scripts/generate_ui_images.py welcome    # just one

Each costs about $0.04. Look at every result before committing: reject any with
text, logos, people or obvious artefacts and run that one again.
"""

import asyncio
import base64
import io
import os
import sys
from pathlib import Path

import httpx
from PIL import Image

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "apps", "api"))
from vmlab.config import get_settings  # noqa: E402

MODEL = "google/gemini-2.5-flash-image"
OUT = Path(__file__).resolve().parent.parent / "apps" / "web" / "public" / "images"
LONG_EDGE = 1600

STYLE = (
    "Editorial interior photograph for a premium visual-merchandising brand. Warm minimalist "
    "retail styling: cream, oat and sand palette, soft natural daylight with gentle warm accent "
    "light, matte ceramics, linen, light oak, one green plant. Calm, airy, lots of negative space, "
    "shallow depth of field, photorealistic. Absolutely no people, no logos, no brand names, no "
    "readable text or lettering anywhere, no price tags."
)

SCENES = {
    "welcome": (
        "A styled light-oak shelf scene: two ceramic vases with olive branches, a textured stone "
        "bowl on two stacked plain linen-covered books, a small round ceramic object, and to the "
        "right integrated wall shelving with soft warm LED strip lighting holding folded linen and "
        "a ceramic jug. Cream plaster wall. Wide composition, objects in the lower half, empty wall "
        "above. Portrait orientation."
    ),
    "auth": (
        "An inspiration wall: neatly pinned paper swatches, fabric samples and blank photo prints in "
        "warm neutrals above a light-oak shelf styled with a vase of dried branches, stacked plain "
        "books and a ceramic bowl. Landscape orientation, wall fills the frame."
    ),
    "brand": (
        "A floating light-oak shelf with a framed blank card showing three colour blocks (deep "
        "maroon, sand, soft white), a matte cream vase with a leafy branch, a small stone sphere and "
        "a stack of plain linen books. Cream wall, warm side light. Landscape orientation."
    ),
    "boutique": (
        "A calm boutique interior: a low pale plinth display table styled with folded knitwear, "
        "ceramics and a plant, a slim rail of neutral garments behind, warm ceiling spotlights, "
        "fluted oak wall panels. Eye-level view, landscape orientation."
    ),
    "studio": (
        "A soft moodboard flat-lay seen from above on a cream linen surface: fabric swatches, paint "
        "chips in warm neutrals, a sprig of dried grass, a small ceramic dish, blank photo prints. "
        "Landscape orientation."
    ),
}


async def generate(client: httpx.AsyncClient, name: str, scene: str) -> float:
    response = await client.post(
        "/chat/completions",
        json={
            "model": MODEL,
            "modalities": ["image", "text"],
            "messages": [{"role": "user", "content": f"{scene}\n\n{STYLE}"}],
            "usage": {"include": True},
        },
    )
    response.raise_for_status()
    body = response.json()
    message = (body.get("choices") or [{}])[0].get("message") or {}
    images = message.get("images") or []
    if not images:
        raise RuntimeError(f"{name}: no image returned ({str(body)[:200]})")
    data_url = images[0]["image_url"]["url"]
    raw = base64.b64decode(data_url.split(",", 1)[1])

    image = Image.open(io.BytesIO(raw)).convert("RGB")
    image.thumbnail((LONG_EDGE, LONG_EDGE))
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"{name}.webp"
    image.save(path, "WEBP", quality=80, method=6)
    cost = float((body.get("usage") or {}).get("cost") or 0)
    print(f"{path.name}: {image.width}x{image.height}, {path.stat().st_size // 1024}KB, ${cost:.4f}")
    return cost


async def main(names: list[str]) -> None:
    settings = get_settings()
    async with httpx.AsyncClient(
        base_url=settings.openrouter_base_url,
        headers={"Authorization": f"Bearer {settings.openrouter_api_key}"},
        timeout=120,
    ) as client:
        costs = await asyncio.gather(*(generate(client, n, SCENES[n]) for n in names))
    print(f"total ${sum(costs):.4f}")


if __name__ == "__main__":
    chosen = sys.argv[1:] or list(SCENES)
    unknown = [n for n in chosen if n not in SCENES]
    if unknown:
        sys.exit(f"unknown image(s): {unknown}; choose from {list(SCENES)}")
    asyncio.run(main(chosen))
