"""Round four: every finished finding checked once more (protocol, "Round four").

    .venv/bin/python scripts/test_finding_check.py tune A     # the 74 judged findings of test 8
    .venv/bin/python scripts/test_finding_check.py test       # the 12 planted-fault reviews

A run checks the findings of saved reviews. The judge then gets each finding that changed as
it was and as it is now, in one list, without knowing which is which. The first test run also
has it judge the findings that did not change. Results: data/multimodal/runs/check/<run>/.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

import test_multimodal_rag as rag
from spend import MeteredClient, SpendingLimitReached, spent
from test_better_retrieval import PHOTOS, improved
from test_multimodal_rag import RUNS, get_settings
from vmlab.graph.nodes.check import check_section
from vmlab.graph.nodes.reasoning import agent_image_url
from vmlab.graph.schemas import SpecialistFinding
from vmlab.retrieval.multimodal import read_contents

CHECK = RUNS / "check"
FAULTS = [f"F{n:02}" for n in range(1, 13)]


def bare_issues(r: dict) -> list[str]:
    return [i for own in r["assignments"].values() for i in own if "(PAGE " not in i]


async def looked_up(client, r: dict) -> list:
    """The pages a finding without a source may get: the review's own, and more for the
    planned issues that had none."""
    base, index = improved(), improved().index
    ids = list(dict.fromkeys(i for own in r["knowledge_ids"].values() for i in own))
    rows = [index.row[i] for i in ids if i in index.row and index.cards[index.row[i]].kind == "page"]
    if lines := bare_issues(r):
        picks, _ = await read_contents(client, index, lines, model=get_settings().knowledge_question_model)
        rows += [row for own in picks for row in own]
    return [base.chunk(index.cards[row]) for row in dict.fromkeys(rows)]


async def check(client, source: Path, version: str, stem: str, folder: Path) -> dict:
    path = folder / f"{stem}.json"
    if path.exists():
        return json.loads(path.read_text())
    r = json.loads((source / f"{stem}__{version}.json").read_text())
    photo = (source / f"{stem}.jpg").read_bytes()
    url = agent_image_url(photo, 1600)
    pages = await looked_up(client, r)

    async def section(name: str) -> dict:
        finding = SpecialistFinding.model_validate({"perspective": name, "items": r["findings"][name]})
        started = time.monotonic()
        after, checked, cost = await check_section(
            client, finding=finding, photo_url=url, faults=r["faults"], pages=pages,
            planned=r["assignments"].get(name, []),
            others=[i["observation"] for s, own in r["findings"].items() if s != name for i in own])
        return {"before": r["findings"][name], "after": [i.model_dump(mode="json") for i in after.items],
                "checked": [c.model_dump() for c in checked], "cost": cost,
                "seconds": round(time.monotonic() - started, 1)}

    names = [s for s in rag.SECTIONS if r["findings"].get(s)]
    out = dict(zip(names, await asyncio.gather(*(section(s) for s in names)), strict=True))
    saved = {"stem": stem, "sections": out, "pages": [p.id for p in pages], "faults": r["faults"]}
    folder.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(saved, indent=1, ensure_ascii=False))
    return saved


def key(section: str, item: dict) -> str:
    return json.dumps([section, item["observation"], item["recommendation"], item["supporting_rule_ids"]])


async def marks(client, source: Path, folder: Path, result: dict, everything: bool) -> dict[str, dict]:
    """The judge's mark for every finding as it was and as it is, by `key`."""
    before = {key(s, i): (s, i) for s, own in result["sections"].items() for i in own["before"]}
    after = {key(s, i): (s, i) for s, own in result["sections"].items() for i in own["after"]}
    rewritten = {(s, i["observation"]) for k, (s, i) in after.items() if k not in before}
    findings: dict[str, list] = {s: [] for s in rag.SECTIONS}
    for k, (section, item) in {**before, **after}.items():
        if everything or k not in before or (section, item["observation"]) in rewritten:
            findings[section].append(item)
    for own in findings.values():  # neither the old nor the new one always first
        own.sort(key=lambda i: (i["observation"], len(i["recommendation"]) % 7, i["recommendation"]))
    if not any(findings.values()):
        return {}
    stem = result["stem"]
    record = {"ok": True, "version": "judged", "findings": findings, "knowledge_ids": {"all": [
        *result["pages"], *json.loads(next(source.glob(f"{stem}__*.json")).read_text())["knowledge_ids"]["creative_vm"],
        *(i for p in source.glob(f"{stem}__*.json") for own in json.loads(p.read_text())["knowledge_ids"].values() for i in own)]}}
    (folder / f"{stem}__judged.json").write_text(json.dumps(record, indent=1))
    (folder / f"{stem}.jpg").write_bytes((source / f"{stem}.jpg").read_bytes())
    out = await rag.check_findings(client, folder, f"{stem}.png", "judged", rag.JUDGE_MODEL)
    flat = [(s, i) for s in rag.SECTIONS for i in findings[s]]
    return {key(s, i): m for (s, i), m in zip(flat, out, strict=True)}


async def run(name: str, source: Path, version: str, stems: list[str], earlier: dict | None) -> None:
    folder = CHECK / name
    folder.mkdir(parents=True, exist_ok=True)
    gate = asyncio.Semaphore(4)

    async def one(client, stem: str) -> tuple[dict, dict]:
        async with gate:
            result = await check(client, source, version, stem, folder)
            return result, await marks(client, source, folder, result, everything=earlier is None)

    async with MeteredClient(f"round 4: {name}") as client:
        results = await asyncio.gather(*(one(client, s) for s in stems))
    before, after, lines = [], [], []
    for result, judged in results:
        for section, own in result["sections"].items():
            def mark(item: dict, section=section, judged=judged, stem=result["stem"]) -> dict:
                return judged.get(key(section, item)) or earlier[(stem, section, item["observation"])]

            old, new = {key(section, i): i for i in own["before"]}, {key(section, i): i for i in own["after"]}
            before += [mark(i) for i in own["before"]]
            after += [mark(i) for i in own["after"]]
            for label, some in (("GONE", [i for k, i in old.items() if k not in new]),
                                ("NEW ", [i for k, i in new.items() if k not in old]),
                                ("SAME", [i for k, i in new.items() if k in old and not rag.grounded(mark(i))])):
                for item in some:
                    lines.append(f"{result['stem']} {label} {good(mark(item))} | {item['observation'][:170]}\n"
                                 f"      do: {item['recommendation'][:200]} {item['supporting_rule_ids']}\n"
                                 f"      judge: {mark(item)['visible']}/{mark(item)['useful']}/{mark(item)['source']} {mark(item)['why']}")
    print("\n".join(lines))
    for label, own in (("before", before), ("after", after)):
        n, fine = len(own), sum(map(rag.grounded, own))
        print(f"{label}: {n} findings, good {fine} ({fine / n:.1%}), fitting source "
              f"{sum(m['source'] == 'yes' for m in own)} ({sum(m['source'] == 'yes' for m in own) / n:.1%}), wrong source "
              f"{sum(m['source'] == 'no' for m in own)}, not useful {sum(m['useful'] == 'no' for m in own)}, "
              f"not clearly visible {sum(m['visible'] != 'yes' for m in own)}")
    seconds = sorted(max(s["seconds"] for s in r["sections"].values()) for r, _ in results)
    costs = [sum(s["cost"] for s in r["sections"].values()) for r, _ in results]
    print(f"slowest section per review: {seconds}; checks ${sum(costs) / len(costs):.4f} a review; spent ${spent():.2f}")


def good(mark: dict) -> str:
    return "good" if rag.grounded(mark) else "weak"


async def tune(name: str, *only: str) -> None:
    source = RUNS / "better" / "reviews"
    saved = json.loads((source / "findings.json").read_text())["improved"]["marks"]
    earlier = {(Path(m["photo"]).stem, m["section"], m["observation"]): m for m in saved}
    await run(f"tune-{name}", source, "improved", list(only) or [Path(p).stem for p in PHOTOS], earlier)


async def test() -> None:
    await run("test", RUNS / "backed", "plain", FAULTS, None)


if __name__ == "__main__":
    steps = {"tune": tune, "test": test}
    try:
        asyncio.run(steps[sys.argv[1]](*sys.argv[2:]))
    except SpendingLimitReached as exc:
        print("STOPPED:", exc)
