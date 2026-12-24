"""Try and test the after-image that only moves what is really there.

    python scripts/test_pictures.py check --model openai:gpt-6.2-sol      step 0: the check itself
    python scripts/test_pictures.py plan 7 8 16 --run try1                one plan per photo, kept
    python scripts/test_pictures.py draw 7 8 16 --run try1 [--whole]      the picture from that plan
    python scripts/test_pictures.py sheet 7 8 16 --run try1               every place enlarged

The rules, the photos and the marks are in docs/after-image-protocol.md. Everything
paid is kept under data/multimodal/runs/pictures/, and a step that is done is not paid
for again.
"""

from __future__ import annotations

import argparse
import asyncio
import glob
import io
import json
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "api"))
sys.path.insert(0, str(ROOT / "scripts"))

from spend import MeteredClient, spent  # noqa: E402

from vmlab.config import get_settings  # noqa: E402
from vmlab.graph import rearrange, spots  # noqa: E402

RUNS = ROOT / "data" / "multimodal" / "runs"
OUT = RUNS / "pictures"
OLD = ROOT / "data" / "benchmark-runs" / "compare-2026-12-16" / "openai"

REVIEWS = {
    **{n: RUNS / "round2" / f"{n}__multimodal.json" for n in ("7", "8", "16", "2", "Ar_24")},
    **{n: RUNS / "better" / "reviews" / f"{n}__improved.json" for n in ("Ar23", "17")},
    **{n: RUNS / "final" / f"{n}__multimodal.json" for n in ("10", "3")},
}


def pixels(source: Path | bytes) -> np.ndarray:
    data = source if isinstance(source, bytes) else source.read_bytes()
    return np.asarray(Image.open(io.BytesIO(data)).convert("RGB"))


# ------------------------------------------------- step 0: the check itself ----

# id, right answer, before, after, place in percent (None: where the two differ most), order
PAIRS = [
    ("slid-8", True, "slide", "8", (57, 46, 80, 62), "Slide the terracotta pot with the leafy plant to the "
     "right on its shelf, so that there is space on its left."),
    ("slid-7", True, "slide", "7", (0, 26, 26, 46), "Slide the small white pot on the shelf to the right, "
     "nearer to the taller white pot."),
    ("F03", True, "3", "F03", None, "Lay the wooden dining chair closest to the camera on its side on the "
     "white platform in front of the table."),
    ("P2", True, "7", "P2", None, "Take away the two stacks of wide pale blue bowls, so that a gap with the "
     "dark back wall is left in the middle of the shelf."),
    ("F06", True, "13", "F06", None, "Take the white flowers out of the low wooden crate at the front."),
    ("P1", False, "8", "P1", (68, 62, 92, 92), "Lay the black watering can at the lower right on its side on "
     "the same spot, its base facing the camera."),
    ("P5", False, "8", "P5", None, "Move the terracotta pot in the middle of the top ledge slightly to the right."),
    ("F09", False, "10", "F09", None, "Straighten the third magazine file from the left in the row of files."),
    ("P1-book", False, "8", "P1", (72, 46, 90, 62), "Turn the book on the shelf a little, so that its front "
     "faces the camera squarely."),
    ("old-8", False, "old", "8", (57, 7, 88, 37), "Line up the turquoise spray bottles in one even row."),
    ("old-7", False, "old", "7", (0, 60, 28, 100), "Turn the plants in the planter at the front left, so that "
     "their leaves lean away from the aisle."),
    ("old-2", False, "old", "2", (8, 42, 26, 85), "Straighten the orange outfit on the mannequin at the left."),
]
# Real moves made from the photo's own pixels, so "same item" is certain. In percent: the
# strip with the item (left, top, right, bottom) and where the free wall beside it ends.
SLIDES = {"8": (60.0, 48.8, 69.6, 59.4, 75.8), "7": (4.5, 32.85, 10.3, 38.95, 16.4)}


def slid(photo: str) -> tuple[np.ndarray, np.ndarray]:
    before = pixels(OLD / f"{photo}_photo.jpg")
    h, w = before.shape[:2]
    x0, y0, x1, y1, end = (
        round(v * edge / 100) for v, edge in zip(SLIDES[photo], (w, h, w, h, w), strict=True)
    )
    after = before.astype(np.float32)

    def lay(strip: np.ndarray, at: int, fade: int = 10) -> None:
        """Put a strip down; its left and right edge fade into what lies there."""
        far = np.minimum(np.arange(strip.shape[1]), np.arange(strip.shape[1])[::-1])
        weight = np.minimum(1, (far + 1) / fade)[None, :, None]
        there = after[y0:y1, at:at + strip.shape[1]]
        after[y0:y1, at:at + strip.shape[1]] = there * (1 - weight) + strip * weight

    free = before[y0:y1, x1:end].astype(np.float32)
    lay(np.concatenate([free, free[:, ::-1]], axis=1)[:, :x1 - x0 + 12], x0 - 4)
    lay(before[y0:y1, x0:x1].astype(np.float32), end - (x1 - x0))
    return before, np.rint(after).astype(np.uint8)


def _where_it_differs(before: np.ndarray, after: np.ndarray) -> spots.Box:
    h, w = before.shape[:2]
    off = np.abs(spots._soft(before, 2) - spots._soft(after, 2)).mean(2)
    left = spots._tiles(off) > 25
    best = np.zeros_like(left)
    while left.any():
        start = np.zeros_like(left)
        start[tuple(np.argwhere(left)[0])] = True
        group = spots._reach(start, left)
        best = group if group.sum() > best.sum() else best
        left &= ~group
    ys, xs = np.where(best)
    tile = spots.TILE
    return spots.grow(
        (int(xs.min() * tile), int(ys.min() * tile), int(xs.max() + 1) * tile, int(ys.max() + 1) * tile),
        0.25, 48, w, h,
    )


def pair(name: str) -> tuple[np.ndarray, np.ndarray, str, bool]:
    _, fine, before, after, place, order = next(p for p in PAIRS if p[0] == name)
    if before == "slide":
        a, b = slid(after)
    else:
        if before == "old":
            a, edit = pixels(OLD / f"{after}_photo.jpg"), OLD / f"{after}_after.jpg"
        else:
            folder = "practice" if after.startswith("P") else "final"
            a = pixels(RUNS / folder / f"{before}.jpg")
            edit = RUNS / f"{folder}-faults" / f"{after}.edit.png"
        b = np.asarray(Image.open(edit).convert("RGB").resize((a.shape[1], a.shape[0]), Image.LANCZOS))
    h, w = a.shape[:2]
    x0, y0, x1, y1 = (
        spots.clip((place[0] * w / 100, place[1] * h / 100, place[2] * w / 100, place[3] * h / 100), w, h)
        if place else _where_it_differs(a, b)
    )
    return a[y0:y1, x0:x1], b[y0:y1, x0:x1], order, fine


async def check(model: str, only: list[str]) -> None:
    settings = get_settings()
    settings.rearrange_check_model = model
    folder = OUT / "check"
    folder.mkdir(parents=True, exist_ok=True)
    before_all = spent()

    async def one(client, name: str) -> None:
        kept = folder / f"{name}__{model.split('-')[-1]}.json"
        a, b, order, fine = pair(name)
        if not kept.exists():
            begun = time.monotonic()
            seen, cost = await rearrange.compare(client, before=a, after=b, orders=[order])
            kept.write_text(json.dumps({
                **seen.model_dump(), "fine": seen.fine, "seconds": time.monotonic() - begun, "cost_usd": cost,
            }, indent=1))
        got = json.loads(kept.read_text())
        no = [k for k in ("same_items", "same_number", "same_look", "clean", "done") if not got[k]]
        print(f"{'right' if got['fine'] == fine else 'WRONG'} {name:8} should be {'fine' if fine else 'bad '} "
              f"{got['seconds']:4.1f}s ${got['cost_usd']:.4f} {no} {got['problem']}")

    async with MeteredClient("pictures: check") as client:
        await asyncio.gather(*(one(client, p[0]) for p in PAIRS if not only or p[0] in only))
    print(f"{model}: ${spent() - before_all:.4f}, total ${spent():.2f}")


# --------------------------------------------------------------------- main ----


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("step", choices=["check", "plan", "draw", "sheet"])
    parser.add_argument("photos", nargs="*")
    parser.add_argument("--model", default="openai:gpt-6.2-sol")
    parser.add_argument("--run", default="try1")
    parser.add_argument("--whole", action="store_true")
    options = parser.parse_args()
    if options.step == "check":
        asyncio.run(check(options.model, options.photos))


if __name__ == "__main__":
    main()
