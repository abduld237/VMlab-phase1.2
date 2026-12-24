"""Try and test the after-image that only moves what is really there.

    python scripts/test_pictures.py check --model openai:gpt-6.2-sol   step 0: the check itself
    python scripts/test_pictures.py plan 7 8 16 --run try2             one plan per photo, kept
    python scripts/test_pictures.py closer 7 8 16 --run try2           the closer look alone, kept too
    python scripts/test_pictures.py draw 7 8 16 --run try2             the picture from that plan
    python scripts/test_pictures.py sheet 7 8 16 --run try2            every place enlarged
    python scripts/test_pictures.py mark 9 --run marks                 the marked photo

The rules, the photos and the marks are in docs/after-image-protocol.md. Everything
paid is kept under data/multimodal/runs/pictures/, and a step that is done is not paid
for again.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import io
import json
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "api"))
sys.path.insert(0, str(ROOT / "scripts"))

from spend import LIMIT_USD, MeteredClient, SpendingLimitReached, spent  # noqa: E402

from vmlab.config import get_settings  # noqa: E402
from vmlab.graph import marks, rearrange, spots  # noqa: E402
from vmlab.models.openrouter import Completion  # noqa: E402

RUNS = ROOT / "data" / "multimodal" / "runs"
OUT = RUNS / "pictures"
OLD = ROOT / "data" / "benchmark-runs" / "compare-2026-12-16" / "openai"

REVIEWS = {
    **{n: RUNS / "round2" / f"{n}__multimodal.json" for n in ("7", "8", "16", "2", "Ar_24")},
    **{n: RUNS / "better" / "reviews" / f"{n}__improved.json" for n in ("Ar23", "17")},
    **{n: RUNS / "final" / f"{n}__multimodal.json" for n in ("10", "3")},
    **{n: RUNS / "better" / "reviews" / f"{n}__improved.json" for n in ("1", "4", "6", "9", "12", "14", "18", "Ar22")},
}


# What a call costs at most, by its step. An edit costs more the larger it is.
MOST = {"pictureplan": 0.03, "picturemeasure": 0.014, "picturecheck": 0.0135, "marks": 0.025}
MOST_PER_EDIT = 0.034  # up to 700,000 pixels


class Remembering(MeteredClient):
    """The same question is never paid for twice: every answer is kept, with what was asked.

    So after a change to the pixel work only the check has to be asked again. And no call
    starts that could go over the limit together with those that are still under way.
    """

    under_way = 0.0  # of all clients together

    @contextmanager
    def _paid_for(self, most: float) -> Iterator[None]:
        if spent() + Remembering.under_way + most > LIMIT_USD:
            raise SpendingLimitReached(f"${LIMIT_USD - spent():.3f} left, this could cost ${most:.3f}")
        Remembering.under_way += most
        try:
            yield
        finally:
            Remembering.under_way -= most

    def _kept(self, asked: dict) -> Path:
        written = json.dumps(asked, sort_keys=True, default=lambda data: hashlib.sha256(data).hexdigest())
        return OUT / "asked" / hashlib.sha256(written.encode()).hexdigest()[:24]

    async def complete(self, **kwargs):
        kept = self._kept(kwargs).with_suffix(".json")
        if kept.exists():
            return Completion(**json.loads(kept.read_text()), cost_usd=0.0)
        with self._paid_for(MOST.get(kwargs.get("schema_name", ""), 0.06)):
            answer = await super().complete(**kwargs)
        kept.parent.mkdir(parents=True, exist_ok=True)
        kept.write_text(json.dumps({"text": answer.text, "model": answer.model}))
        return answer

    async def generate_image(self, **kwargs):
        kept = self._kept(kwargs).with_suffix(".png")
        if kept.exists():
            return kept.read_bytes(), "image/png", Completion(text="", model=kwargs["model"], cost_usd=0.0)
        wide, high = (int(edge) for edge in kwargs["size"].split("x"))
        with self._paid_for(MOST_PER_EDIT * max(1.0, wide * high / 700_000)):
            data, mime, answer = await super().generate_image(**kwargs)
        kept.parent.mkdir(parents=True, exist_ok=True)
        kept.write_bytes(data)
        return data, mime, answer


def pixels(source: Path | bytes) -> np.ndarray:
    data = source if isinstance(source, bytes) else source.read_bytes()
    return np.asarray(Image.open(io.BytesIO(data)).convert("RGB"))


# ------------------------------------------------- step 0: the check itself ----

# id, right answer, before, after, place in percent (None: where the two differ most), order
PAIRS = [
    ("slid-8", True, "slide", "8", (57, 46, 80, 62), "Slide the terracotta pot with the leafy plant to the "
     "right on its shelf, so that there is space on its left."),
    ("F03", True, "3", "F03", None, "Lay the wooden dining chair closest to the camera on its side in front "
     "of the table."),
    ("P2", True, "7", "P2", None, "Take away the two stacks of wide pale blue bowls, so that a gap with the "
     "dark back wall is left in the middle of the shelf."),
    ("F06", True, "13", "F06", None, "Take the white flowers with their stems and bulbs out of the low wooden "
     "crate at the front."),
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
# A real move made from the photo's own pixels, so "same item" is certain. In percent: the
# strip with the item (left, top, right, bottom) and where the free wall beside it ends.
SLIDES = {"8": (60.0, 48.8, 69.6, 59.4, 74.6)}


def slid(photo: str) -> tuple[np.ndarray, np.ndarray]:
    before = pixels(OLD / f"{photo}_photo.jpg")
    h, w = before.shape[:2]
    x0, y0, x1, y1, end = (
        round(v * edge / 100) for v, edge in zip(SLIDES[photo], (w, h, w, h, w), strict=True)
    )
    after = before.astype(np.float32)

    def lay(strip: np.ndarray, at: int, fade: int = 14) -> None:
        """Put a strip down; its left, right and upper edge fade into what lies there."""
        far = np.minimum(np.arange(strip.shape[1]), np.arange(strip.shape[1])[::-1])
        weight = np.minimum(1, (far + 1) / fade)[None, :] * np.minimum(1, (np.arange(y1 - y0) + 1) / fade)[:, None]
        weight = weight[..., None]
        there = after[y0:y1, at:at + strip.shape[1]]
        # The wall is not equally bright everywhere: the strip takes over the light around it.
        edge = [slice(0, 4), slice(-4, None)]
        light = np.mean([np.median(there[:, e] - strip[:, e], axis=(0, 1)) for e in edge], axis=0)
        strip = np.clip(strip + np.clip(light, -25, 25), 0, 255)
        after[y0:y1, at:at + strip.shape[1]] = there * (1 - weight) + strip * weight

    free = before[y0:y1, x1:end].astype(np.float32)
    lay(np.concatenate([free, free[:, ::-1]], axis=1)[:, :x1 - x0 + 12], x0 - 4)
    lay(before[y0:y1, x0:x1].astype(np.float32), end - (x1 - x0))
    return before, np.rint(after).astype(np.uint8)


def _where_it_differs(before: np.ndarray, after: np.ndarray, tile: int = 8) -> spots.Box:
    h, w = before.shape[:2]
    off = np.abs(spots._soft(before, 2) - spots._soft(after, 2)).mean(2)
    rows, cols = h // tile, w // tile
    means = off[:rows * tile, :cols * tile].reshape(rows, tile, cols, tile).mean((1, 3))
    ys, xs = np.where(spots._parts(means > 25)[0])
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
            seen, _, cost = await rearrange.compare(client, before=a, after=b, orders=[order])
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


# ------------------------------------------------------------ plan and draw ----


def review_of(photo: str) -> tuple[dict, bytes]:
    path = REVIEWS[photo]
    return json.loads(path.read_text()), (path.parent / f"{photo}.jpg").read_bytes()


def points(photo: str) -> list[rearrange.Point]:
    review, _ = review_of(photo)
    findings = [{**item, "perspective": side} for side, items in review["findings"].items() for item in items]
    return rearrange.points_of(findings, review["actions"])


async def plan(photos: list[str], run: str) -> None:
    from test_multimodal_rag import knowledge

    async def one(client, photo: str) -> None:
        folder = OUT / run / photo
        if (folder / "plan.json").exists():
            return
        folder.mkdir(parents=True, exist_ok=True)
        review, source = review_of(photo)
        ids = list(dict.fromkeys(i for used in review["knowledge_ids"].values() for i in used))
        standards = rearrange.standards_of(await knowledge(False).fetch(ids, None))
        answers = []
        complete = client.complete

        async def kept(**kwargs):
            answers.append(await complete(**kwargs))
            return answers[-1]

        client.complete = kept
        begun = time.monotonic()
        _, _, cost = await rearrange.plan_moves(
            client, photo=pixels(source), points=points(photo), standards=standards
        )
        (folder / "plan.json").write_text(json.dumps({
            "answer": answers[0].as_json(), "seconds": round(time.monotonic() - begun, 1),
            "cost_usd": cost, "standards": sorted(standards),
        }, indent=1))

    async def alone(photo: str) -> None:
        async with Remembering("pictures: plan") as client:
            await one(client, photo)

    await asyncio.gather(*(alone(photo) for photo in photos))
    for photo in photos:
        show_plan(photo, run)


def planned(photo: str, run: str):
    kept = json.loads((OUT / run / photo / "plan.json").read_text())
    _, source = review_of(photo)
    height, width = pixels(source).shape[:2]
    seen = Image.new("RGB", (width, height))
    seen.thumbnail((rearrange.INVENTORY_MAX_PX, rearrange.INVENTORY_MAX_PX))
    newer = {"not_with": [], "as_advised": True, "gain": ""}  # what the first plans did not have yet
    answer = {"points": [newer | point for point in kept["answer"]["points"]]}
    for point in answer["points"]:
        if point["why_not"] == "conflict":  # a reason of the first plans, since then the code's own
            point["why_not"] = "unclear"
    places, left_out = rearrange.read_plan(
        rearrange.PicturePlan.model_validate(answer), points(photo), scale=width / seen.width,
        width=width, height=height, limit=get_settings().rearrange_max_changes,
    )
    return places, left_out, kept


def show_plan(photo: str, run: str) -> None:
    """Red: where something stands now. Green: where it goes."""
    places, left_out, kept = planned(photo, run)
    instead_of = {move.number: place[0].number for place in places for move in place[1:]}
    moves = [move for place in places for move in place]
    _, source = review_of(photo)
    base = pixels(source)
    picture = Image.fromarray(base)
    pen = ImageDraw.Draw(picture)
    print(f"--- {photo}: {len(places)} places, {len(left_out)} not; {kept['seconds']}s ${kept['cost_usd']:.4f}")
    for move in moves:
        for thing in move.things:
            pen.rectangle(thing.now, outline=(230, 20, 20), width=3)
            if thing.new:
                pen.rectangle(thing.new, outline=(0, 200, 60), width=3)
            pen.text((thing.now[0] + 6, thing.now[1] + 4), str(move.number), fill=(255, 255, 0), font_size=34)
        spare = f" (only if {instead_of[move.number]} is impossible)" if move.number in instead_of else ""
        print(f"  {move.number} {'move' if move.things[0].new else 'take away'}{spare}: {move.order}\n"
              f"      behind: {move.behind}\n      caption: {move.caption}\n"
              f"      gain: {move.gain}{'' if move.as_advised else '   (ANOTHER WAY than the advice)'}")
        for thing in move.things:
            print(f"      - {thing.what} {thing.now} -> {thing.new}")
    for move, reason in left_out:
        print(f"  {move.number} not shown ({reason}): {move.caption or move.point.advice}")
    picture.save(OUT / run / photo / "plan.jpg", quality=85)


def _keep(folder: Path, record: rearrange.Try, photo: np.ndarray) -> dict:
    name = f"{record.number}_{record.attempt}"
    x0, y0, x1, y1 = record.view
    pictures = {"before": photo[y0:y1, x0:x1], "edit": record.edit, "emptied": record.emptied, "after": record.after}
    for kind, part in pictures.items():
        if part is not None:
            Image.fromarray(part).save(folder / f"{name}_{kind}.png")
    kept = {k: v for k, v in vars(record).items() if k not in ("edit", "emptied", "after", "things")}
    return {**kept, "things": [vars(thing) for thing in record.things]}


async def closer(photos: list[str], run: str) -> None:
    """The closer look at the first step of every place. `draw` then does not pay for it again."""
    async def one(photo: str, move: rearrange.Move) -> str:
        async with Remembering(f"pictures: closer {run}") as client:
            exact, reason, cost = await rearrange.measure(
                client, photo=pixels(review_of(photo)[1]), move=move
            )
        went = " ".join(f"{thing.now} -> {thing.new or 'gone'}" for thing in exact.things)
        return f"{photo} {move.number}: {reason or 'fits'}  {went}  ${cost:.4f}  {move.order}"

    for line in await asyncio.gather(*(
        one(photo, place[0]) for photo in photos for place in planned(photo, run)[0]
    )):
        print(line)


async def draw(photos: list[str], run: str, name: str) -> None:
    async def one(photo: str) -> None:
        folder = OUT / run / photo / name
        if (folder / "result.json").exists():
            return
        folder.mkdir(parents=True, exist_ok=True)
        review, source = review_of(photo)
        base = pixels(source)
        places, left_out, kept_plan = planned(photo, run)
        tries: list[dict] = []
        answers: list[dict] = []
        begun = time.monotonic()
        findings = [{**i, "perspective": s} for s, items in review["findings"].items() for i in items]
        async with Remembering(f"pictures: draw {run}") as client:
            complete = client.complete

            async def kept(**kwargs):
                asked = time.monotonic()
                answer = await complete(**kwargs)
                answers.append({
                    "step": kwargs["schema_name"], "seconds": round(time.monotonic() - asked, 1),
                    "cost_usd": answer.cost_usd, "asked": kwargs["messages"][0]["content"][0]["text"],
                    "answer": answer.as_json(),
                })
                return answer

            client.complete = kept
            edited = await rearrange.rearrange_display(
                client, photo=source, findings=findings, actions=review["actions"],
                planned=(places, left_out, kept_plan["seconds"]), on_try=lambda t: tries.append(_keep(folder, t, base)),
            )
        if edited.data:
            (folder / "after.webp").write_bytes(edited.data)
        (folder / "result.json").write_text(json.dumps({
            "seconds": round(time.monotonic() - begun, 1), "cost_usd": round(edited.cost_usd, 4), "tries": tries,
            "changes": edited.changes, "answers": answers, "settings": {
                k: v for k, v in get_settings().model_dump().items()
                if k.startswith("rearrange_") or k in ("image_edit_model", "reasoning_model")
            },
        }, indent=1))

    await asyncio.gather(*(one(photo) for photo in photos))
    for photo in photos:
        result = json.loads((OUT / run / photo / name / "result.json").read_text())
        points = result["changes"]["points"]
        print(f"--- {photo} {name}: {result['seconds']}s ${result['cost_usd']:.4f}, "
              f"{sum(point['drawn'] for point in points)} shown")
        for t in result["tries"]:
            print(f"  {t['number']} try {t['attempt']}{' (only moved again)' if t['moved_again'] else ''} "
                  f"{'FINE' if t['fine'] else 'refused ' + (t['verdict'].get('fault') or '')} drift {t['drift']:.1f} "
                  f"draw {t['draw_seconds']:.0f}s check {t['check_seconds']:.0f}s ${t['cost_usd']:.4f} {t['problem']}")
        for point in points:
            if not point["drawn"]:
                print(f"  {point['n']} not shown ({point['reason']}): {point['caption']}")


def sheet(photos: list[str], run: str, name: str) -> None:
    """Every place enlarged: the photo, the emptied place, and the item at its new place."""
    for photo in photos:
        folder = OUT / run / photo / name
        result = json.loads((folder / "result.json").read_text())
        rows = []
        for t in result["tries"]:
            stem = f"{t['number']}_{t['attempt']}"
            row = Image.new("RGB", (3 * 610, 640), "white")
            for n, kind in enumerate(("before", "emptied", "after")):
                part = folder / f"{stem}_{kind}.png"
                if kind == "emptied" and not part.exists():
                    part = folder / f"{stem}_edit.png"
                if part.exists():
                    picture = Image.open(part)
                    scale = min(600 / picture.width, 600 / picture.height)
                    size = (round(picture.width * scale), round(picture.height * scale))
                    row.paste(picture.resize(size, Image.LANCZOS), (n * 610, 36))
            said = f"{photo}: {stem} {'FINE' if t['fine'] else 'REFUSED'}  {t['problem']}"
            ImageDraw.Draw(row).text((4, 4), said[:190], fill=(0, 0, 0), font_size=18)
            rows.append(row)
        if rows:
            page = Image.new("RGB", (rows[0].width, sum(r.height for r in rows)), "white")
            for n, row in enumerate(rows):
                page.paste(row, (0, n * 640))
            page.save(folder / "sheet.png")
            print(folder / "sheet.png")


# -------------------------------------------------------- the marked photo ----


async def mark(photos: list[str], run: str) -> None:
    async def one(photo: str) -> None:
        folder = OUT / run / photo
        if (folder / "marks.json").exists():
            return
        folder.mkdir(parents=True, exist_ok=True)
        review, source = review_of(photo)
        findings = [{**i, "perspective": s} for s, items in review["findings"].items() for i in items]
        begun = time.monotonic()
        async with Remembering(f"pictures: marks {run}") as client:
            marked = await marks.mark_display(
                client, photo=source, findings=findings, actions=review["actions"]
            )
        (folder / "marks.json").write_text(json.dumps({
            "seconds": round(time.monotonic() - begun, 1), "cost_usd": round(marked.cost_usd, 4),
            "changes": marked.changes,
        }, indent=1))

    await asyncio.gather(*(one(photo) for photo in photos))
    for photo in photos:
        kept = json.loads((OUT / run / photo / "marks.json").read_text())
        print(f"--- {photo}: {kept['seconds']}s ${kept['cost_usd']:.4f}")
        for point in kept["changes"]["points"]:
            how = " ".join("slides" if m["shape"] else "arrow" if m["to"] else "frame" for m in point["marks"])
            print(f"  {point['n']} {point['kind']:9} {how or 'NO PLACE':14} {point['caption']}")


# --------------------------------------------------------------------- main ----


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("step", choices=["check", "plan", "closer", "draw", "sheet", "mark"])
    parser.add_argument("photos", nargs="*")
    parser.add_argument("--model", default="openai:gpt-6.2-sol")
    parser.add_argument("--run", default="try2")
    parser.add_argument("--name", default="places")
    parser.add_argument("--set", action="append", default=[], help="a setting, as name=value")
    options = parser.parse_args()
    for pair_ in options.set:
        key, value = pair_.split("=", 1)
        kind = type(getattr(get_settings(), key))
        setattr(get_settings(), key, value == "True" if kind is bool else kind(value))
    if options.step == "check":
        asyncio.run(check(options.model, options.photos))
    elif options.step == "plan":
        asyncio.run(plan(options.photos, options.run))
    elif options.step == "mark":
        asyncio.run(mark(options.photos, options.run))
    elif options.step == "closer":
        asyncio.run(closer(options.photos, options.run))
    elif options.step == "draw":
        asyncio.run(draw(options.photos, options.run, options.name))
    else:
        sheet(options.photos, options.run, options.name)


if __name__ == "__main__":
    main()
