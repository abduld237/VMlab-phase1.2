"""Round five: a change must end the problem it is written for (protocol, "Round five").

    .venv/bin/python scripts/test_strict_changes.py photos            # 1, 17, 4 and 6
    .venv/bin/python scripts/test_strict_changes.py photos --later    # judged in the cheaper queue

Every review here is the real graph with KNOWLEDGE_STRICT_CHANGES on, from saved first steps:
the evidence, the objects, the quick look and the pages the search found. Only the planner,
the specialists and the closing step run. Results: data/multimodal/runs/strict/changes/.
The votes that this round tried first are in the commit before the one that took them out.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

os.environ["KNOWLEDGE_STRICT_CHANGES"] = "true"  # before the settings are read

import test_multimodal_rag as rag  # noqa: E402
from spend import LIMIT_USD, MeteredClient, SpendingLimitReached, spent  # noqa: E402
from test_better_retrieval import improved  # noqa: E402
from test_multimodal_rag import RUNS, photo_path  # noqa: E402
from vmlab.graph.schemas import VisualEvidence  # noqa: E402
from vmlab.retrieval.multimodal import Found  # noqa: E402

STRICT = RUNS / "strict"
# A review with what is judged about it. None starts with less money left than this.
NEEDED = 0.13
PHOTOS = ["1", "17", "4", "6"]  # drawn by lot from the six not used in round four's try B


def source_of(stem: str) -> tuple[Path, dict]:
    """The saved review whose first steps are reused, and its folder."""
    folder = RUNS / "better" / "reviews"
    return folder, json.loads((folder / f"{stem}__improved.json").read_text())


def saved_pages(stem: str, r: dict) -> tuple[list[str], list[str], dict[str, list[str]]]:
    """The page ids of today's search with what each was picked for, and each agent's passages."""
    shared = [ids[: len(r["pages"])] for ids in r["knowledge_ids"].values()]
    own = {p: ids[len(shared[0]):] for p, ids in r["knowledge_ids"].items()}
    if any(ids != shared[0] for ids in shared):
        raise SystemExit(f"{stem}: the three agents do not share the same pages")
    return shared[0], [p["match"] for p in r["pages"]], own


class SavedKnowledge:
    """Gives the review the pages its search found before, instead of searching again."""

    def __init__(self, stem: str):
        self.stem = stem

    async def find(self, client, *, lookup, tenant_id=None, **_) -> Found:
        base = improved()
        ids, matches, own = saved_pages(self.stem, source_of(self.stem)[1])
        pages = await base.fetch(ids, tenant_id)
        if len(pages) != len(ids):
            raise SystemExit(f"{self.stem}: {len(ids) - len(pages)} saved pages are gone")
        for page, match in zip(pages, matches, strict=True):
            page.match = match
        passages = {p: await base.fetch(rows, tenant_id) for p, rows in own.items()}
        return Found(pages=pages, passages=passages, lookup=lookup)


# -------------------------------------------------------------- reviews ----


async def finished_review(stem: str, folder: Path) -> dict:
    source, r = source_of(stem)
    version = f"strict-{stem}"
    rag.KNOWLEDGE[version] = lambda: SavedKnowledge(stem)
    folder.mkdir(parents=True, exist_ok=True)
    photo_path(folder, stem).write_bytes(photo_path(source, stem).read_bytes())
    prepared = {"evidence": VisualEvidence.model_validate(r["evidence"]), "objects": r["objects"], "lookup": r["lookup"]}
    async with MeteredClient(f"round 5: review {stem}") as client:
        return await rag.review(client, folder, stem, version, prepared)


def show(r: dict, marks: list[dict]) -> None:
    timings = r["timings_ms"]
    print(f"\n== {r['photo']} {r['seconds']}s ${r['cost_usd']:.4f} planner {timings.get('planner')}ms "
          f"closing {timings.get('synthesis')}ms {r['errors'] or ''}")
    for c in r["corrections"]:
        print(f"   check {c['point']} {c['verdict']}{'' if c.get('solves', True) else ' (does not solve)'}: {c['why']} {c['change'][:120]}")
    n = 0
    for section in rag.SECTIONS:
        for item in r["findings"].get(section, []):
            mark = marks[n] if n < len(marks) else None
            n += 1
            tag = "" if mark is None else "good " if rag.grounded(mark) else "WEAK "
            print(f"   {tag}{section[:9]:9} {item['observation'][:150]}\n"
                  f"              do: {item['recommendation'][:200]} {item['supporting_rule_ids']}"
                  + (f"\n              judge: {mark['why']}" if mark and not rag.grounded(mark) else ""))


async def photos(*only: str) -> None:
    rag.LATER = "--later" in sys.argv
    folder = STRICT / "changes"
    await rag.open_pool()  # the judge reads the cited sources
    try:
        wanted = list(only or PHOTOS)
        fresh = [s for s in wanted if not (folder / f"{s}__strict-{s}.json").exists()]
        fit = int((LIMIT_USD - spent()) / NEEDED)  # only as many as the money covers, judge included
        done = [s for s in wanted if s not in fresh[fit:]]
        for stem in fresh[fit:]:
            print(f"{stem} left out: ${LIMIT_USD - spent():.3f} left")
        reviews = await asyncio.gather(*(finished_review(s, folder) for s in done))
        for r in reviews:
            print(rag.line(r), flush=True)
        if "--no-judge" in sys.argv:
            return
        async with MeteredClient("round 5: judge findings") as client:
            marks = await asyncio.gather(*(
                rag.check_findings(client, folder, s, f"strict-{s}", rag.JUDGE_MODEL) for s in done))
        judged = dict(zip(done, marks, strict=True))
        for stem, r in zip(done, reviews, strict=True):
            show(r, judged[stem])
        compare(judged)
    finally:
        await rag.close_pool()
    print(f"\nspent ${spent():.3f}")


def compare(judged: dict[str, list[dict]]) -> None:
    saved = json.loads((RUNS / "better" / "reviews" / "findings.json").read_text())["improved"]["marks"]
    print()
    totals = {"today": [], "strict": []}
    for stem, new in judged.items():
        old = [m for m in saved if Path(m["photo"]).stem == stem]
        totals["today"] += old
        totals["strict"] += new
        print(f"photo {stem:3} today {share(old)}   strict {share(new)}")
    for name, own in totals.items():
        print(f"{name:7} {share(own)}; not useful {sum(m['useful'] == 'no' for m in own)}, not clearly visible "
              f"{sum(m['visible'] != 'yes' for m in own)}, wrong source {sum(m['source'] == 'no' for m in own)}")


def share(marks: list[dict]) -> str:
    good = sum(map(rag.grounded, marks))
    return f"{good}/{len(marks)} ({good / len(marks):.0%})" if marks else "-"


if __name__ == "__main__":
    try:
        asyncio.run({"photos": photos}[sys.argv[1]](*(a for a in sys.argv[2:] if not a.startswith("--"))))
    except SpendingLimitReached as exc:
        print("STOPPED:", exc)
