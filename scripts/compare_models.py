#!/usr/bin/env python3
"""Run benchmark photos through the full review on one model configuration.

The model set is whatever the environment says (real environment variables
beat .env), so a side-by-side comparison is two runs with different settings:

    # the Gemini set, via OpenRouter
    VISION_MODEL=google/gemini-2.5-flash-lite REASONING_MODEL=google/gemini-3.8-flash \\
    SENTIMENT_MODEL=google/gemini-2.5-flash-lite IMAGE_EDIT_MODEL=google/gemini-nano-banana-2.1 \\
      .venv/bin/python scripts/compare_models.py --label gemini 2.png 8.png
    # the OpenAI set, as configured in .env
    .venv/bin/python scripts/compare_models.py --label openai 2.png 8.png

Each photo gets what a user would see: the three specialist reviews and the
ranked actions, the AI-edited after-image, and the traffic-light inventory with
an overlay drawn on the unchanged photo. Everything lands in
data/benchmark-runs/<out>/<label>/ for scripts or a report to read.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "apps" / "api"))

from PIL import Image, ImageDraw, ImageFont  # noqa: E402

from vmlab.api.routes.analyses import PerQueryRetriever, _vm_fixes  # noqa: E402
from vmlab.config import get_settings  # noqa: E402
from vmlab.graph.nodes import inventory, visualise  # noqa: E402
from vmlab.graph.nodes.validate import validate_and_normalise  # noqa: E402
from vmlab.graph.pipeline import run_analysis  # noqa: E402
from vmlab.models.openrouter import OpenRouterClient  # noqa: E402
from vmlab.tenancy.session import close_pool, open_pool  # noqa: E402

BENCHMARK_DIR = REPO_ROOT / "data" / "benchmark"
COLOURS = {"green": (22, 163, 74), "amber": (245, 158, 11), "red": (220, 38, 38)}


def draw_overlay(photo: bytes, objects: list[dict], out: Path) -> None:
    """Numbered coloured frames on the unchanged photo, as in the app."""
    import io

    image = Image.open(io.BytesIO(photo)).convert("RGB")
    draw = ImageDraw.Draw(image)
    width, height = image.size
    try:
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", max(12, width // 70))
    except OSError:
        font = ImageFont.load_default()
    line = max(2, width // 400)
    for obj in objects:
        y0, x0, y1, x1 = obj["box_2d"]
        colour = COLOURS.get(obj["status"], (120, 120, 120))
        box = (x0 * width / 1000, y0 * height / 1000, x1 * width / 1000, y1 * height / 1000)
        draw.rectangle(box, outline=colour, width=line)
        label = str(obj["id"])
        tag = draw.textbbox((box[0], box[1]), label, font=font)
        draw.rectangle(tag, fill=colour)
        draw.text((box[0], box[1]), label, fill="white", font=font)
    image.save(out, quality=90)


async def run_one(
    name: str, client: OpenRouterClient, out_dir: Path, *, rag: bool = True, with_inventory: bool = True
) -> dict:
    settings = get_settings()
    stem = Path(name).stem
    image = validate_and_normalise(
        (BENCHMARK_DIR / name).read_bytes(),
        long_edge=settings.image_long_edge_px,
        max_bytes=settings.max_upload_bytes,
    )
    record: dict = {"image": name}
    started = time.monotonic()
    try:
        result, telemetry = await run_analysis(
            client=client,
            # retriever=None is the pipeline's own "no knowledge base" path: the
            # specialists see no excerpts and any rule ids they cite are dropped.
            retriever=PerQueryRetriever(tenant_id=None) if rag else None,
            image_bytes=image.data,
            mime_type=image.mime_type,
            quality_flags=image.quality_flags,
        )
    except Exception as exc:  # noqa: BLE001 - a failed review is a result
        record.update(ok=False, error=f"{type(exc).__name__}: {exc}"[:400],
                      wall_s=round(time.monotonic() - started, 1))
        return record

    review_s = round(telemetry["stage_timings_ms"].get("total", 0) / 1000, 1)
    record.update(
        ok=True,
        review_s=review_s,
        review_cost_usd=telemetry.get("cost_usd", 0.0),
        model_versions=telemetry.get("model_versions", {}),
        errors=telemetry.get("errors", []),
        summary=result.synthesis.overall_summary,
        uncertainty=result.synthesis.uncertainty_note,
        actions=[a.model_dump(mode="json") for a in result.synthesis.actions],
        findings={f.perspective.value: [i.model_dump(mode="json") for i in f.items] for f in result.findings},
        citations=sum(len(i.supporting_rule_ids) for f in result.findings for i in f.items),
    )

    actions = [a.action for a in result.synthesis.actions]

    async def make_image():
        t = time.monotonic()
        try:
            edited = await asyncio.wait_for(
                visualise.edit_display(
                    client, photo=image.data, mime_type=image.mime_type,
                    actions=actions, vm_fixes=_vm_fixes(result),
                ),
                timeout=settings.image_timeout_seconds + 60,
            )
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:300]}
        path = out_dir / f"{stem}_after.jpg"
        path.write_bytes(edited.data)
        return {"ok": True, "s": round(time.monotonic() - t, 1), "cost_usd": edited.cost_usd, "path": path.name}

    async def make_inventory():
        t = time.monotonic()
        try:
            built = await asyncio.wait_for(
                inventory.build_inventory(client, photo=image.data),
                timeout=settings.inventory_timeout_seconds,
            )
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:300]}
        overlay = out_dir / f"{stem}_traffic.jpg"
        draw_overlay(image.data, built.objects, overlay)
        (out_dir / f"{stem}_inventory.json").write_text(json.dumps(built.as_json(), indent=1))
        return {"ok": True, "s": round(time.monotonic() - t, 1), "cost_usd": built.cost_usd,
                "summary": built.summary, "path": overlay.name}

    if with_inventory:
        record["image_edit"], record["inventory"] = await asyncio.gather(make_image(), make_inventory())
    else:
        record["image_edit"] = await make_image()
    (out_dir / f"{stem}_photo.jpg").write_bytes(image.data)
    return record


async def redo_inventories(out_dir: Path, photos: list[str]) -> None:
    """Rebuild the inventory from each saved photo, keeping the rest of the run."""
    settings = get_settings()
    data = json.loads((out_dir / "runs.json").read_text())
    data["config"]["inventory_model"] = settings.inventory_model or settings.reasoning_model
    async with OpenRouterClient() as client:
        for run in data["runs"]:
            if run["image"] not in photos or not run.get("ok"):
                continue
            stem = Path(run["image"]).stem
            photo = (out_dir / f"{stem}_photo.jpg").read_bytes()
            started = time.monotonic()
            try:
                built = await inventory.build_inventory(client, photo=photo)
            except Exception as exc:  # noqa: BLE001
                run["inventory"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:300]}
                print(f"  {run['image']}: inventory FAILED {exc}")
                continue
            draw_overlay(photo, built.objects, out_dir / f"{stem}_traffic.jpg")
            (out_dir / f"{stem}_inventory.json").write_text(json.dumps(built.as_json(), indent=1))
            run["inventory"] = {"ok": True, "s": round(time.monotonic() - started, 1),
                                "cost_usd": built.cost_usd, "summary": built.summary,
                                "path": f"{stem}_traffic.jpg"}
            print(f"  {run['image']}: inventory {built.summary['total']} objects")
    (out_dir / "runs.json").write_text(json.dumps(data, indent=1))


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("photos", nargs="+")
    parser.add_argument("--label", required=True)
    parser.add_argument("--out", default="compare")
    parser.add_argument(
        "--inventory-only", action="store_true",
        help="redo just the traffic-light inventory for photos already in runs.json",
    )
    parser.add_argument(
        "--no-rag", action="store_true",
        help="run the specialists without the knowledge base, to measure what retrieval adds",
    )
    parser.add_argument(
        "--skip-inventory", action="store_true",
        help="leave out the traffic-light step (it does not use the knowledge base)",
    )
    args = parser.parse_args()

    settings = get_settings()
    out_dir = REPO_ROOT / "data" / "benchmark-runs" / args.out / args.label
    out_dir.mkdir(parents=True, exist_ok=True)
    config = {
        "vision_model": settings.vision_model,
        "reasoning_model": settings.reasoning_model,
        "sentiment_model": settings.sentiment_model,
        "image_edit_model": settings.image_edit_model,
        "inventory_model": settings.inventory_model or settings.reasoning_model,
        "reasoning_effort": settings.reasoning_effort,
        "rag": not args.no_rag,
    }
    print(f"[{args.label}] {config}")

    if args.inventory_only:
        await redo_inventories(out_dir, args.photos)
        return

    await open_pool()
    # Re-running some photos replaces just those entries, so a run that failed
    # partway (credit, a provider outage) can be finished without redoing all.
    previous = out_dir / "runs.json"
    runs = [r for r in json.loads(previous.read_text())["runs"] if r["image"] not in args.photos] if previous.exists() else []
    try:
        async with OpenRouterClient() as client:
            for name in args.photos:
                run = await run_one(name, client, out_dir, rag=not args.no_rag, with_inventory=not args.skip_inventory)
                runs.append(run)
                inv = run.get("inventory", {})
                img = run.get("image_edit", {})
                print(flush=True)
                print(
                    f"  {name}: review {'ok ' + str(run.get('review_s')) + 's $' + format(run.get('review_cost_usd', 0), '.4f') if run['ok'] else 'FAILED ' + run['error']}"
                    + (f" | image {'ok ' + str(img.get('s')) + 's' if img.get('ok') else 'FAILED ' + str(img.get('error'))}" if run["ok"] else "")
                    + (f" | inventory {inv['summary']['total'] if inv.get('ok') else 'FAILED ' + str(inv.get('error'))}" if run["ok"] and inv else "")
                )
                (out_dir / "runs.json").write_text(json.dumps({"config": config, "runs": runs}, indent=1))
    finally:
        await close_pool()


if __name__ == "__main__":
    asyncio.run(main())
