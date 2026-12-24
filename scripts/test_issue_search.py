"""Round three: one more search for every issue without a page (protocol, "Round three").

    python scripts/test_issue_search.py practice           # two practice photos, for tuning
    python scripts/test_issue_search.py run                # ten photos and twelve faults
    python scripts/test_issue_search.py sources [practice] # every source added, to read by hand
    python scripts/test_issue_search.py count

Each review runs once; its closing check runs twice, with the pages found and without. The
results are in data/multimodal/runs/<folder>/.
"""

from __future__ import annotations

import asyncio
import copy
import json
import os
import sys
from pathlib import Path

os.environ["KNOWLEDGE_ISSUE_SEARCH"] = "true"

import test_multimodal_rag as rag
from spend import MeteredClient, SpendingLimitReached, spent
from test_better_retrieval import PHOTOS, improved, improved_index
from test_multimodal_rag import RUNS
from vmlab.graph import pipeline
from vmlab.graph.nodes.reasoning import synthesise

FOLDER = RUNS / (os.environ.get("ROUND") or "backed")
PRACTICE = ["7.png", "16.png"]
FAULTS = [f"F{n:02}" for n in range(1, 13)]

_back_up = pipeline.back_up
rag.KNOWLEDGE.update(backed=improved, plain=improved)


async def closing_twice(state, client):
    """The closing check as Backed has it; the one of Plain is kept on the client."""
    if not state.get("backing"):
        client.plain = None
        return await synthesise(state, client)
    backed, plain = await asyncio.gather(
        synthesise(state, client), synthesise({**state, "backing": []}, client))
    client.plain, client.closing = plain, backed
    return backed


async def metered_back_up(task, client, knowledge):
    out = await _back_up(task, client, knowledge)
    client.searches = getattr(client, "searches", 0.0) + out.get("cost_usd", 0.0)
    return out


def load(stem: str, version: str, folder: Path | None = None) -> dict:
    return json.loads(((folder or FOLDER) / f"{stem}__{version}.json").read_text())


async def both(name: str, source: Path, earlier: str, purpose: str) -> None:
    """One review, saved as `backed` and as `plain`."""
    stem = Path(name).stem
    FOLDER.mkdir(parents=True, exist_ok=True)
    rag.photo_path(FOLDER, name).write_bytes(rag.photo_path(source, name).read_bytes())
    if (FOLDER / f"{stem}__plain.json").exists():
        return
    known = load(stem, earlier, source)
    prepared = {"evidence": rag.VisualEvidence.model_validate(known["evidence"]),
                "objects": known["objects"], "lookup": known["lookup"]}
    async with MeteredClient(purpose) as client:
        backed = await rag.review(client, FOLDER, name, "backed", prepared)
        if not backed["ok"]:
            raise RuntimeError(f"{name}: {backed['error']}")
        backed.update(telemetry(client))
        plain = copy.deepcopy(backed)
        plain["version"], plain["same"] = "plain", client.plain is None
        if client.plain:
            out, own = client.plain, client.closing
            plain.update(
                summary=out["synthesis"].overall_summary, uncertainty=out["synthesis"].uncertainty_note,
                actions=[a.model_dump(mode="json") for a in out["synthesis"].actions],
                findings={f.perspective.value: [i.model_dump(mode="json") for i in f.items]
                          for f in out["reconciled"]},
                corrections=out["corrections"],
                closing_extra_ms=own["stage_timings_ms"]["synthesis"] - out["stage_timings_ms"]["synthesis"],
                closing_extra_usd=own["cost_usd"] - out["cost_usd"],
            )
        for r in (backed, plain):
            (FOLDER / f"{stem}__{r['version']}.json").write_text(json.dumps(r, indent=1))
    print(rag.line(backed), f"| issues {backed['issues']}, no page {len(backed['unbacked'])}, "
          f"found {len(backed['backing'])}, wait {waited(backed):.1f}s", flush=True)


def telemetry(client) -> dict:
    kept = client.telemetry
    return {"unbacked": kept["unbacked"], "backing": kept["backing"],
            "issues": sum(map(len, kept["assignments"].values())), "searches_usd": getattr(client, "searches", 0.0)}


def waited(r: dict) -> float:
    """Seconds the review waited for the searches after the last specialist was done."""
    times = r["timings_ms"]
    last = max([v for k, v in times.items() if k.startswith("issue_search_")], default=0)
    return max(0, last - max(times.get(s, 0) for s in rag.SECTIONS)) / 1000


_run = rag.run_analysis


async def run_and_keep(**kwargs):
    result, kept = await _run(**kwargs)
    kwargs["client"].telemetry = kept
    return result, kept


async def many(tasks: list, at_once: int = 4) -> None:
    pipeline.synthesise, pipeline.back_up = closing_twice, metered_back_up
    rag.run_analysis = run_and_keep
    improved()
    gate = asyncio.Semaphore(at_once)

    async def one(task) -> None:
        async with gate:
            await both(*task)

    await rag.open_pool()
    try:
        for r in await asyncio.gather(*(one(t) for t in tasks), return_exceptions=True):
            if isinstance(r, BaseException):
                print("FAILED", type(r).__name__, r)
    finally:
        await rag.close_pool()
    print(f"spent so far ${spent():.2f}")


async def practice() -> None:
    await many([(p, RUNS / "round3", "multimodal", "round 3: practice") for p in PRACTICE])


async def run() -> None:
    await many([(p, RUNS / "better" / "reviews", "improved", "round 3: reviews") for p in PHOTOS]
               + [(f"{f}.png", RUNS / "final-faults", "multimodal", "round 3: reviews") for f in FAULTS])


def items(r: dict) -> list[tuple[str, dict]]:
    return [(s, i) for s in rag.SECTIONS for i in r["findings"].get(s, [])]


async def sources() -> None:
    cards = improved_index()
    for path in sorted(FOLDER.glob("*__backed.json")):
        r, plain = json.loads(path.read_text()), load(path.name.split("__")[0], "plain")
        print(f"\n=== {r['photo']}: {len(r['unbacked'])} without a page, {len(r['backing'])} found")
        found = {b["source"]: b for b in r["backing"]}
        for b in r["backing"]:
            card = cards.cards[cards.row[b["id"]]]
            print(f"  FOUND {b['source']} {card.heading} | FOR {b['issue']}")
        before = {(s, i["observation"]): i for s, i in items(plain)}
        for section, item in items(r):
            for label in set(item["supporting_rule_ids"]) & set(found):
                card = cards.cards[cards.row[found[label]["id"]]]
                old = before.get((section, item["observation"]))
                if old and label in old["supporting_rule_ids"]:
                    continue
                print(f"  ADDED {label} TO {section}: {item['observation']}\n     Do: {item['recommendation']}"
                      f"\n     Had: {old and old['supporting_rule_ids']}  Before: {old and old['recommendation']}"
                      f"\n     Page: {' '.join(card.content.split())[:420]}")


async def count() -> None:
    """What the search changed: the most that mark 1 of the protocol could rise by."""
    total, cited, added, first = [0, 0], [0, 0], 0, 0
    backed = [json.loads(p.read_text()) for p in FOLDER.glob("*__backed.json")]
    for r in backed:
        plain, found = load(Path(r["photo"]).stem, "plain"), {b["source"] for b in r["backing"]}
        for n, version in enumerate((plain, r)):
            total[n] += len(items(version))
            cited[n] += sum(bool(i["supporting_rule_ids"]) for _, i in items(version))
        before = {(s, i["observation"]): set(i["supporting_rule_ids"]) for s, i in items(plain)}
        for section, item in items(r):
            own = set(item["supporting_rule_ids"])
            if own & found - before.get((section, item["observation"]), set()):
                added += 1
                first += not own - found
    print(f"issues {sum(r['issues'] for r in backed)}, without a page {sum(len(r['unbacked']) for r in backed)}, "
          f"page found {sum(len(r['backing']) for r in backed)}")
    print(f"findings {total}, with any source {cited}; given a page found later {added}, "
          f"of which had no other source {first}")
    print(f"longest wait {max(map(waited, backed)):.1f}s, searches ${sum(r['searches_usd'] for r in backed) / len(backed):.4f} a review")


if __name__ == "__main__":
    steps = {f.__name__: f for f in (practice, run, sources, count)}
    try:
        asyncio.run(steps[sys.argv[1]]())
    except SpendingLimitReached as exc:
        print("STOPPED:", exc)
