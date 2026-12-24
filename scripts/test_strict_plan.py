"""Round five: votes on mistakes, nothing confirmed lost, changes that end the problem
(protocol, "Round five").

    .venv/bin/python scripts/test_strict_plan.py votes practice      # tuning: P1 to P5
    .venv/bin/python scripts/test_strict_plan.py votes final         # the twelve planted faults
    .venv/bin/python scripts/test_strict_plan.py reviews practice P1 # a finished review
    .venv/bin/python scripts/test_strict_plan.py reviews final F01 F09
    .venv/bin/python scripts/test_strict_plan.py reviews photos      # 1, 17, 4 and 6, judged

Every review here is the real graph with KNOWLEDGE_STRICT_PLAN on, from saved first steps:
the evidence, the objects, the quick look and the pages the search found. Only the votes,
the planner, the specialists and the closing step run. Results: data/multimodal/runs/strict/.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path

os.environ["KNOWLEDGE_STRICT_PLAN"] = "true"  # before the settings are read

import test_multimodal_rag as rag  # noqa: E402
from spend import LIMIT_USD, MeteredClient, SpendingLimitReached, spent  # noqa: E402
from test_better_retrieval import improved  # noqa: E402
from test_multimodal_rag import RUNS, get_settings, photo_path  # noqa: E402
from vmlab.graph.nodes import votes  # noqa: E402
from vmlab.graph.nodes.reasoning import agent_image_url  # noqa: E402
from vmlab.graph.schemas import VisualEvidence  # noqa: E402
from vmlab.retrieval.multimodal import RERANK_PX, Found, halves  # noqa: E402

STRICT = RUNS / "strict"
# A review with what is judged about it. None starts with less money left than this.
NEEDED = {"practice": 0.12, "final": 0.11, "photos": 0.145}
PHOTOS = ["1", "17", "4", "6"]  # drawn by lot from the six not used in round four's try B
FAULTS = [f"F{n:02}" for n in range(1, 13)]
PRACTICE = ["P1", "P2", "P3", "P4", "P5"]
# The lines of the saved quick looks that are the planted mistake, read by hand.
PLANTED = {
    "F01": [2], "F02": [2], "F03": [1], "F04": [1], "F05": [2, 4], "F06": [2], "F07": [2], "F08": [2],
    "F09": [4], "F10": [2, 3], "F11": [1, 2], "F12": [],
    "P1": [1], "P2": [2], "P3": [1], "P4": [1], "P5": [2],
}


def source_of(stem: str) -> tuple[Path, dict]:
    """The saved review whose first steps are reused, and its folder."""
    if stem.startswith("F"):
        folder, version = rag.faults_folder("final"), "multimodal"
    elif stem.startswith("P"):
        folder = RUNS / ("practice-faults" if stem == "P4" else "practice2-faults")
        version = "multimodal"
    else:
        folder, version = RUNS / "better" / "reviews", "improved"
    return folder, json.loads((folder / f"{stem}__{version}.json").read_text())


def saved_pages(stem: str, r: dict) -> tuple[list[str], list[str], dict[str, list[str]]]:
    """The page ids of today's search with what each was picked for, and each agent's passages."""
    shared = [ids[: len(r["pages"])] for ids in r["knowledge_ids"].values()]
    own = {p: ids[len(shared[0]):] for p, ids in r["knowledge_ids"].items()}
    if stem.startswith("F"):  # those reviews ran before the finder notes; test 7 searched again
        found = json.loads((RUNS / "better" / "faults" / f"{stem}.json").read_text())["pages"]
        return [p["id"] for p in found], [p["match"] for p in found], own
    if any(ids != shared[0] for ids in shared):
        raise SystemExit(f"{stem}: the three agents do not share the same pages")
    return shared[0], [p["match"] for p in r["pages"]], own


# What a review's record leaves out: the votes, and which mistakes were written late.
EXTRA: dict[str, dict] = {}
_run_analysis = rag.run_analysis
_hold_votes = votes.hold_votes


async def run_and_keep(**kwargs):
    result, telemetry = await _run_analysis(**kwargs)
    if isinstance(kwargs.get("knowledge"), SavedKnowledge):
        EXTRA[kwargs["knowledge"].stem] = {k: telemetry[k] for k in ("votes", "written_mistakes")}
    return result, telemetry


rag.run_analysis = run_and_keep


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


# ---------------------------------------------------------------- votes ----


async def vote_on(client: MeteredClient, stem: str, folder: Path) -> dict:
    path = folder / f"{stem}.json"
    if path.exists():
        return json.loads(path.read_text())
    source, r = source_of(stem)
    lines = r["lookup"]["stands_out"]
    photo = photo_path(source, stem).read_bytes()
    url = agent_image_url(photo, get_settings().image_long_edge_px)
    sides = halves(url)
    pictures = [sides[0][1], *(half for _, _, half in sides)] if sides else [agent_image_url(photo, RERANK_PX)]
    before, started = spent(), time.monotonic()
    good, cost = await votes.hold_votes(
        client, pictures=pictures, lines=lines, timeout=get_settings().knowledge_vote_timeout_seconds)
    voted, counts = votes.confirmed(good)
    out = {
        "stem": stem, "lines": lines, "ballots": good, "voted": voted, "counts": counts,
        "cost": round(cost, 5),
        "seconds": round(time.monotonic() - started, 1), "ledger": round(spent() - before, 5),
    }
    folder.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, indent=1, ensure_ascii=False))
    return out


async def run_votes(which: str, *only: str) -> None:
    stems = list(only) or {"practice": PRACTICE, "final": FAULTS}[which]
    folder = STRICT / "votes" / (which if which == "final" else f"practice-{os.environ.get('TRY', '1')}")
    async with MeteredClient(f"round 5: votes {which}") as client:
        client.store_every_prompt = False
        results = await asyncio.gather(*(vote_on(client, s, folder) for s in stems))
    caught = 0
    for out in results:
        planted = PLANTED[out["stem"]]
        found = bool(set(planted) & set(out["voted"] or []))
        caught += found
        print(f"\n{out['stem']} {'planted mistake confirmed' if found else 'MISSED' if planted else 'nothing noticed'}"
              f"  {out['seconds']}s ${out['cost']}  {len(out['ballots'])} voters")
        for n, line in enumerate(out["lines"], 1):
            grades = out["counts"].get(str(n)) or out["counts"].get(n) or []
            print(f"  {'*' if n in planted else ' '}{'X' if n in (out['voted'] or []) else ' '} "
                  f"{'/'.join(map(str, grades)) or '-':7} {n}. {line}")
    noticed = [s for s in stems if PLANTED[s]]
    others = sum(len(set(o["voted"] or []) - set(PLANTED[o["stem"]])) for o in results)
    print(f"\nconfirmed {caught} of {len(noticed)} noticed; other lines confirmed {others}; "
          f"mean {sum(o['cost'] for o in results) / len(results):.4f} $ and "
          f"{sum(o['seconds'] for o in results) / len(results):.1f} s; spent ${spent():.3f}")


# -------------------------------------------------------------- reviews ----


async def finished_review(stem: str, folder: Path) -> dict:
    source, r = source_of(stem)
    version = f"strict-{stem}"
    rag.KNOWLEDGE[version] = lambda: SavedKnowledge(stem)
    folder.mkdir(parents=True, exist_ok=True)
    photo_path(folder, stem).write_bytes(photo_path(source, stem).read_bytes())
    prepared = {"evidence": VisualEvidence.model_validate(r["evidence"]), "objects": r["objects"], "lookup": r["lookup"]}
    saved = STRICT / "votes" / "final" / f"{stem}.json"
    if saved.exists():  # these votes are test (a) already: the review uses them, not new ones
        ballots = [{int(k): v for k, v in b.items()} for b in json.loads(saved.read_text())["ballots"]]

        async def given(*_, **__):
            return ballots, 0.0

        votes.hold_votes = given
    else:
        votes.hold_votes = _hold_votes
    path = folder / f"{stem}__{version}.json"
    fresh = not path.exists()
    async with MeteredClient(f"round 5: review {stem}") as client:
        r = await rag.review(client, folder, stem, version, prepared)
    if fresh:
        path.write_text(json.dumps({**r, **EXTRA.get(stem, {"votes": {}, "written_mistakes": []})}, indent=1))
    return json.loads(path.read_text())


def show(r: dict, marks: list[dict]) -> None:
    timings = r["timings_ms"]
    late = {k: v for k, v in timings.items() if k.startswith("mistake_")}
    print(f"\n== {r['photo']} {r['seconds']}s ${r['cost_usd']:.4f} votes {timings.get('votes')}ms planner "
          f"{timings.get('planner')}ms closing {timings.get('synthesis')}ms {late or ''} {r['errors'] or ''}")
    print("   confirmed:", r["faults"] or "none", "| votes", r.get("votes"), "| written late:", r.get("written_mistakes"))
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


async def run_reviews(which: str, *only: str) -> None:
    stems = list(only) or {"practice": PRACTICE, "final": ["F01", "F09"], "photos": PHOTOS}[which]
    folder = STRICT / "reviews"
    await rag.open_pool()  # the judge reads the cited sources
    rag.LATER = "--later" in sys.argv
    try:
        started = time.monotonic()
        reviews, done = [], []
        for stem in stems:
            # One after the other: each needs its own votes, and the money may run out.
            left = LIMIT_USD - spent()
            if not (folder / f"{stem}__strict-{stem}.json").exists() and left < NEEDED[which]:
                print(f"{stem} left out: ${left:.3f} left")
                continue
            reviews.append(await finished_review(stem, folder))
            done.append(stem)
        stems = done
        print(f"{time.monotonic() - started:.0f}s for {len(reviews)} reviews")
        judged: dict[str, list[dict]] = {}
        if which == "photos":
            async with MeteredClient("round 5: judge findings") as client:
                marks = await asyncio.gather(*(
                    rag.check_findings(client, folder, s, f"strict-{s}", rag.JUDGE_MODEL) for s in stems))
            judged = dict(zip(stems, marks, strict=True))
        for stem, r in zip(stems, reviews, strict=True):
            show(r, judged.get(stem, []))
        if which == "final":
            async with MeteredClient("round 5: judge planted") as client:
                faults = {f["id"]: f for f in rag.faults_of("final")}
                for stem, r in zip(stems, reviews, strict=True):
                    answer = await rag.ask(
                        client, folder / "judge" / f"{stem}__planted.json", model=rag.JUDGE_MODEL,
                        system=rag.prompt("planted"), schema=rag.CAUGHT_SCHEMA, name="planted",
                        content=[{"type": "text", "text": f"THE FAULT\n{faults[stem]['fault']}\n\nTHE REVIEW\n{rag.as_judged(r)}"}])
                    print(f"\n{stem} {'CAUGHT' if answer['caught'] else 'MISSED'} [{answer['n']}] {answer['why']}")
        if judged:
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
    steps = {"votes": run_votes, "reviews": run_reviews}
    try:
        asyncio.run(steps[sys.argv[1]](*(a for a in sys.argv[2:] if a != "--later")))
    except SpendingLimitReached as exc:
        print("STOPPED:", exc)
