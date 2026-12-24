"""Moving things inside a photo without redrawing them.

An image model answers with a whole new picture, and even a careful one repaints things
nobody asked about: told to lay down a watering can, it also gave a book on the shelf
another title. Told to move an item, it draws a similar one at the new place. What it
does well is to take something away and continue what was behind it. So it is only asked
for that, and the rest is done here:

* `fit`: the edit is laid on the photo, with its small shifts and shades of light removed.
* `cut_out`: the item is what differs between the photo with it and the edit without it.
* `empty`: only what the item covered is taken from the edit, the photo stays the photo.
* `lay`: the item's own pixels are put down at the new place, with their shadow.

Everything here is plain arithmetic on pixels (numpy and Pillow). Boxes are
(x0, y0, x1, y1) in pixels, the right and lower edge not included.
"""

from __future__ import annotations

import io
from collections.abc import Callable, Sequence
from dataclasses import dataclass

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

Box = tuple[int, int, int, int]
Outline = Sequence[tuple[float, float]]

# How far a colour has to be from the photo's, of 255, to count as changed. The same scene
# drawn twice differs by 3 to 8 on fine patterns.
CHANGED = 14.0
# The edge of an emptied spot fades into the photo over about this many pixels.
FADE = 6
# An item's box is never quite tight: so much around it belongs to its place, as a share
# of its size and at least so many pixels.
MARGIN, MARGIN_LEAST = 0.08, 10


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


def place(item: Box, width: int, height: int) -> Box:
    return grow(item, MARGIN, MARGIN_LEAST, width, height)


def crop_around(
    items: list[Box], width: int, height: int, *, context: float = 0.35, smallest: int = 448
) -> Box:
    """The part of the photo an edit gets to see: the items and what stands around them.

    Never narrower than one to two, because the image model takes no strips.
    """
    zones = [place(item, width, height) for item in items]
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


def _no_sharper(edit: np.ndarray, photo: np.ndarray, still: np.ndarray) -> np.ndarray:
    """The edit, blurred if it is crisper than the photo where both show the same."""
    def detail(picture: np.ndarray) -> float:
        grey = picture.mean(2)
        steps = np.abs(np.diff(grey, axis=0))[:, :-1] + np.abs(np.diff(grey, axis=1))[:-1]
        return float(steps[still[:-1, :-1]].mean())

    if still.sum() < 2000:
        return edit
    goal, result = 1.08 * detail(photo), edit
    for radius in (0.4, 0.6, 0.8, 1.0, 1.3, 1.7, 2.2):
        if detail(result) <= goal:
            break
        result = _soft(edit, radius)
    return np.rint(result).astype(np.uint8)


def _connected(allowed: np.ndarray) -> Callable[[np.ndarray], np.ndarray]:
    """A function that spreads a start over every allowed pixel it is connected to."""
    def runs(mask: np.ndarray) -> np.ndarray:
        """For each pixel the number of the unbroken run it belongs to in its row, 0 for none."""
        begins = mask & ~np.pad(mask, ((0, 0), (1, 0)))[:, :-1]
        return np.cumsum(begins.ravel()).reshape(mask.shape) * mask

    ways = (runs(allowed), runs(allowed.T).T)

    def spread(start: np.ndarray) -> np.ndarray:
        found = start & allowed
        while True:
            more = found
            for ids in ways:  # a run that is touched anywhere is reached as a whole
                hit = np.zeros(int(ids.max()) + 1, bool)
                hit[ids[more]] = True
                more = hit[ids] & allowed
            if (more == found).all():
                return found
            found = more

    return spread


def _filled(mask: np.ndarray) -> np.ndarray:
    """Holes closed: what cannot reach the border belongs to the shape around it."""
    outside = np.pad(~mask, 1, constant_values=True)
    border = np.zeros_like(outside)
    border[0], border[-1], border[:, 0], border[:, -1] = True, True, True, True
    return ~_connected(outside)(border)[1:-1, 1:-1]


def _parts(mask: np.ndarray, most: int = 40) -> list[np.ndarray]:
    """The connected parts, the largest first."""
    left, parts, spread = mask.copy(), [], _connected(mask)
    while left.any() and len(parts) < most:
        start = np.zeros_like(left)
        start.flat[np.argmax(left)] = True
        parts.append(spread(start))
        left &= ~parts[-1]
    return sorted(parts, key=lambda part: -int(part.sum()))


def _thick(mask: np.ndarray, by: int) -> np.ndarray:
    picture = Image.fromarray((mask * 255).astype(np.uint8))
    return np.asarray(picture.filter(ImageFilter.MaxFilter(2 * by + 1))) > 0


def _thin(mask: np.ndarray, by: int) -> np.ndarray:
    return ~_thick(~mask, by)


def _blur(values: np.ndarray, radius: float) -> np.ndarray:
    """A Gaussian blur of numbers of any size, without rounding them to 0 to 255."""
    reach = max(1, round(3 * radius))
    line = np.exp(-0.5 * (np.arange(-reach, reach + 1) / radius) ** 2)
    line /= line.sum()
    for axis in (0, 1):
        wide = np.pad(values, [(reach, reach) if a == axis else (0, 0) for a in (0, 1)], mode="edge")
        size = values.shape[axis]
        values = sum(
            part * np.take(wide, range(n, n + size), axis) for n, part in enumerate(line)
        )
    return values


def _blurred(values: np.ndarray, radius: float) -> np.ndarray:
    picture = Image.fromarray(np.rint(np.clip(values, 0, 1) * 255).astype(np.uint8))
    return np.asarray(picture.filter(ImageFilter.GaussianBlur(radius)), dtype=np.float32) / 255


def _shadow(own: np.ndarray, behind: np.ndarray, cover: np.ndarray) -> np.ndarray:
    """How much darker the item made the surface beside it: 0 is not at all.

    Only an even darkening counts. If the colours changed too, something was redrawn there,
    and that is no shadow. A deep shadow is lit by other lamps than what is around it, so
    the darker it is, the more its colour may shift.
    """
    share = (_soft(own, 3) + 4) / (_soft(behind, 3) + 4)
    level = share.mean(2)
    even = np.abs(share - level[..., None]).max(2) < 0.07 + 0.25 * np.clip(0.95 - level, 0, 0.5)
    dark = np.where(even & (level < 0.95) & (cover < 0.5), 1 - np.clip(level / 0.95, 0.5, 1), 0)
    h, w = cover.shape
    edge = np.minimum(
        np.minimum(np.arange(h), np.arange(h)[::-1])[:, None], np.minimum(np.arange(w), np.arange(w)[::-1])[None, :]
    )
    return _blurred(dark, 2) * np.minimum(1, edge / 10)


@dataclass
class Item:
    """Something cut out of the photo: its own pixels, how opaque they are, and its shadow."""

    box: Box  # what was cut, in the photo: the item with a margin
    pixels: np.ndarray  # uint8, the photo's own; on the rim the item's colour alone
    cover: np.ndarray  # 1 on the item, 0 beside it
    left: np.ndarray  # bool, everything that has to be filled in once the item is gone
    shadow: np.ndarray  # how much darker the item makes what is around it: 0 is not at all


@dataclass
class Edit:
    """An edit laid on the photo: at the same place, in the same light and no crisper."""

    pixels: np.ndarray  # uint8, as large as the crop it was made from
    drift: float  # how far it is from the photo where nothing should have changed


@dataclass
class Spot:
    """What one edit puts into the photo: a crop's place, its new pixels and how much of each."""

    crop: Box
    pixels: np.ndarray  # uint8, the edit
    weight: np.ndarray  # 0 where the photo stays, 1 where the edit replaces it
    gone: np.ndarray  # bool, where the items stood that this edit took away


def _covered(boxes: Sequence[Box], h: int, w: int) -> np.ndarray:
    mask = np.zeros((h, w), bool)
    for x0, y0, x1, y1 in boxes:
        mask[y0:y1, x0:x1] = True
    return mask


def fit(before: np.ndarray, after: np.ndarray, items: Sequence[Box]) -> Edit:
    """The edit `after`, laid over the crop `before` it was made from.

    Both are uint8 and equally large. `items` are the boxes of what was taken away, in the
    crop's coordinates: there the two are meant to differ, everywhere else they should not.
    """
    h, w = before.shape[:2]
    zone = _covered([place(box, w, h) for box in items], h, w)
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
    after = _no_sharper(after, before, ~zone)
    soft_after = _soft(after, 1.5)

    # The model's light is often a shade off. Seen where nothing changed, and carried on
    # smoothly into the places that did.
    gap = soft_before - soft_after
    middle = np.median(gap[~zone], axis=0) if (~zone).any() else np.zeros(3)
    still = (np.abs(gap - middle).mean(2) < CHANGED) & ~zone
    reach = max(12, min(h, w) // 6)
    weight = _sums(still.astype(np.float32), reach)[..., None]
    pull = 0.02 * (2 * reach + 1) ** 2
    light = (_sums(gap * still[..., None], reach) + middle * pull) / (weight + pull)
    drift = float(np.abs(gap - light).mean(2)[~zone].mean()) if (~zone).any() else 0.0
    return Edit(pixels=np.rint(np.clip(after + light, 0, 255)).astype(np.uint8), drift=drift)


def empty(before: np.ndarray, edit: Edit, cuts: Sequence[Item], *, crop: Box) -> Spot:
    """Only what the `cuts` covered, and the shadow they cast, is taken from the edit."""
    h, w = before.shape[:2]
    gone, around_them = np.zeros((h, w), bool), []
    for cut in cuts:
        x0, y0, x1, y1 = cut.box
        # What one sees between leaves is replaced too, or their shadows would stay there.
        by = max(2, round(0.02 * min(x1 - x0, y1 - y0)))
        whole = np.pad(cut.left, by + 1)
        whole = _filled(_thin(_thick(whole, by), by))[by + 1:-by - 1, by + 1:-by - 1]
        gone[y0:y1, x0:x1] |= whole
        around_them.append(grow(cut.box, 0.35, 20, w, h))
    # The shadow: all of the even darkening that begins at the item, wherever it falls. A
    # faint one is taken away faintly, or its place would show as a patch.
    dark = _shadow(before, edit.pixels, gone) * _covered(around_them, h, w)
    dark = dark * _connected((dark > 0.02) | gone)(gone)
    shade = _blurred(np.clip(dark / 0.05, 0, 1), 2)
    weight = np.where(gone, 1, np.maximum(shade, _blurred(_thick(gone, FADE), FADE / 2)))
    return Spot(crop=crop, pixels=edit.pixels, weight=np.where(weight < 0.01, 0, weight), gone=gone)


def paste(photo: np.ndarray, spots: Sequence[Spot]) -> np.ndarray:
    """The photo with the spots in it. Every other pixel is the photo's own."""
    result = photo.copy()
    for spot in spots:
        x0, y0, x1, y1 = spot.crop
        weight = spot.weight.copy()
        for other in spots:
            if other is not spot and touch(spot.crop, other.crop):
                # What another edit took away can still be seen in this one.
                ox, oy = other.crop[:2]
                a, b = max(x0, ox), max(y0, oy)
                c, d = min(x1, other.crop[2]), min(y1, other.crop[3])
                here = (slice(b - y0, d - y0), slice(a - x0, c - x0))
                theirs = other.gone[b - oy:d - oy, a - ox:c - ox]
                weight[here][theirs & ~spot.gone[here]] = 0
        part, share = result[y0:y1, x0:x1], weight[..., None]
        mixed = np.rint(part * (1 - share) + spot.pixels * share).astype(np.uint8)
        part[weight > 0] = mixed[weight > 0]
    return result


# -------------------------------------------------------- moving an item ----


def _colours(samples: np.ndarray, bins: int = 16) -> np.ndarray:
    """How common each colour is among the samples, blurred a little over its neighbours."""
    r, g, b = (samples.reshape(-1, 3) // (256 // bins)).astype(np.intp).T
    count = np.bincount((r * bins + g) * bins + b, minlength=bins**3).reshape(bins, bins, bins)
    share = np.pad(count.astype(np.float64), 1, mode="edge")
    for axis in range(3):
        share = (np.roll(share, 1, axis) + 2 * share + np.roll(share, -1, axis)) / 4
    share = share[1:-1, 1:-1, 1:-1]
    return share / share.sum()


def _look_up(colours: np.ndarray, picture: np.ndarray) -> np.ndarray:
    r, g, b = np.moveaxis(picture // (256 // len(colours)), -1, 0).astype(np.intp)
    return colours[r, g, b]


class _AlongEdges:
    """Smooths a map so that it changes where the picture has an edge (a guided filter)."""

    def __init__(self, picture: np.ndarray, radius: int, eps: float):
        self.guide, self.radius = picture.astype(np.float64) / 255, radius
        self.count = _sums(np.ones(picture.shape[:2]), radius)
        self.mean = self._mean(self.guide)
        spread = self._mean(self.guide[..., :, None] * self.guide[..., None, :])
        spread -= self.mean[..., :, None] * self.mean[..., None, :]
        self.inverse = np.linalg.inv(spread + eps * np.eye(3))

    def _mean(self, values: np.ndarray) -> np.ndarray:
        flat = values.reshape(*values.shape[:2], -1)
        return (_sums(flat, self.radius) / self.count[..., None]).reshape(values.shape)

    def __call__(self, values: np.ndarray) -> np.ndarray:
        middle = self._mean(values)
        along = self._mean(self.guide * values[..., None]) - self.mean * middle[..., None]
        slope = np.einsum("...ij,...j->...i", self.inverse, along)
        base = middle - (slope * self.mean).sum(2)
        return np.clip((self._mean(slope) * self.guide).sum(2) + self._mean(base), 0, 1)


def _inside(outlines: Sequence[Outline], w: int, h: int, slack: float) -> np.ndarray:
    """1 well inside an outline, -1 well outside, in between over `slack` pixels each way."""
    shape = Image.new("L", (w, h), 0)
    for outline in outlines:
        ImageDraw.Draw(shape).polygon([tuple(point) for point in outline], fill=255)
    return 2 * np.asarray(shape.filter(ImageFilter.BoxBlur(slack)), dtype=np.float32) / 255 - 1


def _pick(values: np.ndarray, at: np.ndarray) -> np.ndarray:
    """A map read at points between its pixels; `at` holds x and y in its last axis."""
    h, w = values.shape
    x, y = np.clip(at[..., 0] - 0.5, 0, w - 1.001), np.clip(at[..., 1] - 0.5, 0, h - 1.001)
    left, top = x.astype(int), y.astype(int)
    fx, fy = x - left, y - top
    upper = values[top, left] * (1 - fx) + values[top, left + 1] * fx
    lower = values[top + 1, left] * (1 - fx) + values[top + 1, left + 1] * fx
    return upper * (1 - fy) + lower * fy


def _snapped(outline: Outline, belongs: np.ndarray, edges: np.ndarray, reach: int) -> np.ndarray:
    """The outline, laid on the edge that is really there, at most `reach` pixels away.

    `belongs` is above 0 where a pixel looks like the item and below 0 where it looks like
    its surroundings. All the way round, the line may lie a little further in or out. The
    best way has the item inside, the surroundings outside and an edge of the photo under
    it, makes no jumps, and stays near what was traced (dynamic programming).
    """
    corners = np.asarray(outline, dtype=np.float64)
    ring = np.vstack([corners, corners[:1]])
    lengths = np.hypot(*np.diff(ring, axis=0).T)
    along, count = np.concatenate([[0], np.cumsum(lengths)]), max(24, round(lengths.sum()))
    at = np.linspace(0, along[-1], count, endpoint=False)
    line = np.stack([np.interp(at, along, ring[:, k]) for k in (0, 1)], 1)
    ahead = np.roll(line, -3, 0) - np.roll(line, 3, 0)
    ahead /= np.maximum(np.hypot(*ahead.T), 1e-6)[:, None]
    area = (ring[:-1, 0] * ring[1:, 1] - ring[1:, 0] * ring[:-1, 1]).sum()
    outward = np.stack([ahead[:, 1], -ahead[:, 0]], 1) * np.sign(area or 1)

    steps = np.arange(-2 * reach, 2 * reach + 1) / 2  # half pixels

    def seen(values: np.ndarray, steps: np.ndarray) -> np.ndarray:
        return _pick(values, line[:, None] + steps[None, :, None] * outward[:, None])

    inner = np.pad(seen(belongs, steps[:-1] + 0.25).cumsum(1), ((0, 0), (1, 0))) / 2
    value = 0.25 * (2 * inner - inner[:, -1:]) + 2 * seen(edges, steps) - 1.5 * (steps / reach) ** 2

    # Twice round, and the middle of it is taken: so the end meets the beginning.
    jump = 3 * np.abs(steps[:, None] - steps[None, :])
    best, came = value[0], []
    for n in range(1, 2 * count):
        ways = best[None, :] - jump
        came.append(ways.argmax(1))
        best = ways.max(1) + value[n % count]
    way = np.empty(2 * count, dtype=int)
    way[-1] = best.argmax()
    for n in range(2 * count - 1, 0, -1):
        way[n - 1] = came[n - 1][way[n]]
    half = count // 2
    offset = np.roll(steps[way][half:half + count], half)
    near = np.exp(-0.5 * (np.arange(-9, 10) / 3) ** 2)
    offset = np.convolve(np.concatenate([offset[-9:], offset, offset[:9]]), near / near.sum(), "valid")
    return line + offset[:, None] * outward


def _drawn(outlines: Sequence[np.ndarray], w: int, h: int) -> np.ndarray:
    """How much of each pixel lies inside the outlines."""
    shape = Image.new("L", (4 * w, 4 * h), 0)
    for outline in outlines:
        ImageDraw.Draw(shape).polygon([(4 * x, 4 * y) for x, y in outline], fill=255)
    return np.asarray(shape.resize((w, h), Image.BOX), dtype=np.float32) / 255


def cut_out(
    before: np.ndarray, without: np.ndarray, item: Box, *, all_items: Sequence[Box] = (),
    solid: bool = True, outlines: Sequence[Outline] = (), loose: bool = False,
) -> Item | None:
    """The item in `item`, found by comparing the photo with an edit that took it away.

    Four hints are put together: where the two pictures differ, which colours belong to
    the item and which to its surroundings, rough `outlines` if there are any (one for
    each piece, if parts of it stand apart), and the edges in the photo. `without` is a whole edit from `fit`, because how much the two
    differ where nothing was taken away tells how much is just noise. For something
    `solid`, places where it happens to look like the wall behind it still belong to it;
    through a plant or a chair one sees the wall. With `loose`, bits beside the item that
    went away with it are filled in as well, such as a twig nobody traced. None if there is
    nothing to cut.
    """
    height, width = before.shape[:2]
    off = np.abs(_soft(before, 0.8) - _soft(without, 0.8)).max(2)
    quiet = np.ones((height, width), bool)
    for box in all_items or [item]:
        x0, y0, x1, y1 = grow(box, 0.15, 16, width, height)
        quiet[y0:y1, x0:x1] = False
    noise = float(np.percentile(off[quiet], 90)) if quiet.sum() > 2000 else 8.0
    least = min(36.0, max(13.0, 1.4 * noise + 5))

    # The item with its surroundings and its shadow.
    wx0, wy0, wx1, wy1 = wide = grow(item, 0.25, 24, width, height)
    own, behind = before[wy0:wy1, wx0:wx1], without[wy0:wy1, wx0:wx1]
    full_h, full_w = own.shape[:2]
    # Large items are looked at in a smaller copy: 400 pixels show the outline well enough.
    less = max(1.0, max(full_h, full_w) / 400)
    w, h = round(full_w / less), round(full_h / less)

    def small(picture: np.ndarray) -> np.ndarray:
        return np.asarray(Image.fromarray(picture).resize((w, h), Image.BOX if less > 1 else Image.NEAREST))

    photo, wall, differs = small(own), small(behind), small(off[wy0:wy1, wx0:wx1])

    def there(box: Box) -> tuple[slice, slice]:
        x0, y0, x1, y1 = (round(v / less) for v in moved(box, wide))
        return slice(y0, max(y0 + 1, y1)), slice(x0, max(x0 + 1, x1))

    tight, near = np.zeros((h, w), bool), np.zeros((h, w), bool)
    tight[there(item)] = True
    near[there(grow(item, 0.05, 5, width, height))] = True
    for box in all_items:
        if box != item and touch(box, wide):
            near[there(box)] &= tight[there(box)]

    hints, typical = 1.6 * np.clip(differs / least - 1, -1, 1.5), tight
    certain = np.zeros((h, w), bool)
    if outlines:
        pieces = [[((x - wx0) / less, (y - wy0) / less) for x, y in outline] for outline in outlines]
        slack = 2 + 0.025 * float(min(tight.any(0).sum(), tight.any(1).sum()))
        inside, far = _inside(pieces, w, h, slack), _inside(pieces, w, h, 4 * slack)
        # Just outside, only what clearly went away with it, and further out nothing.
        hints = hints + np.where(inside > 0, 0.8 * inside, 1.8 * inside + 3 * np.minimum(far, 0))
        typical = inside > 0
        if solid:  # inside, it is the item whatever it looks like
            certain = _thin(_inside(pieces, w, h, 0) > 0, max(1, round(0.4 * slack)))
    sure = (differs > 1.5 * least) & typical
    mask = _thin(sure, 2) if _thin(sure, 2).sum() > 50 else sure
    if mask.sum() < 0.05 * tight.sum():
        return None
    around_it = _look_up(_colours(np.concatenate([photo[~near], wall[near]])), photo)
    smooth = _AlongEdges(photo, max(3, min(h, w) // 40), 2e-4)

    def bits() -> np.ndarray:
        """What was traced, and with `loose` what went away beside it, in full size."""
        found = np.zeros((h, w), bool)
        if outlines:
            found = _inside(pieces, w, h, 0) > 0
        if loose:
            colour = _look_up(_colours(photo[sure]), photo) > around_it
            found |= _thick((differs > 1.5 * least) & (colour | near), 1)
        picture = Image.fromarray((found * 255).astype(np.uint8))
        return np.asarray(picture.resize((full_w, full_h), Image.NEAREST)) > 0

    if solid and outlines:
        its_own = _look_up(_colours(photo[typical & (differs > least)]), photo)
        colour = np.clip(np.log((its_own + 2e-5) / (around_it + 2e-5)) / 3, -1, 1)
        belongs = np.clip(0.8 * np.clip(differs / least - 1, -1, 1.5) + 0.8 * colour, -1.5, 1.5)
        soft = _soft(photo, 0.7)
        edges = np.hypot(np.gradient(soft, axis=0), np.gradient(soft, axis=1)).max(2)
        band = _thick(inside > 0, 4) & ~_thin(inside > 0, 4)
        edges = np.clip(edges / max(6.0, float(np.percentile(edges[band], 90))), 0, 1)
        lines = [_snapped(piece, belongs, edges, max(3, round(0.6 * slack))) for piece in pieces]
        cover = _drawn([line * less for line in lines], full_w, full_h)
        cover = _share_by_colour(own, behind, cover, max(2, round(1.5 * less)))
        # Hair-thin bits beside something solid are remains of what stood next to it.
        body = _thick(_thin(cover > 0.3, 1), 1)
        return _as_item(wide, own, behind, np.where(_thick(body, 1), cover, 0), bits())
    for _ in range(2):  # the second time with the colours of what was found the first time
        its_own = _look_up(_colours(photo[mask & typical]), photo)
        colour = np.clip(np.log((its_own + 2e-5) / (around_it + 2e-5)) / 3, -1, 1)
        score = 2.2 * np.where(near, hints + 1.5 * colour, -3)
        likely = 1 / (1 + np.exp(-score))
        for _ in range(5):
            likely = 1 / (1 + np.exp(-(score + 8 * (smooth(likely) - 0.5))))
        mask = ((likely > 0.5) | certain) & near
        parts = _parts(mask)
        if not parts or parts[0].sum() < 0.1 * tight.sum():
            return None
        mask = np.logical_or.reduce([part for part in parts if part.sum() >= 0.05 * parts[0].sum()])
        filled = _filled(mask)
        if solid:
            mask = filled
        else:
            for hole in _parts(filled & ~mask):
                if hole.sum() < 0.004 * mask.sum():
                    mask = mask | hole

    # Back in full size, the rim follows the photo's own edges.
    picture = Image.fromarray((mask * 255).astype(np.uint8)).resize((full_w, full_h), Image.BILINEAR)
    whole = np.asarray(picture) > 127
    rim = max(2, round(1.5 * less))
    cover = _AlongEdges(own, max(2, rim), 1e-4)(whole.astype(np.float64))
    cover = np.where(_thin(whole, rim + 1), 1, np.where(_thick(whole, rim + 1), cover, 0))
    return _as_item(wide, own, behind, _share_by_colour(own, behind, cover, rim), bits())


def _as_item(
    box: Box, own: np.ndarray, behind: np.ndarray, cover: np.ndarray, bits: np.ndarray
) -> Item:
    return Item(
        box=box, pixels=_its_colour(own, behind, cover), cover=cover, left=(cover > 0.05) | bits,
        shadow=_shadow(own, behind, cover),
    )


def _share_by_colour(own: np.ndarray, behind: np.ndarray, cover: np.ndarray, rim: int) -> np.ndarray:
    """How much of each pixel on the rim is item: where its colour lies between the two.

    The colour of the item comes from just inside its edge, that of the wall from the edit.
    Where the two look alike, or a pixel is no mix of them, `cover` stays as it is.
    """
    whole = cover > 0.5
    # A camera spreads an edge over a few pixels, so what lies right behind it is still mixed.
    inner = _thin(whole, rim + 1)
    deep = inner.astype(np.float32)
    near = _blur(deep, 1.5 * rim)
    its_own = np.stack([_blur(own[..., k] * deep, 1.5 * rim) for k in range(3)], -1)
    step = its_own / np.maximum(near, 1e-6)[..., None] - behind
    size = (step**2).sum(-1)
    share = np.clip(((own - behind.astype(np.float32)) * step).sum(-1) / np.maximum(size, 1), 0, 1)
    off = np.sqrt(((own - behind - share[..., None] * step) ** 2).sum(-1))
    far = np.sqrt(size)
    sure = np.clip((far - 30) / 50, 0, 1) * np.clip(2 - off / (8 + 0.12 * far), 0, 1) * (near > 0.02)
    band = _thick(whole, rim) & ~inner
    cover = np.where(band, cover * (1 - sure) + share * sure, cover)
    # Specks that hang on nothing are remains of the surroundings.
    return np.where(_connected(cover > 0.1)(whole & ~band), cover, 0).astype(np.float32)


def _its_colour(own: np.ndarray, behind: np.ndarray, cover: np.ndarray) -> np.ndarray:
    """The photo's pixels, but on the rim, where they are part item and part wall, the item's.

    The wall is taken out, and what is left is steadied with the fuller pixels next to it.
    Otherwise a thin line in the colour of the old wall would go along with the item.
    """
    share = cover[..., None].astype(np.float32)
    left = np.clip((own - (1 - share) * behind) / np.maximum(share, 0.25), 0, 255)
    weight = share**4 + 1e-6
    total, weights = left * weight, weight
    for radius in (1.2, 1.2, 1.2):
        total = np.stack([_blur(total[..., k], radius) for k in range(3)], -1)
        weights = _blur(weights[..., 0], radius)[..., None]
    beside = total / np.maximum(weights, 1e-9)
    rim = np.clip((1 - share) / 0.35, 0, 1)
    return np.rint(np.clip(own * (1 - rim) + beside * rim, 0, 255)).astype(np.uint8)


def lay(canvas: np.ndarray, item: Item, now: Box, new: Box) -> None:
    """Put the item down so that what filled `now` fills `new`; both in the photo.

    Its pixels are copied as they are. Only if the new box is larger or smaller, because
    the item comes nearer or goes further away, are they scaled. The shadow goes along right
    beside the item. Further away the light falls differently there.
    """
    height, width = canvas.shape[:2]
    scale = (((new[2] - new[0]) * (new[3] - new[1])) / ((now[2] - now[0]) * (now[3] - now[1]))) ** 0.5
    scale = 1.0 if 0.97 < scale < 1.03 else min(1.6, max(0.6, scale))
    x0, y0, x1, y1 = item.box
    # The item stands on the middle of its lower edge.
    foot_now = ((now[0] + now[2]) / 2, now[3])
    foot_new = ((new[0] + new[2]) / 2, new[3])
    left = round(foot_new[0] + (x0 - foot_now[0]) * scale)
    top = round(foot_new[1] + (y0 - foot_now[1]) * scale)
    size = (round((x1 - x0) * scale), round((y1 - y0) * scale))

    def fit(values: np.ndarray) -> np.ndarray:
        if scale == 1.0:
            return values.astype(np.float32)
        if values.ndim == 3:
            return np.asarray(Image.fromarray(values).resize(size, Image.LANCZOS), dtype=np.float32)
        return np.asarray(Image.fromarray(values.astype(np.float32)).resize(size, Image.BILINEAR))

    beside = _blurred(item.cover > 0.5, max(4, 0.07 * min(item.cover.shape)))
    shade = 1 - item.shadow * np.clip(3 * beside - 0.15, 0, 1)
    own, cover, shade = (fit(v) for v in (item.pixels, item.cover, shade))
    # What runs out of the photo is cut off.
    a, b = max(0, -left), max(0, -top)
    c, d = min(size[0], width - left), min(size[1], height - top)
    if a >= c or b >= d:
        return
    own, cover, shade = (v[b:d, a:c] for v in (own, cover, shade))
    there = canvas[top + b:top + d, left + a:left + c]
    share = cover[..., None]
    laid = share * own + (1 - share) * there * shade[..., None]
    touched = (cover > 0) | (shade < 0.995)
    there[touched] = np.clip(np.rint(laid), 0, 255).astype(np.uint8)[touched]


# ------------------------------------------------------------------- file ----


def lossless(picture: np.ndarray) -> bytes:
    """The picture as a WebP file that gives back every pixel as it is, 1 to 1.7 MB.

    A JPEG is a quarter of that, but redraws the untouched pixels a little: on two of nine
    photos, 3 to 6% of them were off by more than 2 of 255 without any change at all.
    """
    buffer = io.BytesIO()
    Image.fromarray(picture).save(buffer, "WEBP", lossless=True, quality=30, method=2)
    return buffer.getvalue()
