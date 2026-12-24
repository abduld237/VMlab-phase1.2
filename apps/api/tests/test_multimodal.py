"""The multimodal knowledge base: the search, the reranking, and whole reviews on it.

A small library and a stand-in for the models: no key, no database. What is tested is
what must not break unnoticed: the page pictures really reach the planner and the
agents, a version without pictures never sends one, another workspace's pages stay out,
and a review still finishes when any part of the search fails.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import sys
from dataclasses import replace

import numpy as np
import pytest
from PIL import Image

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

from test_pipeline import EVIDENCE, SYNTHESIS, StubClient  # noqa: E402

from vmlab.config import get_settings  # noqa: E402
from vmlab.graph.nodes import team  # noqa: E402
from vmlab.graph.nodes.reasoning import _add_forgotten, _after_check  # noqa: E402
from vmlab.graph.pipeline import run_analysis  # noqa: E402
from vmlab.graph.schemas import (  # noqa: E402
    CheckedPoint,
    Perspective,
    SourcedPoint,
    SpecialistFinding,
    SpecialistItem,
)
from vmlab.models.openrouter import Completion, OpenRouterError  # noqa: E402
from vmlab.retrieval import multimodal as mm  # noqa: E402
from vmlab.retrieval.bm25 import BM25, tokenise  # noqa: E402
from vmlab.retrieval.retriever import FAULT, RetrievedChunk  # noqa: E402

TENANT = "11111111-1111-1111-1111-111111111111"


def jpeg(colour: str, size: tuple[int, int] = (40, 30)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, colour).save(buffer, "JPEG")
    return buffer.getvalue()


PHOTO = jpeg("white", (60, 40))


def card(id: str, **kwargs) -> mm.Card:
    values = {
        "document_id": "VMLAB-VM-001", "title": "Product facing", "heading": "", "kind": "page",
        "page": 1, "agents": ["creative_vm", "retail_psychology"], "sector": "any",
        "authority": "canonical", "rule_ids": [], "cite_as": [], "content": "",
    }
    return mm.Card(id=id, **{**values, **kwargs})


# Directions in a space of four: facing, gaps, price, colour.
LIBRARY = [
    (card("facing", heading="Turn every box to the front", content="Boxes show their front.",
          cite_as=["VM-001-04"], rule_ids=["VM-001-04"], picture="A row of cartons, one turned side-on.",
          image_path="VM-001/p004.jpg"), [1, 0, 0, 0], [0.9, 0.1, 0, 0]),
    (card("gaps", document_id="VMLAB-VM-002", heading="Close the gaps in a row", cite_as=["VM-002 p32"],
          content="Pull stock forward and close the gaps.", picture="A shelf with bottles missing.",
          image_path="VM-002/p032.jpg"), [0, 1, 0, 0], [0, 1, 0, 0]),
    (card("colour", document_id="VMLAB-VM-004", heading="Keep a colour block whole",
          cite_as=["VM-004.20"], content="One odd colour breaks the block."), [0, 0, 0, 1], None),
    (card("private", document_id="BRAND-1", heading="Close the gaps the Acme way", tenant_id=TENANT,
          cite_as=["ACME-1"], content="Pull stock forward and close the gaps."), [0, 1, 0, 0], None),
    (card("prices", document_id="VMLAB-KB-15", kind="passage", agents=["commercial"], page=None,
          content="A price ticket belongs beside the product.", rule_ids=["PAC-004"],
          cite_as=["PAC-004"]), [0, 0, 1, 0], None),
    (card("study", document_id="BOOK-3", kind="passage", agents=["retail_psychology"], page=7,
          authority="illustrative", content="Shoppers notice gaps at eye level first."),
     [0, 0.9, 0.1, 0], None),
]


# Finder notes: card, notes or question, text, direction.
NOTES = [
    ("facing", "notes", "A lone box shows its side panel.", [0.6, 0, 0, 0.8]),
    ("facing", "question", "Why is one carton sideways?", [0.8, 0, 0.6, 0]),
    ("gaps", "question", "What fills an empty slot?", [0, 0.8, 0.6, 0]),
    ("private", "question", "How does Acme fill an empty slot?", [0, 0.6, 0.8, 0]),
]


def library(*, pictures: bool = True, fetch=None, notes: bool = False) -> mm.KnowledgeBase:
    cards = [replace(entry[0], asks=[]) for entry in LIBRARY]
    rows = [row for row, entry in enumerate(LIBRARY) if entry[2] is not None]
    further = []
    if notes:
        place = {card.id: row for row, card in enumerate(cards)}
        for id, kind, text, _ in NOTES:
            if kind == "notes":
                cards[place[id]].notes = text
            else:
                cards[place[id]].asks.append(text)
        further = [np.array([n[3] for n in NOTES], dtype=np.float32), np.array([place[n[0]] for n in NOTES])]
    index = mm.KnowledgeIndex(
        cards, np.array([entry[1] for entry in LIBRARY], dtype=np.float32),
        np.array([LIBRARY[row][2] for row in rows], dtype=np.float32), np.array(rows), *further,
    )

    async def default(path: str) -> bytes:
        return jpeg("navy" if "001" in path else "green")

    return mm.KnowledgeBase(index, mm.PageImages(fetch or default), pictures=pictures)


class ModelStub(StubClient):
    """Answers every call of a multimodal review, and keeps what each was sent."""

    def __init__(
        self, *, broken: tuple[str, ...] = (), checked: list[dict] | None = None,
        faults: list[int] | None = None, about: list[int] | None = None,
        bare: tuple[str, ...] = (), backing: int = 1,
    ):
        super().__init__()
        self.broken = broken
        self.checked = checked or []
        # What the planner confirms, and the objects its first issue is about.
        self.faults, self.about = faults or [], about or []
        # Issues the planner gives no page, and the page chosen when one is looked up later.
        self.bare, self.backing = bare, backing
        self.asked: list[tuple[str, list[dict]]] = []
        self.picks = 1  # the page it chooses from the list of contents
        self.store_every_prompt = True

    def sent(self, step: str) -> list[dict]:
        """What the first call of this step was sent."""
        return next(messages for name, messages in self.asked if name == step)

    async def embed(self, texts, **kwargs):
        self.embed_calls += 1
        if "embed" in self.broken:
            raise OpenRouterError("stubbed: no embeddings")
        if str(kwargs.get("model", "")).startswith("openai:"):
            axes = ("side-on", "gap", "price", "colour")
            return [[1.0 if axis in text else 0.01 for axis in axes] for text in texts]
        return [[0.0] * 1024 for _ in texts]

    async def complete(self, *, model, messages, **kwargs):
        name = kwargs.get("schema_name")
        text = text_of(messages)
        step = name
        if name == "teamanswer":
            step = "planner" if "YOUR TASK: PLAN THE REVIEW" in text else "specialist"
        if name in ("checkedsynthesis", "sourcedsynthesis"):
            step = "closing"
        self.asked.append((step, messages))
        if step in self.broken:
            raise OpenRouterError(f"stubbed failure: {step}")
        empty = {"faults": [], "first_look": [], "checks": [], "strength": "", "issues": [], "items": []}
        if name == "sweep":
            answer = {"found": ["One box on the second shelf is turned side-on.", "A gap in the top row."]}
        elif name == "questions":
            answer = {"display": "A shelf of boxes", "questions": [
                "one box turned side-on", "gap in a row of bottles", "price tickets on a shelf",
                "one odd colour in a block",
            ]}
        elif name == "matches":
            numbers = [int(part[1:part.index("]")]) for part in candidates(messages)]
            answer = {"matches": [
                {"n": n, "fit": "fault", "where": f"place {n}", "weight": 2} for n in numbers
            ] + [{"n": 99, "fit": "fault", "where": "a page that was never shown", "weight": 3}]}
        elif name == "passages":
            answer = {"passages": [
                {"n": int(part[1:part.index("]")]), "reviewer": "commercial"} for part in candidates(messages)
            ]}
        elif name == "contents":
            # Every line breaks the rule on the first page of the contents, and one that is not there.
            lines = text.split("THE DISPLAY\n")[1].splitlines()
            answer = {"lines": [{"line": n, "pages": [self.picks, 99]} for n in range(1, len(lines) + 1)]}
        elif name == "objectlist":
            answer = {"objects": []}
        elif step == "planner":
            answer = {**empty, "strength": "A clear colour story.", "faults": self.faults,
                      "checks": [{"page": 1, "seen": "second shelf"}],
                      "issues": [{"issue": f"{p.value} issue {n}", "owner": p.value, "lines": [],
                                  "objects": [] if n else self.about,
                                  "pages": [] if f"{p.value} issue {n}" in self.bare else [1]}
                                 for p in Perspective for n in range(4)]}
        elif step == "specialist":
            answer = {**empty, "items": [
                {"observation": f"observation {n}", "recommendation": f"Turn box {n}", "reason": "so it is seen",
                 "confidence": 0.9, "severity": "medium", "supporting_rule_ids": ["VM-001-04", "MADE-UP"]}
                for n in range(3)
            ]}
        elif name == "backing":
            if "slow" in self.broken:
                await asyncio.sleep(5)
            answer = {"page": self.backing, "why": "the same problem"}
        elif step == "closing":
            answer = {**SYNTHESIS, "uncertainty_note": "", "checked": self.checked}
        elif name in ("visualevidence", "duplicates"):
            return await super().complete(model=model, messages=messages, **kwargs)
        else:
            return await super().complete(model=model, messages=messages, **kwargs)
        return Completion(text=json.dumps(answer), model="stub", provider="stub", prompt_tokens=10,
                          completion_tokens=5, cost_usd=0.001)


def parts(messages: list[dict]) -> list[dict]:
    out: list[dict] = []
    for message in messages:
        body = message["content"]
        out += [{"type": "text", "text": body}] if isinstance(body, str) else body
    return out


def text_of(messages: list[dict]) -> str:
    return "\n".join(part["text"] for part in parts(messages) if part["type"] == "text")


def pictures_in(messages: list[dict]) -> int:
    return sum(part["type"] == "image_url" for part in parts(messages))


def candidates(messages: list[dict]) -> list[str]:
    return [p["text"] for p in parts(messages) if p["type"] == "text" and p["text"].startswith("[")]


async def review(client: ModelStub, knowledge, **kwargs):
    return await run_analysis(
        client=client, retriever=kwargs.pop("retriever", None), tenant_id=None,
        image_bytes=kwargs.pop("image_bytes", PHOTO), knowledge=knowledge, **kwargs,
    )


# ------------------------------------------------------- keyword search ----


def test_a_rule_number_stays_one_word():
    assert tokenise("See VM-003.04 and PCE-014.")[:2] == ["vm-003.04", "pce-014"]
    assert "3" not in tokenise("VM-003.04")


def test_shelf_shelves_and_shelving_meet():
    assert len({tokenise(word)[0] for word in ("shelf", "shelves", "shelving")}) == 1
    assert tokenise("grey colours") == tokenise("gray color")


def test_bm25_scores_as_the_formula_says():
    index = BM25([["gap", "row"], ["gap"], ["price"]])
    scores = index.scores(["gap"])
    # idf = ln(1 + (3 - 2 + .5) / (2 + .5)); the shorter document scores higher.
    idf = float(np.log(1 + 1.5 / 2.5))
    average = 4 / 3
    for row, length in ((0, 2), (1, 1)):
        expected = idf * 2.3 / (1 + 1.3 * (0.25 + 0.75 * length / average))
        assert scores[row] == pytest.approx(expected, rel=1e-5)
    assert scores[1] > scores[0] > scores[2] == 0


def test_an_exact_rule_number_is_found_by_words():
    index = mm.KnowledgeIndex(
        [card("a", rule_ids=["VM-004.20"], content="colour"), card("b", content="colour")],
        np.eye(2, 4, dtype=np.float32), np.zeros((0, 4), dtype=np.float32), np.array([], dtype=int),
    )
    assert index.rank(["VM-004.20"], None, within=np.ones(2, dtype=bool)) == [0]


# -------------------------------------------------------------- merging ----


def test_ranks_are_merged_by_place_and_by_weight():
    first, second = np.array([2, 0]), np.array([0, 1])
    scores = mm.fuse([(first, 1.0), (second, 1.0)], 3)
    assert scores[0] == pytest.approx(1 / 62 + 1 / 61)  # in both lists, so it wins
    assert scores[2] == pytest.approx(1 / 61)
    assert int(np.argmax(scores)) == 0
    # Two lists with nothing in common: the one that counts more decides.
    apart = mm.fuse([(np.array([2]), 2.0), (np.array([1]), 1.0)], 3)
    assert apart[2] == pytest.approx(2 * apart[1]) and apart[0] == 0


def test_a_page_is_found_by_its_picture_alone():
    index = library().index
    pages = index.is_page
    picture_only = np.array([0.9, 0.1, 0, 0], dtype=np.float32)
    assert index.by_meaning(picture_only)[0] > index.by_meaning(picture_only, pictures=False)[0]
    # "cartons" is only in the description of the picture.
    assert index.rank(["cartons"], None, within=pages)[0] == 0
    assert index.rank(["cartons"], None, within=pages, pictures=False) == []


def test_another_workspaces_pages_are_never_candidates():
    base = library()
    queries, vectors = ["close the gaps in a row"], [np.array([0, 1, 0, 0], dtype=np.float32)]
    ids = lambda tenant: {base.index.cards[r].id for r in base.candidates(queries, vectors, tenant_id=tenant)}  # noqa: E731
    assert "private" not in ids(None)
    assert "private" not in ids("22222222-2222-2222-2222-222222222222")
    assert "private" in ids(TENANT)


# ------------------------------------------ finder notes and the list of contents ----


def test_a_page_is_found_by_its_best_note_and_scores_by_it():
    plain, noted = library().index, library(notes=True).index
    question = np.array([0.8, 0, 0.6, 0], dtype=np.float32)  # exactly the carton question
    assert noted.by_meaning(question)[0] == pytest.approx(1.0)
    assert noted.by_meaning(question)[0] > plain.by_meaning(question)[0]
    assert (noted.by_meaning(question) >= plain.by_meaning(question) - 1e-6).all(), "a note never costs a page"
    # "sideways" is in no page's own words or description, only in a question about one.
    assert plain.rank(["sideways"], None, within=plain.is_page) == []
    assert noted.rank(["sideways"], None, within=noted.is_page) == [0]
    assert noted.rank(["sideways"], None, within=noted.is_page, pictures=False) == [], "text only never reads them"


def test_without_notes_the_search_is_the_earlier_one():
    base = library()
    assert not base.index.has_notes
    block = mm.candidate_blocks([(1, base.index.cards[0])], base.images, pictures=True)[0]["text"]
    assert block == "[1] (page, the retailer's standard) Turn every box to the front. Boxes show their front."
    noted = library(notes=True)
    block = mm.candidate_blocks([(1, noted.index.cards[0])], noted.images, pictures=True)[0]["text"]
    assert "A lone box shows its side panel. || Boxes show their front." in block


def test_another_workspaces_pages_stay_out_through_their_notes_too():
    base = library(notes=True)
    queries, vectors = ["How does Acme fill an empty slot?"], [np.array([0, 0.6, 0.8, 0], dtype=np.float32)]
    private = base.index.row["private"]
    ids = lambda tenant, **kw: {base.index.cards[r].id for r in base.candidates(queries, vectors, tenant_id=tenant, **kw)}  # noqa: E731
    assert "private" in ids(TENANT)
    assert "private" not in ids(None)
    assert "private" not in ids(None, picks=[[private]]), "not even when it is picked"
    assert private not in base.index.contents
    assert "Acme" not in mm.contents_list(base.index)


async def test_the_contents_are_read_and_only_real_pages_come_back():
    base, client = library(notes=True), ModelStub()
    assert mm.contents_list(base.index).splitlines() == [
        "1. Turn every box to the front", "2. Close the gaps in a row", "3. Keep a colour block whole",
    ]
    picks, _ = await mm.read_contents(client, base.index, ["One box is turned", "A gap"], model="stub")
    assert picks == [[base.index.row["facing"]]] * 2, "page 99 does not exist"


def test_the_first_pick_of_every_line_is_a_candidate(monkeypatch):
    base = library(notes=True)
    monkeypatch.setattr(mm, "PAGE_CANDIDATES_WITH_NOTES", 2)
    # A question about gaps alone, and a line whose rule only the contents gave: colour.
    queries, vectors = ["close the gaps"], [np.array([0, 1, 0, 0], dtype=np.float32)]
    colour = base.index.row["colour"]
    pages = lambda **kw: [r for r in base.candidates(queries, vectors, **kw) if base.index.is_page[r]]  # noqa: E731
    assert colour in pages(picks=[[colour], []])


# ------------------------------------------------------------ reranking ----


async def test_one_failed_group_costs_only_its_own_pages(monkeypatch):
    client = ModelStub()
    calls = 0
    answer = client.complete

    async def flaky(**kwargs):
        nonlocal calls
        calls += 1
        if kwargs["schema_name"] == "matches" and calls == 1:
            raise OpenRouterError("stubbed: this group failed")
        return await answer(**kwargs)

    monkeypatch.setattr(client, "complete", flaky)
    cards = [entry[0] for entry in LIBRARY[:3]]
    matches, _, cost = await mm.rerank(
        client, photo_url="data:,", notes="", cards=cards, images=mm.PageImages(None), pictures=False,
        model="stub", timeout=5,
    )
    assert [m.n for m in matches] == [2, 3], "the other groups' pages, and no page that was never shown"
    assert cost == pytest.approx(0.002)


async def test_no_answer_at_all_is_an_error():
    cards = [LIBRARY[0][0]]
    with pytest.raises(OpenRouterError):
        await mm.rerank(
            ModelStub(broken=("matches",)), photo_url="data:,", notes="", cards=cards,
            images=mm.PageImages(None), pictures=False, model="stub", timeout=5,
        )


# --------------------------------------------------------- whole reviews ----


async def test_the_page_pictures_reach_the_planner_and_every_agent():
    client = ModelStub()
    result, telemetry = await review(client, library())
    steps = [step for step, _ in client.asked]
    assert steps.count("planner") == 1 and steps.count("specialist") == 3
    for step, messages in client.asked:
        if step in ("planner", "specialist"):
            assert pictures_in(messages) == 3, "the photo and the two pages that have a picture"
            assert "not the display under review" in text_of(messages)
            assert "A row of cartons, one turned side-on." in text_of(messages)
        if step == "matches":
            assert pictures_in(messages) >= 1, "the photo itself"
    assert telemetry["multimodal"] and not telemetry["errors"]
    assert {page["source"] for page in telemetry["pages"]} == {"VM-001-04", "VM-002 p32", "VM-004.20"}
    assert all(page["match"].startswith(FAULT) for page in telemetry["pages"])
    # Only what the agents were shown may be cited.
    cited = {rule for f in result.findings for item in f.items for rule in item.supporting_rule_ids}
    assert cited == {"VM-001-04"}


async def test_the_version_without_pictures_never_sends_one():
    client = ModelStub()
    await review(client, library(pictures=False))
    for step, messages in client.asked:
        if step in ("planner", "specialist", "matches", "closing"):
            assert pictures_in(messages) == 1, f"{step}: the photo only"
            assert "one turned side-on" not in text_of(messages), f"{step}: nor its description"


async def test_planner_and_specialists_share_one_stored_opening():
    """A different opening or answer format would silently cost 25% more, not 95% less."""
    client = ModelStub()
    await review(client, library())
    openings = set()
    for step, messages in client.asked:
        if step in ("planner", "specialist"):
            marks = [n for n, part in enumerate(parts(messages[:2])) if "prompt_cache_breakpoint" in part]
            assert marks == [len(parts(messages[:2])) - 1], "one mark, on the last shared part"
            openings.add(json.dumps(messages[:2]))
    assert len(openings) == 1
    assert client.store_every_prompt is False


async def test_a_review_finishes_on_keywords_alone_when_embeddings_fail():
    client = ModelStub(broken=("embed",))
    result, telemetry = await review(client, library())
    assert telemetry["multimodal"], "still the new review"
    assert telemetry["pages"], "BM25 found the pages"
    assert any("keyword search was used alone" in error for error in telemetry["errors"])
    assert len(result.findings) == 3


async def test_a_review_finishes_in_search_order_when_the_reranker_fails():
    client = ModelStub(broken=("matches", "passages"))
    _, telemetry = await review(client, library())
    assert telemetry["pages"] and telemetry["multimodal"]
    assert any("merged search order" in error for error in telemetry["errors"])


@pytest.mark.parametrize("broken", ["contents", "embed", "matches"])
async def test_a_review_on_the_improved_search_finishes_when_a_part_fails(broken):
    client = ModelStub(broken=(broken,))
    result, telemetry = await review(client, library(notes=True))
    assert result.synthesis.actions and telemetry["pages"], "the review has its pages all the same"
    said = " ".join(telemetry["errors"])
    assert {"contents": "list of contents", "embed": "embeddings", "matches": "reranking"}[broken] in said


async def test_the_contents_are_read_once_and_only_by_the_improved_search():
    improved, earlier, text_only = ModelStub(), ModelStub(), ModelStub()
    await review(improved, library(notes=True))
    await review(earlier, library())
    await review(text_only, library(notes=True, pictures=False))
    count = lambda client: [step for step, _ in client.asked].count("contents")  # noqa: E731
    assert (count(improved), count(earlier), count(text_only)) == (1, 0, 0)


async def test_a_missing_picture_leaves_the_pages_text():
    async def gone(path: str) -> bytes:
        raise OSError("storage is down")

    client = ModelStub()
    _, telemetry = await review(client, library(fetch=gone))
    planner = next(messages for step, messages in client.asked if step == "planner")
    assert pictures_in(planner) == 1 and "Boxes show their front." in text_of(planner)
    assert telemetry["pages"]


class OldSearch:
    def __init__(self):
        self.asked = 0

    async def search(self, *, domain, **kwargs):
        self.asked += 1
        return [RetrievedChunk(
            id=f"{domain}-1", document_id="VMLAB-KB-1", title="Guide", domain=domain, authority="canonical",
            content="Old guidance.", section_path=None, page=1, rule_ids=["PPS-032"], distance=0.1,
        )]


async def test_the_old_search_and_prompts_take_over_when_the_new_search_fails():
    class Broken:
        async def find(self, *args, **kwargs):
            raise RuntimeError("the index did not load")

    client, old = ModelStub(), OldSearch()
    result, telemetry = await review(client, Broken(), retriever=old)
    assert old.asked == 3 and not telemetry["multimodal"]
    assert len(result.findings) == 3 and len(result.synthesis.actions) == 3
    assert not any(step in ("planner", "specialist", "closing") for step, _ in client.asked)
    assert len(client.specialist_prompts) == 3, "the prompts of the old review"
    assert any("earlier search was used" in error for error in telemetry["errors"])


async def test_the_planner_failing_leaves_a_complete_review():
    result, telemetry = await review(ModelStub(broken=("planner",)), library())
    assert len(result.findings) == 3
    assert any("planner unavailable" in error for error in telemetry["errors"])


async def test_the_evidence_objects_and_look_up_can_be_held_equal():
    """What the tests rely on when they compare versions of the review."""
    from vmlab.graph.schemas import VisualEvidence

    client = ModelStub()
    lookup = {"display": "shelf", "stands_out": ["a gap"], "questions": ["gap in a row"]}
    _, telemetry = await review(client, library(), prepared={
        "evidence": VisualEvidence.model_validate(EVIDENCE),
        "objects": [{"name": "box", "where": "top shelf", "status": "green"}], "lookup": lookup,
    })
    steps = {step for step, _ in client.asked}
    assert not steps & {"visualevidence", "objectlist", "sweep", "questions"}
    assert telemetry["lookup"]["questions"] == ["gap in a row"]


# ------------------------------------------------ faults, start to plan ----


def opened(url: str) -> Image.Image:
    return Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1])))


def test_the_photo_is_cut_across_its_longer_side():
    url = lambda data: "data:image/jpeg;base64," + base64.b64encode(data).decode()  # noqa: E731
    wide = mm.halves(url(jpeg("white", (2000, 1000))))
    assert [side for side, _, _ in wide] == ["left", "right"]
    assert all(max(opened(small).size) == mm.THUMB_PX for _, small, _ in wide)
    # 56% of the width each, so what stands on the cut is whole in one of them.
    assert all(opened(half).size == (1024, 914) for _, _, half in wide)
    assert [side for side, _, _ in mm.halves(url(jpeg("white", (1000, 2000))))] == ["upper", "lower"]
    assert mm.halves(url(jpeg("white", (1000, 800)))) == [], "nothing to gain by enlarging it"
    assert mm.halves("data:,") == mm.halves("https://example.test/photo.jpg") == []


async def test_both_halves_are_looked_at_and_one_failing_is_not_the_end():
    client, photo = ModelStub(), jpeg("white", (1600, 1200))
    _, telemetry = await review(client, library(), image_bytes=photo)
    sweeps = [text_of(messages) for step, messages in client.asked if step == "sweep"]
    assert len(sweeps) == 2 and "left half" in "".join(sweeps) and "right half" in "".join(sweeps)
    assert telemetry["lookup"]["stands_out"] == [
        "One box on the second shelf is turned side-on.", "A gap in the top row."
    ], "what both halves show is listed once"
    _, telemetry = await review(ModelStub(broken=("sweep",)), library(), image_bytes=photo)
    assert telemetry["pages"] and telemetry["lookup"]["stands_out"] == []


async def test_a_fault_the_planner_confirms_is_always_in_its_plan():
    _, telemetry = await review(ModelStub(faults=[2, 9]), library())
    plan = [issue for issues in telemetry["assignments"].values() for issue in issues]
    assert "A gap in the top row." in plan and len(plan) == 12, "in place of the weakest issue"
    assert telemetry["faults"] == ["A gap in the top row."], "and a line that does not exist is ignored"


def test_a_forgotten_fault_takes_the_place_of_the_weakest_other_issue():
    planned = {"creative_vm": [("a", {1}), ("b", {2})], "commercial": [("c", set()), ("d", set())]}
    assert _add_forgotten(planned, {1, 2, 3}, ["one", "two", "three"]) == ["three"]
    assert planned == {"creative_vm": [("a", {1}), ("b", {2})], "commercial": [("three", {3}), ("c", set())]}
    # Nothing to give up: it is added all the same.
    full = {"creative_vm": [("a", {1})], "commercial": []}
    _add_forgotten(full, {1, 2}, ["one", "two"])
    assert full["creative_vm"] == [("two", {2}), ("a", {1})]


@pytest.mark.parametrize(("status", "stays"), [("green", True), ("amber", True), ("red", False)])
async def test_only_an_object_nobody_can_make_out_stops_an_issue(status, stays):
    """A toolbox left on a shelf is amber: what it is for is in doubt, not that it is there."""
    from vmlab.graph.schemas import VisualEvidence

    _, telemetry = await review(ModelStub(about=[1]), library(), prepared={
        "evidence": VisualEvidence.model_validate(EVIDENCE), "lookup": None,
        "objects": [{"name": "red case", "where": "bottom shelf", "status": status}],
    })
    plan = [issue for issues in telemetry["assignments"].values() for issue in issues]
    assert any("creative_vm issue 0" in issue for issue in plan) is stays


# -------------------------------------------------------- closing check ----


def finding(perspective: Perspective, count: int) -> SpecialistFinding:
    return SpecialistFinding(perspective=perspective, items=[
        SpecialistItem(observation=f"{perspective.value} {n}", recommendation="Move it", reason="so",
                       confidence=0.9, severity="medium") for n in range(1, count + 1)
    ])


def point(number: int, verdict: str, change: str = "") -> CheckedPoint:
    return CheckedPoint(point=number, verdict=verdict, why="because", change=change)


def test_the_closing_check_drops_repairs_and_never_empties_a_section():
    findings = [finding(Perspective.CREATIVE_VM, 3), finding(Perspective.COMMERCIAL, 3)]
    out = _after_check(findings, [
        point(1, "trivial"), point(2, "wrong"), point(3, "trivial"), point(5, "fix", "Turn it round"),
    ])
    creative, commercial = out
    # Three marked, but two must stay; the wrong one is the one that goes.
    assert [item.observation for item in creative.items] == ["creative_vm 1", "creative_vm 3"]
    assert [item.recommendation for item in commercial.items] == ["Move it", "Turn it round", "Move it"]
    assert [len(f.items) for f in findings] == [3, 3], "the originals are left alone"


async def test_a_wrong_finding_does_not_reach_the_review():
    client = ModelStub(checked=[{"point": 1, "verdict": "wrong", "why": "it faces front", "change": ""}])
    result, telemetry = await review(client, library())
    assert sorted(len(f.items) for f in result.findings) == [2, 3, 3]
    assert telemetry["corrections"][0]["why"] == "it faces front"
    closing = next(messages for step, messages in client.asked if step == "closing")
    assert pictures_in(closing) == 1, "it is checked against the photo"


# ------------------------------------------------------ objects, sources ----


def test_unclear_objects_go_into_the_note():
    lines = team.unclear_lines([
        {"name": "sign", "where": "top", "status": "red", "doubt": "too small to read"},
        {"name": "box", "where": "shelf", "status": "green"},
    ])
    assert lines == "- sign, top: too small to read"


async def test_a_saved_review_gets_its_pages_back_for_a_revision():
    base = library()
    chunks = await base.fetch(["gaps", "unknown", "private", "facing"], None)
    assert [chunk.id for chunk in chunks] == ["gaps", "facing"], "in order, and not another workspace's"
    assert all(chunk.image_url.startswith("data:image/jpeg") for chunk in chunks)


async def test_loading_is_shared_and_a_failure_is_not_remembered(monkeypatch):
    mm.forget_shared_knowledge()
    loads = 0

    async def load():
        nonlocal loads
        loads += 1
        await asyncio.sleep(0.01)
        if loads == 1:
            raise OSError("database asleep")
        return library()

    monkeypatch.setattr(mm, "_load", load)
    with pytest.raises(OSError):
        await mm.shared_knowledge(1)
    assert not mm.knowledge_loaded()
    first, second = await asyncio.gather(mm.shared_knowledge(1), mm.shared_knowledge(1))
    assert first is second and loads == 2 and mm.knowledge_loaded()
    mm.forget_shared_knowledge()


# ----------------------------------------- one more search per issue without a page ----

BARE = ("creative_vm issue 1", "creative_vm issue 2", "commercial issue 0")


@pytest.fixture
def issue_search(monkeypatch):
    monkeypatch.setattr(get_settings(), "knowledge_issue_search", True)


def few_pages(monkeypatch) -> None:
    """The review starts with one page only, so that the others are left to be found."""
    monkeypatch.setattr(get_settings(), "knowledge_pages", 1)


def sourced(number: int, verdict: str, source: int, change: str = "") -> dict:
    return {"point": number, "verdict": verdict, "why": "because", "change": change, "source": source}


async def test_every_issue_without_a_page_is_searched_once(issue_search, monkeypatch):
    few_pages(monkeypatch)
    client = ModelStub(bare=BARE, checked=[sourced(1, "source", 1), sourced(2, "source", 99)])
    result, telemetry = await review(client, library())
    steps = [step for step, _ in client.asked]
    assert steps.count("backing") == 3
    assert steps.count("closing") == 1  # reconcile and the closing check still run once
    assert sorted(telemetry["unbacked"]) == sorted(BARE)
    found = telemetry["backing"]
    assert [f["issue"] for f in found] == telemetry["unbacked"]
    # The first finding gets the page's label; a page that was not offered is ignored.
    first, second = result.findings[0].items[:2]
    assert found[0]["source"] in first.supporting_rule_ids
    assert second.supporting_rule_ids == ["VM-001-04"]
    # Each section's record names the page, for the audit and for a later revision.
    assert all(found[0]["id"] in refs for refs in telemetry["evidence_refs"].values())
    assert found[0]["id"] in telemetry["retrieved_chunk_ids"]
    assert "SOURCES FOUND LATER" in text_of(client.sent("closing"))


async def test_the_searches_run_beside_each_other(issue_search, monkeypatch):
    few_pages(monkeypatch)
    client, base = ModelStub(bare=BARE), library()
    running = most = 0
    original = base.back_up

    async def watched(*args, **kwargs):
        nonlocal running, most
        running += 1
        most = max(most, running)
        await asyncio.sleep(0.05)
        try:
            return await original(*args, **kwargs)
        finally:
            running -= 1

    base.back_up = watched
    await review(client, base)
    assert most == 3


async def test_no_more_searches_than_allowed_and_faults_go_first(issue_search, monkeypatch):
    few_pages(monkeypatch)
    monkeypatch.setattr(get_settings(), "knowledge_issue_searches", 2)
    client = ModelStub(bare=BARE, faults=[1])  # confirmed, but in no issue: it is added
    _, telemetry = await review(client, library())
    assert [step for step, _ in client.asked].count("backing") == 2
    assert telemetry["unbacked"][0] == telemetry["faults"][0]


async def test_nothing_to_look_up_means_no_search(issue_search):
    client = ModelStub()
    _, telemetry = await review(client, library())
    assert "backing" not in [step for step, _ in client.asked]
    assert telemetry["backing"] == []


@pytest.mark.parametrize("broken", [("backing",), ("slow",)])
async def test_a_failed_or_slow_search_changes_nothing(issue_search, monkeypatch, broken):
    few_pages(monkeypatch)
    monkeypatch.setattr(get_settings(), "knowledge_issue_timeout_seconds", 0.3)
    client = ModelStub(bare=BARE, broken=broken)
    result, telemetry = await review(client, library())
    assert telemetry["backing"] == [] and telemetry["errors"] == []
    assert len(result.findings) == 3
    assert "SOURCES FOUND LATER" not in text_of(client.sent("closing"))


async def test_switched_off_every_request_is_as_before(monkeypatch):
    few_pages(monkeypatch)
    off = ModelStub(bare=BARE)
    await review(off, library())
    assert "backing" not in [step for step, _ in off.asked]
    monkeypatch.setattr(get_settings(), "knowledge_issue_search", True)
    none = ModelStub(bare=BARE, backing=0)  # searched, nothing fitted
    await review(none, library())
    assert none.sent("closing") == off.sent("closing")


async def test_a_later_search_keeps_to_the_workspace_and_to_new_pages():
    base, client = library(), ModelStub()
    ask = dict(issue="a gap in the row", photo_url=None)
    await base.back_up(client, **ask)
    assert "Acme" not in text_of(client.sent("backing"))
    client = ModelStub()
    await base.back_up(client, **ask, tenant_id=TENANT)
    assert "Acme" in text_of(client.sent("backing"))
    client = ModelStub()
    await base.back_up(client, **ask, known=["gaps"])
    assert "Close the gaps in a row" not in text_of(client.sent("backing"))


def test_only_a_finding_that_stays_gets_a_source():
    page = RetrievedChunk(
        id="x", document_id="d", title="t", domain="creative_vm", authority="canonical", content="c",
        section_path=None, page=1, rule_ids=[], distance=0.0, kind="page", cite_as=["VM-005.01"],
    )
    checked = [SourcedPoint(**sourced(1, "wrong", 1)), SourcedPoint(**sourced(2, "fix", 1, "Better"))]
    kept = _after_check([finding(Perspective.CREATIVE_VM, 3)], checked, [{"issue": "i", "page": page}])
    items = kept[0].items
    assert len(items) == 2
    assert items[0].recommendation == "Better" and "VM-005.01" in items[0].supporting_rule_ids
    assert "VM-005.01" not in items[1].supporting_rule_ids
