"""Taking the changed spots out of an edited picture and putting them into the photo.

An image model answers with a whole new picture, and even a careful one repaints things
nobody asked about: told to lay down a watering can, it also gave a book on the shelf
another title. So its picture is never shown as it is. The photo stays the photo, and
only the spots that were meant to change are taken over from the edit.

Everything here is plain arithmetic on pixels (numpy and Pillow). Boxes are
(x0, y0, x1, y1) in pixels, the right and lower edge not included.
"""

from __future__ import annotations

import io
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from PIL import Image, ImageFilter, JpegImagePlugin

Box = tuple[int, int, int, int]

# A tile is the smallest piece that is kept or taken over.
TILE = 8
# How far a tile's colour has to be from the photo's, of 255, to count as changed. The
# same scene drawn twice differs by 3 to 8 on fine patterns.
CHANGED = 14.0
# The edge of a pasted spot fades into the photo over about this many pixels.
FADE = 6
# How far a spot may run beyond its place: a share of the place's size, and at least so
# many pixels. Room for a shadow, not for the item next to it, which the model often
# repaints as well.
BEYOND, BEYOND_LEAST = 0.2, 24


# ------------------------------------------------------------------ boxes ----


def clip(box: tuple[float, ...], width: int, height: int) -> Box:
    x0, y0, x1, y1 = box
    return (
        int(max(0, min(width, round(x0)))), int(max(0, min(height, round(y0)))),
        int(max(0, min(width, round(x1)))), int(max(0, min(height, round(y1)))),
    )


def grow(box: Box, share: float, least: int, width: int, height: int) -> Box:
    """The box with a margin: `share` of its own size, at least `least` pixels."""
    x0, y0, x1, y1 = box
    dx, dy = max(least, (x1 - x0) * share), max(least, (y1 - y0) * share)
    return clip((x0 - dx, y0 - dy, x1 + dx, y1 + dy), width, height)


def around(boxes: list[Box]) -> Box:
    return (
        min(b[0] for b in boxes), min(b[1] for b in boxes),
        max(b[2] for b in boxes), max(b[3] for b in boxes),
    )


def touch(a: Box, b: Box) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def moved(box: Box, crop: Box) -> Box:
    """A box of the photo in the coordinates of a crop, cut to it."""
    return clip(
        (box[0] - crop[0], box[1] - crop[1], box[2] - crop[0], box[3] - crop[1]),
        crop[2] - crop[0], crop[3] - crop[1],
    )


def crop_around(
    zones: list[Box], width: int, height: int, *, context: float = 0.35, smallest: int = 448
) -> Box:
    """The part of the photo an edit gets to see: the places and what stands around them.

    Never narrower than one to two, because the image model takes no strips.
    """
    x0, y0, x1, y1 = grow(around(zones), context, 64, width, height)
    want_w = max(x1 - x0, smallest, (y1 - y0) / 2)
    want_h = max(y1 - y0, smallest, (x1 - x0) / 2)

    def stretch(low: int, high: int, want: float, limit: int) -> tuple[int, int]:
        want = min(limit, round(want))
        low = round((low + high - want) / 2)
        low = max(0, min(limit - want, low))
        return low, low + want

    x0, x1 = stretch(x0, x1, want_w, width)
    y0, y1 = stretch(y0, y1, want_h, height)
    return x0, y0, x1, y1


def edit_size(width: int, height: int, pixels: int) -> tuple[int, int]:
    """The size to ask for: the crop's proportions, both edges a multiple of 16."""
    scale = (pixels / (width * height)) ** 0.5
    w, h = (max(16, 16 * round(edge * scale / 16)) for edge in (width, height))
    while w * h < 655_360:  # the least the image model accepts
        if w / h < width / height:
            w += 16
        else:
            h += 16
    return w, h


# ----------------------------------------------------------------- pixels ----


def _soft(picture: np.ndarray, radius: float) -> np.ndarray:
    return np.asarray(Image.fromarray(picture).filter(ImageFilter.GaussianBlur(radius)), dtype=np.float32)


def _sums(values: np.ndarray, radius: int) -> np.ndarray:
    """The sum over a square of `2 * radius + 1` pixels around each pixel."""
    padded = np.pad(values, ((radius + 1, radius), (radius + 1, radius)) + ((0, 0),) * (values.ndim - 2))
    total = padded.cumsum(0, dtype=np.float64).cumsum(1)
    size = 2 * radius + 1
    return total[size:, size:] - total[:-size, size:] - total[size:, :-size] + total[:-size, :-size]


def _best_shift(
    before: np.ndarray, after: np.ndarray, still: np.ndarray, reach: int
) -> tuple[int, int]:
    """By how many pixels the edit has to be moved to lie on the photo."""
    h, w = still.shape
    # Every other pixel is plenty, and four times as fast.
    a, seen = before.mean(2)[reach:-reach:2, reach:-reach:2], still[reach:-reach:2, reach:-reach:2]
    b = after.mean(2)
    if seen.sum() < 500:
        return 0, 0
    best = (float("inf"), 0, (0, 0))
    for dy in range(-reach, reach + 1):
        for dx in range(-reach, reach + 1):
            there = b[reach - dy: h - reach - dy: 2, reach - dx: w - reach - dx: 2]
            off = np.abs(a - there)[seen].mean()
            # A tie goes to the smaller shift.
            best = min(best, (round(float(off), 4), abs(dy) + abs(dx), (dy, dx)))
    return best[2]


def _tiles(values: np.ndarray) -> np.ndarray:
    """The mean of every tile; what is left over at the right and lower edge joins the last."""
    h, w = values.shape
    rows, cols = (np.arange(max(1, edge // TILE)) * TILE for edge in (h, w))
    total = np.add.reduceat(np.add.reduceat(values.astype(np.float64), rows, 0), cols, 1)
    return total / np.outer(np.diff(rows, append=h), np.diff(cols, append=w))


def _pixels(tiles: np.ndarray, h: int, w: int) -> np.ndarray:
    rows, cols = tiles.shape
    row = np.minimum(np.arange(h) // TILE, rows - 1)
    col = np.minimum(np.arange(w) // TILE, cols - 1)
    return tiles[row][:, col]


def _wider(tiles: np.ndarray, by: int = 1) -> np.ndarray:
    for _ in range(by):
        padded = np.pad(tiles, 1)
        tiles = np.logical_or.reduce([
            padded[1 + dy: padded.shape[0] - 1 + dy, 1 + dx: padded.shape[1] - 1 + dx]
            for dy in (-1, 0, 1) for dx in (-1, 0, 1)
        ])
    return tiles


def _reach(start: np.ndarray, allowed: np.ndarray) -> np.ndarray:
    """Every allowed tile that is connected to a starting tile."""
    found = start & allowed
    while True:
        more = _wider(found) & allowed
        if (more == found).all():
            return found
        found = more


def _filled(tiles: np.ndarray) -> np.ndarray:
    """Holes closed: a tile that cannot reach the border belongs to the spot around it."""
    outside = np.pad(~tiles, 1, constant_values=True)
    border = np.zeros_like(outside)
    border[0], border[-1], border[:, 0], border[:, -1] = True, True, True, True
    found = border & outside
    while True:
        more = found.copy()
        more[1:] |= found[:-1]
        more[:-1] |= found[1:]
        more[:, 1:] |= found[:, :-1]
        more[:, :-1] |= found[:, 1:]
        more &= outside
        if (more == found).all():
            return ~found[1:-1, 1:-1]
        found = more


@dataclass
class Spot:
    """What one edit may put into the photo: a crop's place, its new pixels and how much of each."""

    crop: Box
    pixels: np.ndarray  # uint8, the photo's crop with the change in it
    weight: np.ndarray  # 0 where the photo stays, 1 where the edit replaces it
    changed: float  # share of the zones that changed
    drift: float  # how far the edit is from the photo where nothing should change


def take_over(
    before: np.ndarray, after: np.ndarray, *, crop: Box, zones: list[Box],
    others: Sequence[Box] = (),
) -> Spot:
    """The changed spots of `after` that lie in or run into `zones`, laid over `before`.

    Both are the same crop, uint8 and equally large; `zones` and `others` (places that
    belong to another edit) are in the crop's coordinates.
    """
    h, w = before.shape[:2]
    zone, near = np.zeros((h, w), bool), np.zeros((h, w), bool)
    for box in zones:
        x0, y0, x1, y1 = box
        zone[y0:y1, x0:x1] = True
        x0, y0, x1, y1 = grow(box, BEYOND, BEYOND_LEAST, w, h)
        near[y0:y1, x0:x1] = True

    soft_before, soft_after = _soft(before, 1.5), _soft(after, 1.5)
    dy, dx = _best_shift(soft_before, soft_after, ~zone, 6)
    if dy or dx:
        # Rolled, then the strip that came in from the other side is the photo again.
        after = np.roll(after, (dy, dx), (0, 1))
        for axis, by in ((0, dy), (1, dx)):
            if by:
                strip = [slice(None)] * 2
                strip[axis] = slice(0, by) if by > 0 else slice(by, None)
                after[tuple(strip)] = before[tuple(strip)]
        soft_after = _soft(after, 1.5)

    # The model's light is often a shade off. Seen where nothing changed, and carried on
    # smoothly into the spots that did.
    gap = soft_before - soft_after
    middle = np.median(gap[~zone], axis=0) if (~zone).any() else np.zeros(3)
    still = np.abs(gap - middle).mean(2) < CHANGED
    reach = max(12, min(h, w) // 6)
    weight = _sums(still.astype(np.float32), reach)[..., None]
    pull = 0.02 * (2 * reach + 1) ** 2
    light = (_sums(gap * still[..., None], reach) + middle * pull) / (weight + pull)
    lit = np.clip(after + light, 0, 255)

    off = np.abs(gap - light).mean(2)
    drift = float(off[~zone].mean()) if (~zone).any() else 0.0
    tiles = (_tiles(off) > CHANGED) & (_tiles(near.astype(np.float32)) > 0.5)
    foreign = np.zeros((h, w), bool)
    for x0, y0, x1, y1 in others:
        foreign[y0:y1, x0:x1] = True
    tiles &= _tiles(foreign.astype(np.float32)) == 0
    in_zone = _tiles(zone.astype(np.float32)) > 0.25
    spot = _filled(_reach(tiles & in_zone, tiles))
    wide = _pixels(_wider(spot, 2), h, w) if spot.any() else np.zeros((h, w), bool)
    share = np.asarray(
        Image.fromarray((wide * 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(FADE)),
        dtype=np.float32,
    ) / 255
    share = np.where(foreign, 0, share)
    mixed = np.where(
        share[..., None] > 0,
        np.rint(before * (1 - share[..., None]) + lit * share[..., None]),
        before,
    ).astype(np.uint8)
    return Spot(
        crop=crop, pixels=mixed, weight=share,
        changed=float(spot[in_zone].mean()) if in_zone.any() else 0.0, drift=drift,
    )


def paste(photo: np.ndarray, spots: list[Spot]) -> np.ndarray:
    """The photo with the spots in it. Every other pixel is the photo's own."""
    result = photo.copy()
    for spot in spots:
        x0, y0, x1, y1 = spot.crop
        part = result[y0:y1, x0:x1]
        part[spot.weight > 0] = spot.pixels[spot.weight > 0]
    return result


# ------------------------------------------------------------------ files ----


def jpeg_like(picture: np.ndarray, photo: bytes) -> bytes:
    """Saved with the photo's own JPEG settings.

    The same settings on the same pixels give the same file blocks, so what was not
    touched comes out as it went in: 98.5 to 99% of these pixels equal, the rest off by
    one or two of 255. A higher quality changes a quarter of them.
    """
    source = Image.open(io.BytesIO(photo))
    settings: dict = {"quality": 90}
    if source.format == "JPEG":
        settings = {"qtables": source.quantization}
        sampling = JpegImagePlugin.get_sampling(source)
        if sampling >= 0:
            settings["subsampling"] = sampling
    buffer = io.BytesIO()
    Image.fromarray(picture).save(buffer, "JPEG", optimize=True, **settings)
    return buffer.getvalue()
