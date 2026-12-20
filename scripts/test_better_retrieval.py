"""Round two: the improved search against the live one (protocol, "Round two").

    python scripts/test_better_retrieval.py tune               # the 75 earlier questions
    python scripts/test_better_retrieval.py write              # 60 new questions
    python scripts/test_better_retrieval.py find               # test 6, strict count
    python scripts/test_better_retrieval.py second             # test 6, second count
    python scripts/test_better_retrieval.py faults             # test 7
    python scripts/test_better_retrieval.py review [photos]    # test 8
    python scripts/test_better_retrieval.py pairs              # test 8, the judge
    python scripts/test_better_retrieval.py findings           # an extra, not in the protocol
    python scripts/test_better_retrieval.py whole              # test 9
    python scripts/test_better_retrieval.py report

"Live" is the index without finder notes, which is the search of 19 December. Results are
kept in data/multimodal/runs/better/, apart from round one's, so both can be recounted.
Model calls that nobody waits on go through OpenAI's background queue, as in round one.
"""

from __future__ import annotations

import asyncio
import json
import random
import sys
from functools import lru_cache
from pathlib import Path

import numpy as np
import test_multimodal_rag as rag
from spend import ROOT, MeteredClient, spent
from test_multimodal_rag import FIND, RUNS, get_settings, is_right, rerank_pages
from vmlab.graph.nodes.reasoning import agent_image_url
from vmlab.retrieval.multimodal import (
    RERANK_PX,
    Card,
    KnowledgeBase,
    KnowledgeIndex,
    PageImages,
    read_contents,
)

BETTER = RUNS / "better"
SEED = 20261220
SEARCHES = {"live": 12, "improved": 24}  # how many pages the reranker gets for one question
PHOTOS = [f"{n}.png" for n in (1, 4, 6, 9, 12, 14, 17, 18)] + ["Ar22.jpeg", "Ar23.jpeg"]  # test 8
WHOLE = ["1.png", "12.png", "Ar23.jpeg"]  # test 9


@lru_cache(maxsize=1)
def improved_index() -> KnowledgeIndex:
    """The index with its finder notes, exactly as `load_index` builds it from the database."""
    from build_multimodal_index import VECTORS, finder_texts, load_cards

    rows = load_cards()
    cards = [Card(**row) for row in rows]
    finders = finder_texts(rows)
    for row, kind, _, content, _ in finders:
        if kind == "notes":
            cards[row].notes = content
        else:
            cards[row].asks.append(content)
    with np.load(VECTORS) as saved:
        if saved["notes_rows"].tolist() != [row for row, *_ in finders]:
            raise SystemExit("the vectors were made from other finder notes: run `embed` first")
        return KnowledgeIndex(cards, saved["text"], saved["picture"], saved["picture_rows"],
                              saved["notes"], saved["notes_rows"])


@lru_cache(maxsize=2)
def index_of(search: str) -> KnowledgeIndex:
    return rag.index() if search == "live" else improved_index()


@lru_cache(maxsize=1)
def improved() -> KnowledgeBase:
    return KnowledgeBase(improved_index(), PageImages(rag._page_file))


rag.KNOWLEDGE["improved"] = improved


async def question_vectors(client: MeteredClient, texts: list[str], path: Path) -> np.ndarray:
    """The questions' vectors, kept on disk. OpenAI's differ slightly from call to call, which
    can swap two close candidates, and a saved reranking refers to candidates by number."""
    if path.exists():
        with np.load(path) as saved:
            if saved["texts"].tolist() == texts:
                return saved["vectors"]
    vectors = np.asarray(await client.embed(texts, model=get_settings().knowledge_embedding_model), dtype=np.float32)
    path.parent.mkdir(parents=True, exist_ok=True)
    np.savez(path, texts=np.array(texts), vectors=vectors)
    return vectors


async def contents_picks(client: MeteredClient, path: Path, lines: list[str]) -> list[list[int]]:
    """What the improved search picks from the standards' list of contents, kept in `path`."""
    if path.exists():
        return json.loads(path.read_text())
    client.store_every_prompt = False
    picks, _ = await read_contents(client, improved_index(), lines, model=get_settings().knowledge_question_model)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(picks))
    return picks


async def answers(questions: list[dict], folder: Path, searches: list[str], purpose: str) -> list[dict]:
    """Each question through each search: the right page's place before and after reranking."""
    images = PageImages(rag._page_file)
    async with MeteredClient(purpose) as client:
        vectors = await question_vectors(client, [q["question"] for q in questions], folder / "vectors.npz")

        async def one(q: dict, vector: np.ndarray, search: str) -> dict:
            cards = index_of(search)
            right = cards.cards[cards.row[q["page"]]]

            def place(rows: list[int]) -> int:
                return next((n for n, row in enumerate(rows, 1) if is_right(cards.cards[row], right)), 0)

            picks: list[list[int]] = []
            if search == "improved":
                picks = await contents_picks(client, folder / "contents" / f"{q['slot']:02d}.json", [q["question"]])
            merged = cards.rank([q["question"]], [vector], within=cards.is_page, picks=picks)
            rows = list(dict.fromkeys([*(row for own in picks for row in own), *merged]))[: SEARCHES[search]]
            best = await rerank_pages(client, folder / search / f"{q['slot']:02d}.json", q["question"], cards, rows, images)
            return {"merged": place(merged), "candidate": place(rows), "reranked": place(best[:5]),
                    "picked": place(picks[0]) if picks else None, "top": [cards.cards[r].id for r in best[:5]]}

        found = await asyncio.gather(*(
            one(q, v, s) for q, v in zip(questions, vectors, strict=True) for s in searches))
    each = iter(found)
    return [{**q, "searches": {s: next(each) for s in searches}} for q in questions]


def show_places(results: list[dict], searches: list[str]) -> None:
    for s in searches:
        own = [r["searches"][s] for r in results]
        kinds = {k: f"{sum(r['searches'][s]['reranked'] > 0 for r in results if k in r['kind'])}"
                    f"/{sum(k in r['kind'] for r in results)}" for k in ("picture", "text")}
        print(f"{s:9} right page first {sum(o['reranked'] == 1 for o in own)}, in the top five "
              f"{sum(o['reranked'] > 0 for o in own)} of {len(own)} {kinds}; before reranking in the top five "
              f"{sum(0 < o['merged'] <= 5 for o in own)}, among the candidates "
              f"{sum(o['candidate'] > 0 for o in own)}, picked from the contents {sum(bool(o['picked']) for o in own)}")
    for r in results:
        missed = [s for s in searches if not r["searches"][s]["reranked"]]
        if missed:
            print(f"  {'+'.join(missed)} missed [{r['kind']}] {r['source']}: {r['question']} "
                  f"{[r['searches'][s]['merged'] for s in searches]}")


async def tune() -> None:
    """The improved search on round one's 60 questions, whose live answers are on file."""
    questions = [q for q in json.loads((FIND / "questions.json").read_text()) if not q["kind"].startswith("practice")]
    results = await answers(questions, BETTER / "tune", ["improved"], "round 2: tuning")
    (BETTER / "tune" / "results.json").write_text(json.dumps(results, indent=1, ensure_ascii=False))
    show_places(results, ["improved"])


async def write() -> None:
    """Sixty new questions from pages no earlier question was drawn from."""
    used = frozenset(path.stem.split("_", 1)[1] for path in (FIND / "questions").glob("*.json"))
    await rag.write_questions(BETTER / "find", SEED, used, "round 2: test 6 questions", ("picture", "text") * 30)
    print(f"{len(used)} pages left out because an earlier question was drawn from them")


async def find() -> None:
    questions = json.loads((BETTER / "find" / "questions.json").read_text())
    results = await answers(questions, BETTER / "find", list(SEARCHES), "round 2: test 6 search")
    (BETTER / "find" / "results.json").write_text(json.dumps(results, indent=1, ensure_ascii=False))
    show_places(results, list(SEARCHES))


ANSWERS_SCHEMA = rag._object(pages={"type": "array", "items": rag._object(
    n={"type": "integer"}, answers={"type": "string", "enum": ["yes", "no"]})})


async def second() -> None:
    """Second count: does any page of a search's top five answer the question all the same?

    Only for questions a search missed on the strict count; the others are answered already.
    The judge sees the pages of both searches together, shuffled, and not whose they are.
    """
    results = json.loads((BETTER / "find" / "results.json").read_text())
    cards, images = rag.index(), PageImages(rag._page_file)
    async with MeteredClient("round 2: test 6 second count") as client:

        async def judge(r: dict) -> dict[str, bool]:
            missed = [s for s in SEARCHES if not r["searches"][s]["reranked"]]
            pages = list(dict.fromkeys(i for s in missed for i in r["searches"][s]["top"]))
            if not pages:
                return {}
            random.Random(r["slot"]).shuffle(pages)
            shown = [cards.cards[cards.row[i]] for i in pages]
            await images.load(card.image_path for card in shown)
            content = [{"type": "text", "text": f"THE QUESTION\n{r['question']}\n\nTHE ANSWER IT WAS WRITTEN FOR\n"
                                                f"{r['answer']}\n\nTHE PAGES"}]
            for n, card in enumerate(shown, 1):
                content.append({"type": "text", "text": f"[{n}] {' '.join(card.content.split())[:1500]}"})
                if url := images.url(card.image_path, 512):
                    content.append({"type": "image_url", "image_url": {"url": url}})
            out = await rag.ask(client, BETTER / "find" / "judged" / f"{r['slot']:02d}.json", model=rag.JUDGE_MODEL,
                                system=rag.prompt("answers"), schema=ANSWERS_SCHEMA, name="answers", content=content)
            return {pages[a["n"] - 1]: a["answers"] == "yes" for a in out["pages"] if 1 <= a["n"] <= len(pages)}

        for r, judged in zip(results, await asyncio.gather(*(judge(r) for r in results)), strict=True):
            for own in r["searches"].values():
                own["good"] = [i for i in own["top"] if judged.get(i)]
                own["answered"] = own["reranked"] > 0 or bool(own["good"])
    (BETTER / "find" / "results.json").write_text(json.dumps(results, indent=1, ensure_ascii=False))
    for s in SEARCHES:
        print(f"{s:9} answered {sum(r['searches'][s]['answered'] for r in results)} of {len(results)}, "
              f"strictly {sum(r['searches'][s]['reranked'] > 0 for r in results)}")


def labels(index: KnowledgeIndex, ids) -> list[str]:
    return [index.cards[index.row[i]].cite_as[0] for i in ids if i in index.row and index.cards[index.row[i]].cite_as]


async def faults() -> None:
    """Test 7: does a page that deals with the planted fault reach the reviewers?"""
    fitting = json.loads((ROOT / "docs" / "fitting-rules.json").read_text())
    folder, base = rag.faults_folder("final"), improved()
    async with MeteredClient("round 2: test 7") as client:
        client.store_every_prompt = False
        gate = asyncio.Semaphore(3)

        async def one(fault: dict) -> dict:
            path = BETTER / "faults" / f"{fault['id']}.json"
            live = json.loads((folder / f"{fault['id']}__multimodal.json").read_text())
            if not path.exists():
                photo = rag.photo_path(folder, fault["id"]).read_bytes()
                async with gate:
                    found = await base.find(
                        client, photo_url=agent_image_url(photo, get_settings().image_long_edge_px),
                        small_photo_url=agent_image_url(photo, RERANK_PX), lookup=live["lookup"],
                    )
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps({
                    "pages": [{"id": p.id, "source": (p.cite_as or [""])[0], "heading": p.heading, "match": p.match}
                              for p in found.pages],
                    "cost_usd": found.cost_usd, "timings_ms": found.timings_ms, "notes": found.notes,
                }, indent=1, ensure_ascii=False))
            new = json.loads(path.read_text())
            pages = [i for i in dict.fromkeys(i for ids in live["knowledge_ids"].values() for i in ids)
                     if base.index.is_page[base.index.row[i]]]
            want = set(fitting[fault["id"]])
            return {"id": fault["id"], "fault": fault["fault"], "standard": fault["standard"],
                    "live": sorted(want & set(labels(base.index, pages))), "live_pages": len(pages),
                    "improved": sorted(want & {p["source"] for p in new["pages"]}),
                    "improved_pages": len(new["pages"]), "cost_usd": new["cost_usd"],
                    "timings_ms": new["timings_ms"], "notes": new["notes"]}

        results = await asyncio.gather(*(one(f) for f in rag.faults_of("final")))
    (BETTER / "faults" / "results.json").write_text(json.dumps(results, indent=1, ensure_ascii=False))
    for s in SEARCHES:
        print(f"{s:9} a fitting page reached the reviewers for {sum(bool(r[s]) for r in results)} of {len(results)}")
    for r in results:
        print(f"  {r['id']} {r['standard']} live {r['live'] or '-'} improved {r['improved'] or '-'} {r['notes'] or ''} "
              f"{r['timings_ms']} ${r['cost_usd']:.4f} | {r['fault'][:90]}")


async def review() -> None:
    """Test 8: the improved search in whole reviews that reuse the live review's look at the photo."""
    folder, final = BETTER / "reviews", RUNS / "final"
    folder.mkdir(parents=True, exist_ok=True)
    photos = [p for p in PHOTOS if p in sys.argv] or PHOTOS
    for name in photos:
        stem = Path(name).stem
        rag.photo_path(folder, name).write_bytes(rag.photo_path(final, name).read_bytes())
        (folder / f"{stem}__live.json").write_text((final / f"{stem}__multimodal.json").read_text())
    improved()
    gate = asyncio.Semaphore(3)

    async def one(name: str) -> None:
        live = json.loads((folder / f"{Path(name).stem}__live.json").read_text())
        prepared = {"evidence": rag.VisualEvidence.model_validate(live["evidence"]),
                    "objects": live["objects"], "lookup": live["lookup"]}
        async with gate, MeteredClient("round 2: test 8 reviews") as client:
            print(rag.line(await rag.review(client, folder, name, "improved", prepared)), flush=True)

    await rag.open_pool()
    try:
        await asyncio.gather(*(one(name) for name in photos))
    finally:
        await rag.close_pool()


async def pairs() -> None:
    folder = BETTER / "reviews"
    photos = [p for p in PHOTOS if (folder / f"{Path(p).stem}__improved.json").exists()]
    async with MeteredClient("round 2: test 8 judge") as client:
        results = await rag.pair_results(client, folder, photos, "live", rag.JUDGE_MODEL, "improved")
    (folder / "pairs.json").write_text(json.dumps(results, indent=1, ensure_ascii=False))
    print("improved against live:", rag.tally(results))
    for name, r in results.items():
        print(f"  {name:10} {r['result']:8} {r['votes']} {r['difference']} {' || '.join(r['why'])}")


async def findings() -> None:
    """Not in the protocol: every finding of test 8 held against its photo and its source.

    The same check as in test 1. Live's marks are those of round one; only Improved's are new.
    """
    photos = [p for p in PHOTOS if (BETTER / "reviews" / f"{Path(p).stem}__improved.json").exists()]
    sides = {"live": (RUNS / "final", "multimodal"), "improved": (BETTER / "reviews", "improved")}
    out = {}
    async with MeteredClient("round 2: check of the findings") as client:
        for side, (folder, version) in sides.items():
            marks = [m for own in await asyncio.gather(*(
                rag.check_findings(client, folder, p, version, rag.JUDGE_MODEL) for p in photos)) for m in own]
            standard = [m for m in marks if any(c.startswith("VM-00") for c in m["cites"])]
            out[side] = {
                "all": len(marks), "grounded": sum(map(rag.grounded, marks)),
                "false": sum(m["visible"] == "no" for m in marks), "partly": sum(m["visible"] == "partly" for m in marks),
                "not_useful": sum(m["useful"] == "no" for m in marks),
                "sources_given": sum(m["source"] != "none" for m in marks),
                "source_wrong": sum(m["source"] == "no" for m in marks),
                "standard": len(standard), "standard_fits": sum(m["source"] == "yes" for m in standard), "marks": marks,
            }
            print(side, {k: v for k, v in out[side].items() if k != "marks"})
    (BETTER / "reviews" / "findings.json").write_text(json.dumps(out, indent=1, ensure_ascii=False))


async def whole() -> None:
    """Test 9: three reviews from the start, three at once as in round one."""
    folder = BETTER / "whole"
    folder.mkdir(parents=True, exist_ok=True)
    for name in WHOLE:
        rag.photo_path(folder, name).write_bytes(rag.photo_path(RUNS / "final", name).read_bytes())
    improved()

    async def one(name: str) -> dict:
        async with MeteredClient("round 2: test 9 whole reviews") as client:
            return await rag.review(client, folder, name, "improved")

    await rag.open_pool()
    try:
        results = await asyncio.gather(*(one(name) for name in WHOLE))
    finally:
        await rag.close_pool()
    for r in results:
        print(rag.line(r), {k: round(v / 1000, 1) for k, v in r.get("timings_ms", {}).items()})
    print(f"average {np.mean([r['seconds'] for r in results]):.1f}s ${np.mean([r['cost_usd'] for r in results]):.4f}")


async def report() -> None:
    """All of round two in one file."""
    live = [json.loads((RUNS / "final" / f"{Path(n).stem}__multimodal.json").read_text()) for n in rag.FINAL]
    new = [json.loads((BETTER / "whole" / f"{Path(n).stem}__improved.json").read_text()) for n in WHOLE]
    extra = BETTER / "reviews" / "findings.json"
    out = {
        "tune": json.loads((BETTER / "tune" / "results.json").read_text()),
        "find": json.loads((BETTER / "find" / "results.json").read_text()),
        "faults": json.loads((BETTER / "faults" / "results.json").read_text()),
        "pairs": json.loads((BETTER / "reviews" / "pairs.json").read_text()),
        "findings": json.loads(extra.read_text()) if extra.exists() else None,
        "live": {"seconds": float(np.mean([r["seconds"] for r in live])), "cost": float(np.mean([r["cost_usd"] for r in live]))},
        "whole": {"seconds": [r["seconds"] for r in new], "cost": [r["cost_usd"] for r in new],
                  "timings_ms": [r["timings_ms"] for r in new], "errors": [r["errors"] for r in new]},
        "spent": spent(),
    }
    (BETTER / "report.json").write_text(json.dumps(out, indent=1, ensure_ascii=False))
    print(f"written to {BETTER / 'report.json'}")


STEPS = {"tune": tune, "write": write, "find": find, "second": second, "faults": faults, "review": review,
         "pairs": pairs, "findings": findings, "whole": whole, "report": report}


if __name__ == "__main__":
    step = sys.argv[1] if len(sys.argv) > 1 else ""
    if step not in STEPS:
        sys.exit(__doc__)
    rag.LATER = "--now" not in sys.argv
    asyncio.run(STEPS[step]())
    print(f"spent so far ${spent():.2f}")
