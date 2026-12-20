"""Test the multimodal RAG against today's review: docs/multimodal-rag-protocol.md.

    python scripts/test_multimodal_rag.py review --set final               # tests 1 and 5
    python scripts/test_multimodal_rag.py pairs|findings --set final --later
    python scripts/test_multimodal_rag.py plant --set final                # test 2
    python scripts/test_multimodal_rag.py review --set final-faults --photos F01 ...
    python scripts/test_multimodal_rag.py faults --set final --later
    python scripts/test_multimodal_rag.py find write|practice|run          # test 3
    python scripts/test_multimodal_rag.py standards                        # test 4
    python scripts/test_multimodal_rag.py report                           # all of it, in one file

Every result is one small file in data/multimodal/runs/, written as soon as it exists,
so a stopped run carries on where it was and nothing paid for is lost. The judge's
prompts and the pass marks are read from the protocol, which was committed before any
of this ran.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import re
import sys
import time
import traceback
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image

from spend import ROOT, MeteredClient, spent

from vmlab.api.routes.analyses import PerQueryRetriever  # noqa: E402
from vmlab.config import get_settings  # noqa: E402
from vmlab.graph.nodes import team  # noqa: E402
from vmlab.graph.nodes.validate import validate_and_normalise  # noqa: E402
from vmlab.graph.pipeline import run_analysis  # noqa: E402
from vmlab.graph.schemas import VisualEvidence  # noqa: E402
from vmlab.retrieval.multimodal import (  # noqa: E402
    Card,
    Found,
    KnowledgeBase,
    KnowledgeIndex,
    LookUp,
    PageImages,
    QUESTIONS_PROMPT,
    _Questions,
    build_queries,
    candidate_blocks,
)
from vmlab.models.openrouter import strict_schema  # noqa: E402
from vmlab.retrieval.retriever import Retriever  # noqa: E402
from vmlab.tenancy.session import close_pool, open_pool, service_session  # noqa: E402

BENCHMARK = ROOT / "data" / "benchmark"
RUNS = ROOT / "data" / "multimodal" / "runs"
PROTOCOL = ROOT / "docs" / "multimodal-rag-protocol.md"

TUNING = ["2.png", "7.png", "8.png", "16.png", "Ar_24.jpeg"]
FINAL = [f"{n}.png" for n in (1, 3, 4, 5, 6, 9, 10, 12, 13, 14, 15, 17, 18)] + ["Ar22.jpeg", "Ar23.jpeg"]
VERSIONS = ("today", "none", "text", "multimodal")


def prompt(name: str) -> str:
    """A judge prompt, exactly as committed in the protocol."""
    found = re.search(rf"```text id={name}\n(.*?)```", PROTOCOL.read_text(), re.S)
    if not found:
        raise SystemExit(f"no prompt called {name} in {PROTOCOL}")
    return found.group(1).strip()


# ---------------------------------------------------------- the versions ----


class NoKnowledge:
    """The new review with no documents at all."""

    async def find(self, client, **_) -> Found:
        return Found()


@lru_cache(maxsize=1)
def index() -> KnowledgeIndex:
    from build_multimodal_index import VECTORS, load_cards

    cards = [Card(**row) for row in load_cards()]
    with np.load(VECTORS) as saved:
        return KnowledgeIndex(cards, saved["text"], saved["picture"], saved["picture_rows"])


async def _page_file(path: str) -> bytes:
    from build_multimodal_index import PAGES

    return (PAGES / path).read_bytes()


@lru_cache(maxsize=2)
def knowledge(pictures: bool) -> KnowledgeBase:
    return KnowledgeBase(index(), PageImages(_page_file), pictures=pictures)


KNOWLEDGE = {
    "today": lambda: None, "none": NoKnowledge,
    "text": lambda: knowledge(False), "multimodal": lambda: knowledge(True),
}  # round two adds its own


def version_of(name: str):
    return KNOWLEDGE[name]()


# --------------------------------------------------------------- reviews ----


def photo_path(folder: Path, name: str) -> Path:
    return folder / f"{Path(name).stem}.jpg"


def prepare_photo(source: Path, folder: Path, name: str) -> bytes:
    """The photo as an upload would store it (checked, turned upright, 1,600 px)."""
    settings = get_settings()
    path = photo_path(folder, name)
    if not path.exists():
        image = validate_and_normalise(
            source.read_bytes(), long_edge=settings.image_long_edge_px, max_bytes=settings.max_upload_bytes
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(image.data)
    return path.read_bytes()


async def review(
    client: MeteredClient, folder: Path, name: str, version: str, prepared: dict | None = None
) -> dict:
    """One version's review of one photo, saved. A failed one is run once more."""
    path = folder / f"{Path(name).stem}__{version}.json"
    if path.exists():
        return json.loads(path.read_text())
    photo = photo_path(folder, name).read_bytes()
    client.store_every_prompt = True  # the old review's own setting; the new one turns it off
    record: dict = {"photo": name, "version": version, "reused_evidence": prepared is not None}
    for attempt in (1, 2):
        try:
            result, telemetry = await run_analysis(
                client=client,
                retriever=PerQueryRetriever(tenant_id=None),
                image_bytes=photo,
                mime_type="image/jpeg",
                knowledge=version_of(version),
                prepared=prepared,
            )
        except Exception as exc:  # noqa: BLE001 - a failed review is a result
            record.update(ok=False, attempt=attempt, error=f"{type(exc).__name__}: {exc}"[:500],
                          trace=traceback.format_exc()[-1500:])
            continue
        record.update(
            ok=True, attempt=attempt,
            seconds=round(telemetry["stage_timings_ms"]["total"] / 1000, 1),
            cost_usd=telemetry["cost_usd"],
            timings_ms=telemetry["stage_timings_ms"],
            attempts=telemetry["stage_attempts"],
            errors=telemetry["errors"],
            summary=result.synthesis.overall_summary,
            uncertainty=result.synthesis.uncertainty_note,
            actions=[a.model_dump(mode="json") for a in result.synthesis.actions],
            findings={f.perspective.value: [i.model_dump(mode="json") for i in f.items] for f in result.findings},
            evidence=result.evidence.model_dump(mode="json"),
            objects=telemetry["objects"], lookup=telemetry["lookup"], strength=telemetry["strength"],
            faults=telemetry["faults"], first_look=telemetry["first_look"],
            checks=telemetry["checks"], pages=telemetry["pages"],
            assignments=telemetry["assignments"], corrections=telemetry["corrections"],
            knowledge_ids=telemetry["evidence_refs"],
        )
        record.pop("error", None)
        record.pop("trace", None)
        break
    path.write_text(json.dumps(record, indent=1))
    return record


async def review_photo(folder: Path, name: str, versions: list[str], purpose: str) -> list[dict]:
    """All wanted versions of one photo. The new ones share evidence and object list.

    Multimodal goes first and makes both, so its time and cost are those of a full
    review (test 5). The others then differ from it in the knowledge and nothing else.
    """
    async with MeteredClient(purpose) as client, MeteredClient(purpose) as old:
        out = []
        today = asyncio.create_task(review(old, folder, name, "today")) if "today" in versions else None
        new = [v for v in ("multimodal", "text", "none") if v in versions]
        if new:
            first = await review(client, folder, name, "multimodal")
            out.append(first)
            if first["ok"]:
                def shared() -> dict:
                    return {"evidence": VisualEvidence.model_validate(first["evidence"]),
                            "objects": first["objects"], "lookup": first["lookup"]}
                out += await asyncio.gather(*(
                    review(client, folder, name, v, shared()) for v in new if v != "multimodal"
                ))
        if today:
            out.append(await today)
        for record in out:
            print(line(record), flush=True)
        return out


def line(r: dict) -> str:
    if not r["ok"]:
        return f"  {r['photo']:11} {r['version']:11} FAILED {r['error'][:160]}"
    counts = "/".join(str(len(v)) for v in r["findings"].values())
    cited = sum(bool(i["supporting_rule_ids"]) for v in r["findings"].values() for i in v)
    pages = len({k for ids in r["knowledge_ids"].values() for k in ids})
    return (f"  {r['photo']:11} {r['version']:11} {r['seconds']:5.1f}s ${r['cost_usd']:.4f} "
            f"points {counts} cited {cited} sources {pages} {r['errors'] or ''}")


async def run_reviews(folder: Path, photos: list[str], versions: list[str], at_once: int) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for name in photos:
        prepare_photo(BENCHMARK / name, folder, name)
    if any(v in versions for v in ("text", "multimodal")):
        await asyncio.to_thread(index)
    gate = asyncio.Semaphore(at_once)

    async def one(name: str) -> None:
        async with gate:
            await review_photo(folder, name, versions, f"reviews: {folder.name}")

    await open_pool()
    started = time.monotonic()
    try:
        await asyncio.gather(*(one(name) for name in photos))
    finally:
        await close_pool()
    print(f"{time.monotonic() - started:.0f}s; spent so far ${spent():.2f}")


# -------------------------------------------------------- planted faults ----

IMAGE_MODEL = "openai:gpt-image-2.6-flare"
PLANT = (
    "Edit this photograph of a shop display. Make exactly one change: {change} "
    "Keep everything else exactly as it is: the camera position, the crop, every other product and its "
    "position, the fixtures, the signs, the lighting and the shadows. The result must look like an ordinary, "
    "unedited photograph of the same display."
)


def faults_of(which: str) -> list[dict]:
    """The written-down faults of a set: docs/planted-faults.json."""
    return json.loads((ROOT / "docs" / "planted-faults.json").read_text())[which]


def faults_folder(which: str) -> Path:
    return RUNS / f"{which}-faults"


async def plant(which: str, only: list[str] | None) -> None:
    """Make the edited photos. One that exists is kept: delete it to make it again."""
    folder = faults_folder(which)
    folder.mkdir(parents=True, exist_ok=True)
    async with MeteredClient(f"planted faults: {which}") as client:

        async def one(fault: dict) -> None:
            path = photo_path(folder, fault["id"])
            if path.exists():
                return
            original = prepare_photo(BENCHMARK / fault["photo"], RUNS / which, fault["photo"])
            data, _, answer = await client.generate_image(
                model=IMAGE_MODEL, prompt=PLANT.format(change=fault["change"]), image_bytes=original
            )
            raw = path.with_suffix(".edit.png")
            raw.write_bytes(data)
            prepare_photo(raw, folder, fault["id"])
            print(f"  {fault['id']} {fault['photo']} ${answer.cost_usd:.3f}", flush=True)

        await asyncio.gather(*(one(f) for f in faults_of(which) if not only or f["id"] in only))
    print(f"spent so far ${spent():.2f}")


# --------------------------------------------------------------- judging ----

JUDGE_MODEL = "openai:gpt-6.3-astra"
LATER = False  # --later: judge through the cheaper background queue
SECTIONS = {
    "creative_vm": "Visual merchandising and styling",
    "retail_psychology": "Retail psychology",
    "commercial": "Commercial",
}
# Rule numbers and page references as they appear in running text. The judge must not be
# able to tell the versions apart by what they cite.
_SOURCES = re.compile(
    r"\b(?:VMLAB-)?(?:KB-[\dA-Z.]+(?: p\d+)?|VM-\d{3}(?:[-.][A-Z]?\d+(?:[.-]\d+)*)?(?: p\d+)?|[A-Z]{2,6}(?:-[A-Z]{2,4})*-\d{2,3})\b"
)


def anonymous(text: str | None) -> str:
    text = _SOURCES.sub("the guidance", text or "")
    return re.sub(r"(?:the guidance)(?:(?:,| and|/|;)\s*the guidance)+", "the guidance", text)


def numbered_points(r: dict) -> list[dict]:
    """Every action and finding of a review, numbered as the judges see them."""
    points = [{"n": n, "kind": "action", **a} for n, a in enumerate(r["actions"], 1)]
    for section in SECTIONS:
        for item in r["findings"].get(section, []):
            points.append({"n": len(points) + 1, "kind": "finding", "section": section, **item})
    return points


def as_judged(r: dict) -> str:
    """A review as plain text: no version, rule numbers, confidence or severity."""
    out = [f"Summary: {anonymous(r['summary'])}"]
    if r.get("uncertainty"):
        out.append(f"Limits of the photograph: {anonymous(r['uncertainty'])}")
    out.append("\nTop three actions")
    section = None
    for p in numbered_points(r):
        if p["kind"] == "action":
            out.append(f"{p['n']}. {anonymous(p['action'])}\n   {anonymous(p['rationale'])}")
            continue
        if p["section"] != section:
            section = p["section"]
            out.append(f"\n{SECTIONS[section]}")
        out.append(f"{p['n']}. {anonymous(p['observation'])}\n   Do: {anonymous(p['recommendation'])}\n"
                   f"   Why: {anonymous(p['reason'])}")
    return "\n".join(out)


def image_block(data: bytes) -> dict:
    return {"type": "image_url", "image_url": {
        "url": "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii")}}


async def ask(
    client: MeteredClient, path: Path, *, model: str, system: str, content: list[dict], schema: dict,
    name: str, max_tokens: int = 6000,
) -> dict:
    """One judge question, its answer kept in `path`. An unreadable answer is asked again."""
    if path.exists():
        return json.loads(path.read_text())
    client.store_every_prompt = False
    messages = [{"role": "system", "content": system}, {"role": "user", "content": content}]
    last: Exception | None = None
    for _ in range(3):
        if LATER:
            text = await client.complete_later(
                path.with_suffix(".sent"), model=model, messages=messages, json_schema=schema,
                schema_name=name, max_tokens=max_tokens,
            )
        else:
            answer = await client.complete(
                model=model, messages=messages, max_tokens=max_tokens, json_object=True,
                json_schema=schema, schema_name=name, reasoning={"effort": "low"}, timeout=180,
            )
            text = answer.text
        try:
            out = json.loads(text)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(out, indent=1))
            return out
        except Exception as exc:  # noqa: BLE001 - asked again, as the protocol says
            last = exc
    raise RuntimeError(f"no readable answer for {path.name}: {last}")


def _object(**fields) -> dict:
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


PAIR_SCHEMA = _object(
    winner={"type": "string", "enum": ["A", "B", "tie"]},
    difference={"type": "string", "enum": ["slight", "clear"]},
    why={"type": "string"},
)


async def compare(
    client: MeteredClient, folder: Path, name: str, first: str, second: str, model: str = JUDGE_MODEL
) -> dict:
    """Which review helps this shop more, with `first` shown as A."""
    stem = Path(name).stem
    a, b = (json.loads((folder / f"{stem}__{v}.json").read_text()) for v in (first, second))
    if not (a["ok"] and b["ok"]):  # a review that failed twice loses (protocol, Rules)
        return {"winner": "A" if a["ok"] else "B" if b["ok"] else "tie", "difference": "clear", "why": "failed"}
    return await ask(
        client, folder / "judge" / model.split(":")[1] / f"{stem}__{first}__{second}.json", model=model,
        system=prompt("pairwise"), schema=PAIR_SCHEMA, name="pairwise",
        content=[image_block(photo_path(folder, name).read_bytes()),
                 {"type": "text", "text": f"REVIEW A\n{as_judged(a)}\n\n\nREVIEW B\n{as_judged(b)}"}],
    )


FINDINGS_SCHEMA = _object(findings={"type": "array", "items": _object(
    n={"type": "integer"},
    visible={"type": "string", "enum": ["yes", "partly", "no"]},
    useful={"type": "string", "enum": ["yes", "no"]},
    source={"type": "string", "enum": ["yes", "no", "none"]},
    why={"type": "string"},
)})


async def source_texts(r: dict) -> dict[str, str]:
    """What each source a review cites says, from the passages or pages that review used."""
    cited = {i for items in r["findings"].values() for item in items for i in item["supporting_rule_ids"]}
    ids = list(dict.fromkeys(i for own in r["knowledge_ids"].values() for i in own))
    if not cited or not ids:
        return {}
    texts: dict[str, str] = {}
    if r["version"] == "today":
        async with service_session() as connection:
            chunks = await Retriever(connection).fetch(ids, None)
        for chunk in chunks:
            for label in cited & set(chunk.rule_ids):
                # The part of the passage around the rule, as one passage holds several.
                at = max(0, chunk.content.find(label) - 200)
                texts.setdefault(label, chunk.content[at : at + 1400])
        return texts
    cards = index()
    for card in (cards.cards[cards.row[i]] for i in ids if i in cards.row):
        for label in cited & set(card.cite_as or card.rule_ids):
            picture = f"\nIts picture shows: {card.picture}" if card.picture and r["version"] != "text" else ""
            texts.setdefault(label, card.content[:1400] + picture[:700])
    return texts


async def check_findings(client: MeteredClient, folder: Path, name: str, version: str, model: str) -> list[dict]:
    """Every finding held against the photo and its source (protocol, test 1)."""
    r = json.loads((folder / f"{Path(name).stem}__{version}.json").read_text())
    if not r["ok"]:
        return []
    items = [(section, item) for section in SECTIONS for item in r["findings"].get(section, [])]
    texts = await source_texts(r)
    if lost := {i for _, item in items for i in item["supporting_rule_ids"]} - set(texts):
        # The judge would be told that the finding has no source.
        print(f"  {name} {version}: no text found for {sorted(lost)}")
    lines = []
    for n, (_, item) in enumerate(items, 1):
        sources = [texts[i] for i in item["supporting_rule_ids"] if i in texts]
        lines.append(
            f"{n}. {anonymous(item['observation'])}\n   Do: {anonymous(item['recommendation'])}\n"
            f"   Why: {anonymous(item['reason'])}\n   Source: "
            + ("\n   and: ".join(" ".join(text.split()) for text in sources) or "none")
        )
    out = await ask(
        client, folder / "judge" / model.split(":")[1] / f"{Path(name).stem}__{version}__findings.json",
        model=model, system=prompt("findings"), schema=FINDINGS_SCHEMA, name="findings",
        content=[image_block(photo_path(folder, name).read_bytes()),
                 {"type": "text", "text": "THE FINDINGS\n" + "\n\n".join(lines)}],
    )
    marks = {mark["n"]: mark for mark in out["findings"]}
    return [
        {"photo": name, "version": version, "n": n, "section": section, "observation": item["observation"],
         "recommendation": item["recommendation"], "cites": item["supporting_rule_ids"],
         **{k: marks.get(n, {}).get(k) for k in ("visible", "useful", "source", "why")}}
        for n, (section, item) in enumerate(items, 1)
    ]


def grounded(mark: dict) -> bool:
    """Relevant and accurately grounded, as the protocol defines it."""
    return mark["visible"] == "yes" and mark["useful"] == "yes" and mark["source"] in ("yes", "none")


async def judge_findings(folder: Path, photos: list[str], versions: list[str], model: str) -> None:
    await open_pool()
    try:
        async with MeteredClient(f"judging: {folder.name}") as client:
            marks = await asyncio.gather(*(
                check_findings(client, folder, n, v, model) for v in versions for n in photos
            ))
    finally:
        await close_pool()
    for version in versions:
        own = [m for group in marks for m in group if m["version"] == version]
        if not own:
            continue
        print(f"{version}: {sum(map(grounded, own))}/{len(own)} relevant and grounded; "
              f"false {sum(m['visible'] == 'no' for m in own)}, partly {sum(m['visible'] == 'partly' for m in own)}, "
              f"not useful {sum(m['useful'] == 'no' for m in own)}, source does not support "
              f"{sum(m['source'] == 'no' for m in own)} of {sum(m['source'] != 'none' for m in own)}")
        for m in own:
            if not grounded(m):
                print(f"   {m['photo']} {m['n']} {m['visible']}/{m['useful']}/{m['source']} {m['cites']} "
                      f"{m['observation'][:110]} || {m['why']}")
    print(f"spent so far ${spent():.2f}")


async def pair_results(
    client: MeteredClient, folder: Path, photos: list[str], rival: str, model: str, ours: str = "multimodal"
) -> dict[str, dict]:
    """Multimodal against one rival on every photo: in both orders, or once each, with the
    place alternating, against Text only (protocol, test 1)."""
    gate = asyncio.Semaphore(40 if LATER else 10)

    async def one(name: str, first: str, second: str) -> dict:
        async with gate:
            return {"first": first, **await compare(client, folder, name, first, second, model)}

    async def photo(number: int, name: str) -> dict:
        orders = [(ours, rival), (rival, ours)]
        if rival == "text":
            orders = [orders[number % 2]]
        answers = await asyncio.gather(*(one(name, *order) for order in orders))
        votes = [
            "unclear" if a["winner"] == "tie"
            else "won" if (a["winner"] == "A") == (a["first"] == ours) else "lost"
            for a in answers
        ]
        return {"result": votes[0] if len(set(votes)) == 1 else "unclear", "votes": votes,
                "difference": [a["difference"] for a in answers], "why": [a["why"] for a in answers]}

    results = await asyncio.gather(*(photo(n, name) for n, name in enumerate(photos)))
    return dict(zip(photos, results, strict=True))


def tally(results: dict[str, dict]) -> dict[str, int]:
    return {k: sum(r["result"] == k for r in results.values()) for k in ("won", "unclear", "lost")}


async def judge_pairs(folder: Path, photos: list[str], rivals: list[str], model: str) -> None:
    async with MeteredClient(f"judging: {folder.name}") as client:
        everything = await asyncio.gather(*(pair_results(client, folder, photos, r, model) for r in rivals))
    for rival, results in zip(rivals, everything, strict=True):
        print(f"multimodal against {rival}: {tally(results)}")
        for name, r in results.items():
            print(f"  {name:10} {r['result']:8} {r['votes']} {r['difference']} {' || '.join(r['why'])}")
    print(f"spent so far ${spent():.2f}")


# ------------------------------------------- test 2: were the faults caught ----

CAUGHT_SCHEMA = _object(caught={"type": "boolean"}, n={"type": "integer"}, why={"type": "string"})


async def fault_results(
    client: MeteredClient, which: str, versions: list[str], model: str, only: list[str] | None = None
) -> list[dict]:
    """Every planted fault and version: caught, and not already reported without the fault."""
    folder, untouched = faults_folder(which), RUNS / which

    async def ask_about(fault: dict, place: Path, stem: str, version: str) -> dict:
        r = json.loads((place / f"{stem}__{version}.json").read_text())
        if not r["ok"]:
            return {"caught": False, "n": 0, "why": "the review failed"}
        return await ask(
            client, place / "judge" / model.split(":")[1] / f"{stem}__{version}__{fault['id']}.json",
            model=model, system=prompt("planted"), schema=CAUGHT_SCHEMA, name="planted",
            content=[{"type": "text", "text": f"THE FAULT\n{fault['fault']}\n\nTHE REVIEW\n{as_judged(r)}"}],
        )

    async def one(fault: dict, version: str) -> dict:
        answer = await ask_about(fault, folder, fault["id"], version)
        before = None
        stem = Path(fault["photo"]).stem
        if answer["caught"] and (untouched / f"{stem}__{version}.json").exists():
            before = await ask_about(fault, untouched, stem, version)
        return {"id": fault["id"], "standard": fault["standard"], "version": version, **answer,
                "before": before, "counts": answer["caught"] and not (before and before["caught"])}

    return await asyncio.gather(*(
        one(f, v) for f in faults_of(which) if not only or f["id"] in only for v in versions
    ))


async def score_faults(which: str, versions: list[str], model: str, only: list[str] | None) -> None:
    async with MeteredClient(f"judging: {which}-faults") as client:
        results = await fault_results(client, which, versions, model, only)
    for version in versions:
        own = [r for r in results if r["version"] == version]
        print(f"{version}: {sum(r['counts'] for r in own)} of {len(own)} caught")
    for r in sorted(results, key=lambda r: r["id"]):
        note = " (but also reported on the untouched photo)" if r["caught"] and not r["counts"] else ""
        print(f"  {r['id']} {r['version']:11} {'caught' if r['caught'] else 'missed'}{note} [{r['n']}] {r['why']}")
    print(f"spent so far ${spent():.2f}")


# ------------------------------------------------- test 3: the right page found ----

SEED = 20261219
FIND = RUNS / "find"
WRITER_MODEL = "openai:gpt-6.2-sol"  # the index's picture descriptions are by another model
SEARCHES = ("today", "embeddings", "bm25", "merged", "reranked")
QUESTION_SCHEMA = _object(
    question={"type": "string"}, answer={"type": "string"}, text_alone_is_enough={"type": "boolean"},
)
FIND_SYSTEM = """You get a question from a shop, then numbered pages from a library of merchandising standards, most with their picture.

pages: the numbers of the pages that answer the question, best first, at most five. Judge by the principle and by what the pictures show, not by shared words."""
RANK_SCHEMA = _object(pages={"type": "array", "items": {"type": "integer"}})


def _runs(text: str, length: int) -> set[tuple[str, ...]]:
    words = re.findall(r"[a-z0-9']+", text.lower())
    return {tuple(words[n : n + length]) for n in range(len(words) - length + 1)}


async def write_questions(
    folder: Path = FIND, seed: int = SEED, skip: frozenset[str] = frozenset(), purpose: str = "test 3: questions",
    kinds: tuple[str, ...] = (*["picture", "text"] * 30, *["practice picture", "practice text"] * 7, "practice text"),
) -> None:
    """60 questions and 15 for practice, each from a page drawn at random (protocol, test 3)."""
    import random

    cards = index()
    pages = [card for card in cards.cards if card.kind == "page"]
    random.Random(seed).shuffle(pages)
    pages = [page for page in pages if page.id not in skip]

    async def one(slot: int, kind: str) -> dict | None:
        wants_picture = "picture" in kind
        # A slot has its own pages to fall back on, so no page is ever used twice.
        for page in pages[slot :: len(kinds)]:
            if wants_picture and not page.image_path:
                continue
            answer = await ask(
                client, folder / "questions" / f"{slot:02d}_{page.id}.json", model=WRITER_MODEL,
                system=prompt("question"), schema=QUESTION_SCHEMA, name="question",
                content=[
                    {"type": "text", "text": f"Kind: {'picture' if wants_picture else 'text'}\n\n"
                                             f"THE PAGE'S TEXT\n{page.content}"},
                    *([image_block(await _page_file(page.image_path))] if page.image_path else []),
                ],
            )
            question = answer["question"]
            fits = answer["text_alone_is_enough"] != wants_picture
            copied = _runs(question, 5) & _runs(f"{page.heading} {page.content}", 5)
            if fits and not copied and not re.search(r"VM-\d", question) and len(question.split()) <= 34:
                return {"slot": slot, "kind": kind, "page": page.id, "source": page.cite_as[0],
                        "document": page.document_id, "question": question, "answer": answer["answer"]}
        return None

    async with MeteredClient(purpose) as client:
        questions = await asyncio.gather(*(one(n, kind) for n, kind in enumerate(kinds)))
    missing = [n for n, q in enumerate(questions) if q is None]
    (folder / "questions.json").write_text(json.dumps([q for q in questions if q], indent=1, ensure_ascii=False))
    print(f"{len(kinds) - len(missing)} questions written, slots without one: {missing or 'none'}; "
          f"spent so far ${spent():.2f}")


def is_right(card: Card, right: Card) -> bool:
    """The page the question was written from, or one with the same rule number."""
    return card.id == right.id or bool(set(card.rule_ids) & set(right.rule_ids))


async def rerank_pages(
    client: MeteredClient, path: Path, question: str, cards: KnowledgeIndex, rows: list[int], images: PageImages
) -> list[int]:
    """The candidate pages `rows`, best first, as the reranking model puts them."""
    candidates = [cards.cards[row] for row in rows]
    await images.load(card.image_path for card in candidates)
    order = await ask(
        client, path, system=FIND_SYSTEM, model=get_settings().knowledge_rerank_model,
        schema=RANK_SCHEMA, name="pages",
        content=[{"type": "text", "text": f"THE QUESTION\n{question}\n\nTHE PAGES"},
                 *candidate_blocks(list(enumerate(candidates, 1)), images, pictures=True, notes_chars=700)],
    )
    best = list(dict.fromkeys(n for n in order["pages"] if 1 <= n <= len(rows)))
    return [rows[n - 1] for n in [*best, *(n for n in range(1, len(rows) + 1) if n not in best)]]


async def find_results(practice: bool) -> list[dict]:
    """Each question through the five searches: the place of the right page, 0 if not in the top five."""
    questions = [q for q in json.loads((FIND / "questions.json").read_text())
                 if q["kind"].startswith("practice") == practice]
    settings, cards = get_settings(), index()
    images = PageImages(_page_file)
    await open_pool()
    try:
        async with MeteredClient("test 3: search") as client:
            texts = [q["question"] for q in questions]
            new = [np.asarray(v, dtype=np.float32)
                   for v in await client.embed(texts, model=settings.knowledge_embedding_model)]
            old = await client.embed(texts)
            gate = asyncio.Semaphore(8)
            asking = asyncio.Semaphore(60 if LATER else 8)

            async def one(number: int) -> dict:
                q, question = questions[number], texts[number]
                right = cards.cards[cards.row[q["page"]]]

                def rank(**which) -> list[int]:
                    return cards.rank([question], [new[number]], within=cards.is_page, **which)

                ranked = {"embeddings": rank(words=False), "bm25": rank(meaning=False), "merged": rank()}
                async with asking:
                    ranked["reranked"] = await rerank_pages(
                        client, FIND / "reranked" / f"{q['slot']:02d}.json", question, cards,
                        ranked["merged"][:12], images)
                places = {
                    name: next((n for n, row in enumerate(rows[:5], 1) if is_right(cards.cards[row], right)), 0)
                    for name, rows in ranked.items()
                }

                # Today's passages cut pages up, so its top five together only have to hold
                # half of the page's text, in any one of the three agents' searches.
                wanted, today = _runs(right.content, 4), 0
                for domain in SECTIONS:
                    async with gate:
                        chunks = (await PerQueryRetriever(tenant_id=None).search(
                            domain=domain, embedding=old[number], top_k=settings.retrieval_top_k,
                            research_quota=settings.retrieval_research_quota,
                        ))[:5]
                    held: set = set()
                    for place, chunk in enumerate(chunks, 1):
                        held |= _runs(chunk.content, 4) & wanted
                        same_rule = bool(set(chunk.rule_ids) & set(right.rule_ids))
                        if same_rule or (wanted and len(held) >= len(wanted) / 2):
                            today = min(today or 9, place)
                            break
                return {**q, "places": {"today": today, **places}}

            return await asyncio.gather(*(one(n) for n in range(len(questions))))
    finally:
        await close_pool()


async def find_pages(practice: bool) -> None:
    results = await find_results(practice)
    name = "practice" if practice else "results"
    (FIND / f"{name}.json").write_text(json.dumps(results, indent=1, ensure_ascii=False))
    for kind in ("picture", "text", ""):
        own = [r for r in results if kind in r["kind"]]
        print(f"{kind or 'all':8} {len(own):3} " + "  ".join(
            f"{s} {sum(r['places'][s] > 0 for r in own)}" for s in SEARCHES))
    for r in results:
        if not r["places"]["reranked"]:
            print(f"  missed [{r['kind']}] {r['source']}: {r['question']} {r['places']}")
    print(f"spent so far ${spent():.2f}")


# ------------------------------------------------ test 4: reading his standards ----

STANDARDS = RUNS / "standards"
VM001 = "new-docs-for-rag/VM_Lab_VM-001_Illustrated_Standards_v2.1.pdf"
# Every sector's five pictures have the same five widths in the PDF, under the captions
# A to E, so the width says which is which. Two sectors have no "alternative".
LABELS = {259: "correct", 223: "partial", 236: "incorrect", 207: "alternative", 230: "uncertain"}
FACING = "which way the products face the shopper: front, back or side, one unit turned, or another way on purpose"
CLASSIFY_SCHEMA = _object(group={"type": "string", "enum": list(LABELS.values())}, saw={"type": "string"})


def standards_pictures() -> list[dict]:
    """The 53 labelled pictures of VM-001 pages 8 to 29, two pages to a sector."""
    import subprocess

    out = []
    folder = STANDARDS / "pictures"
    folder.mkdir(parents=True, exist_ok=True)
    for page in range(8, 30):
        prefix = folder / f"p{page:02d}"
        if not list(folder.glob(f"{prefix.name}-*")):
            subprocess.run(["pdfimages", "-j", "-f", str(page), "-l", str(page),
                            str(ROOT.parent / VM001), str(prefix)], check=True)
        for path in sorted(folder.glob(f"{prefix.name}-*.jpg")):
            with Image.open(path) as picture:
                width = picture.width
            if width in LABELS:
                sector = (page - 8) // 2 + 1
                out.append({"id": f"S{sector:02d}-{LABELS[width]}", "sector": sector, "path": path,
                            "pages": (6 + 2 * sector, 7 + 2 * sector), "label": LABELS[width]})
    return out


def _larger(path: Path) -> bytes:
    """Three times the size: the pictures are about 230 by 110 pixels in the PDF."""
    import io

    with Image.open(path) as picture:
        big = picture.convert("RGB").resize((picture.width * 3, picture.height * 3), Image.LANCZOS)
    buffer = io.BytesIO()
    big.save(buffer, "JPEG", quality=92)
    return buffer.getvalue()


async def standards_results() -> list[dict]:
    """Each picture sorted by the three new versions, its own sector hidden from the index."""
    settings, cards = get_settings(), index()
    pictures = standards_pictures()
    bases = {"text": knowledge(False), "multimodal": knowledge(True)}
    gate = asyncio.Semaphore(60 if LATER else 8)

    async with MeteredClient("test 4: standards") as client:

        async def one(picture: dict) -> dict:
            photo = image_block(_larger(picture["path"]))
            async with gate:  # in the background queue everything is sent at once
                # The live search's own questions. Its other look, for what is out of place,
                # is left out: these are small pictures, and one fixed line asks that here.
                wanted = LookUp(**await ask(
                    client, STANDARDS / "look-ups" / f"{picture['id']}.json",
                    model=settings.knowledge_question_model, system=QUESTIONS_PROMPT, content=[photo],
                    schema=strict_schema(_Questions.model_json_schema()), name="questions",
                ))
                queries, weights = build_queries(wanted)
                # What this test asks, for every picture alike, beside what the photo shows.
                queries, weights = [FACING, *queries], [2.0, *weights]
                vectors = [np.asarray(v, dtype=np.float32)
                           for v in await client.embed(queries, model=settings.knowledge_embedding_model)]
                hidden = {cards.row[c.id] for c in cards.cards
                          if c.document_id == "VMLAB-VM-001" and c.page in picture["pages"]}
                within = cards.is_page.copy()
                within[list(hidden)] = False
                out = {k: v for k, v in picture.items() if k != "path"}
                for version in ("none", "text", "multimodal"):
                    content = [{"type": "text", "text": "THE PHOTOGRAPH"}, photo]
                    if base := bases.get(version):
                        rows = cards.rank(queries, vectors, within=within, weights=weights,
                                          pictures=version == "multimodal")[:4]
                        found_pages = [cards.cards[row] for row in rows]
                        await base.images.load(c.image_path for c in found_pages)
                        out[f"{version}_pages"] = [c.cite_as[0] for c in found_pages]
                        content += team.page_blocks([base.chunk(c) for c in found_pages])
                    answer = await ask(
                        client, STANDARDS / version / f"{picture['id']}.json", content=content,
                        model=settings.reasoning_model, system=prompt("classify"),
                        schema=CLASSIFY_SCHEMA, name="group",
                    )
                    out[version] = answer["group"]
                return out

        return await asyncio.gather(*(one(p) for p in pictures))


async def read_standards() -> None:
    results = await standards_results()
    (STANDARDS / "results.json").write_text(json.dumps(results, indent=1))
    for version in ("none", "text", "multimodal"):
        right = [r for r in results if r[version] == r["label"]]
        per_label = {label: f"{sum(r['label'] == label for r in right)}/{sum(r['label'] == label for r in results)}"
                     for label in LABELS.values()}
        print(f"{version:11} {len(right)} of {len(results)} right  {per_label}")
    print(f"spent so far ${spent():.2f}")


# ------------------------------------------------------------- everything together ----

# How a recommendation opens that sends somebody to find something out.
CHECK_FIRST = re.compile(
    r"^(check|confirm|verify|ask|test|observe|find out|review|before changing|from the entrance, test|"
    r"if the campaign|have [^,.]*?\b(test|check|confirm|verify|walk|run|trial)\b)", re.I
)


def _mean(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def about_reviews(folder: Path, photos: list[str], version: str) -> dict:
    """Time, cost, advice and sources of one version's reviews of a set of photos."""
    reviews = [json.loads((folder / f"{Path(n).stem}__{version}.json").read_text()) for n in photos]
    good = [r for r in reviews if r["ok"]]
    items = [item for r in good for section in SECTIONS for item in r["findings"].get(section, [])]
    cited = [label for item in items for label in item["supporting_rule_ids"]]
    pages = [p for r in good for p in r["pages"]]
    with_picture = {c.id for c in index().cards if c.kind == "page" and c.image_path}
    shown = [len({i for ids in r["knowledge_ids"].values() for i in ids} & with_picture) for r in good]
    return {
        "reviews": len(reviews), "failed": len(reviews) - len(good),
        "second_tries": [r["photo"] for r in reviews if r["attempt"] > 1],
        "notes": {r["photo"]: r["errors"] for r in good if r["errors"]},
        "seconds": {r["photo"]: r["seconds"] for r in good}, "mean_seconds": _mean([r["seconds"] for r in good]),
        "cost": {r["photo"]: r["cost_usd"] for r in good}, "mean_cost": _mean([r["cost_usd"] for r in good]),
        "steps": {k: round(_mean([r["timings_ms"].get(k, 0) for r in good]) / 1000, 1)
                  for k in (good[0]["timings_ms"] if good else {})},
        "findings": len(items), "with_source": sum(bool(i["supporting_rule_ids"]) for i in items),
        "check_first": sum(bool(CHECK_FIRST.match(i["recommendation"].strip())) for i in items),
        "cited": {k: sum(label.startswith(k) for label in cited)
                  for k in ("VM-001", "VM-002", "VM-003", "VM-004", "VM-005")} | {"all": len(cited)},
        "pages": len(pages), "pictures_shown": shown, "mean_pictures": _mean(shown),
        "corrections": {v: sum(c["verdict"] == v for r in good for c in r["corrections"])
                        for v in ("wrong", "trivial", "fix")},
    }


async def report() -> None:
    """Gather every result there is. Judge answers are read back; a missing one is asked for."""
    folder, out = RUNS / "final", {}
    await open_pool()
    try:
        async with MeteredClient("judging: report") as client:
            out["pairs"] = {}
            for rival in ("today", "none"):
                results = await pair_results(client, folder, FINAL, rival, JUDGE_MODEL)
                out["pairs"][rival] = {"tally": tally(results), "photos": results}
            out["findings"] = {}
            for version in ("multimodal", "today", "none"):
                judged = folder / "judge" / JUDGE_MODEL.split(":")[1]
                if not all((judged / f"{Path(n).stem}__{version}__findings.json").exists() for n in FINAL):
                    continue
                marks = [m for n in FINAL for m in await check_findings(client, folder, n, version, JUDGE_MODEL)]
                out["findings"][version] = {
                    "all": len(marks), "grounded": sum(map(grounded, marks)),
                    "false": sum(m["visible"] == "no" for m in marks),
                    "partly": sum(m["visible"] == "partly" for m in marks),
                    "not_useful": sum(m["useful"] == "no" for m in marks),
                    "sources_given": sum(m["source"] != "none" for m in marks),
                    "source_wrong": sum(m["source"] == "no" for m in marks), "marks": marks,
                }
            if faults_folder("final").joinpath("judge").exists():
                out["faults"] = await fault_results(client, "final", ["today", "none", "multimodal"], JUDGE_MODEL)
    finally:
        await close_pool()
    out["reviews"] = {v: about_reviews(folder, FINAL, v) for v in ("multimodal", "today", "none")}
    ids = [f["id"] for f in faults_of("final")]
    if (faults_folder("final") / f"{ids[-1]}__multimodal.json").exists():
        out["fault_reviews"] = {v: about_reviews(faults_folder("final"), ids, v)
                                for v in ("multimodal", "today", "none")}
    for name, path in (("find", FIND / "results.json"), ("standards", STANDARDS / "results.json")):
        if path.exists():
            out[name] = json.loads(path.read_text())
    out["spent"] = spent()
    (RUNS / "report.json").write_text(json.dumps(out, indent=1, ensure_ascii=False))
    print(json.dumps({k: {a: b for a, b in v.items() if a in ("tally",)} for k, v in out["pairs"].items()}))
    for v, r in out["reviews"].items():
        print(f"{v:11} {r['mean_seconds']:.1f}s ${r['mean_cost']:.4f} findings {r['findings']} with a source "
              f"{r['with_source']} check first {r['check_first']} failed {r['failed']} cites {r['cited']}")
    print(f"written to {RUNS / 'report.json'}")


def show(folder: Path, name: str, version: str) -> None:
    """One review as plain text, to read beside the photo."""
    r = json.loads((folder / f"{Path(name).stem}__{version}.json").read_text())
    print(f"===== {name} {version} {r.get('seconds')}s ${r.get('cost_usd')}")
    if not r["ok"]:
        print(r["error"], r.get("trace"))
        return
    print("SUMMARY", r["summary"], "\nNOTE", r["uncertainty"])
    for a in r["actions"]:
        print(f"ACTION {a['rank']}. {a['action']}\n   {a['rationale']} {a['supporting_rule_ids']}")
    for p, items in r["findings"].items():
        print("##", p)
        for i in items:
            print(f" - SEE {i['observation']}\n   DO  {i['recommendation']}\n   WHY {i['reason']} "
                  f"[{i['severity']} {i['confidence']}] {i['supporting_rule_ids']}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("step")
    parser.add_argument("action", nargs="*")
    parser.add_argument("--set", default="tuning", help="tuning, final, or a folder name for a trial")
    parser.add_argument("--photos", nargs="*", help="default: every photo of the set")
    parser.add_argument("--versions", nargs="*", default=list(VERSIONS))
    parser.add_argument("--at-once", type=int, default=3)
    parser.add_argument("--judge", default=JUDGE_MODEL)
    parser.add_argument("--later", action="store_true", help="judge through the cheaper background queue")
    args = parser.parse_args()
    global LATER
    LATER = args.later
    folder = RUNS / args.set
    photos = args.photos or (FINAL if args.set == "final" else TUNING)
    if args.set != "final" and set(photos) & set(FINAL):
        raise SystemExit("those photos are kept aside for the final test")

    if args.step == "review":
        asyncio.run(run_reviews(folder, photos, args.versions, args.at_once))
    elif args.step == "plant":
        asyncio.run(plant(args.set, args.photos))
    elif args.step == "findings":
        asyncio.run(judge_findings(folder, photos, args.versions, args.judge))
    elif args.step == "pairs":
        rivals = [v for v in args.versions if v != "multimodal"]
        asyncio.run(judge_pairs(folder, photos, rivals, args.judge))
    elif args.step == "faults":
        asyncio.run(score_faults(args.set, [v for v in args.versions if v != "text"], args.judge, args.photos))
    elif args.step == "find" and args.action == ["write"]:
        asyncio.run(write_questions())
    elif args.step == "find":
        asyncio.run(find_pages(practice=args.action == ["practice"]))
    elif args.step == "standards":
        asyncio.run(read_standards())
    elif args.step == "report":
        asyncio.run(report())
    elif args.step == "show":
        for name in photos:
            for version in args.versions:
                show(folder, name, version)
    else:
        sys.exit(f"unknown step {args.step}")


if __name__ == "__main__":
    main()
