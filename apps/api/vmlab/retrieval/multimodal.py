"""Multimodal knowledge search: the standards' pictures and text, for one photo.

    the photo
      -> quick looks by the model: what is out of place, half by half, and ten questions
         to look up
      -> each searched twice, by meaning (embeddings) and by exact words (BM25), while a
         model reads the standards' list of contents and picks the rules for each
      -> the lists merged by rank
      -> up to 30 candidates: 24 pages, with the best page for every question and one from
         each of the five standards, and 6 passages
      -> reranked by a vision model that holds the display photo against the candidates'
         own pictures: what fits, where in the photo, and how much it matters
      -> up to ten pages for the whole team, each with what it matches in the photo, and
         two passages per specialist

What this replaces: one query per review, matched by meaning only, against text
passages. The client's illustrated standards supplied 22 of the 480 passages used
in the 16 reviews before this was built, and no picture had ever reached an agent.

The index is loaded into memory once (about 41 MB of vectors), so a search makes no
trip to the database. Everything here degrades rather than fails: no embeddings
leaves the keyword search, no answer from the list of contents leaves those two, no
reranker leaves the merged order, a missing picture leaves the page's text. If the
whole search fails, the pipeline uses the old one.
"""

from __future__ import annotations

import asyncio
import base64
import io
import logging
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from functools import lru_cache
from itertools import zip_longest
from typing import Any, Literal, Protocol

import numpy as np
from PIL import Image, ImageOps
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from pydantic import BaseModel, Field, ValidationError

from vmlab.config import get_settings
from vmlab.graph.schemas import Perspective
from vmlab.models.openrouter import (
    OpenRouterClient,
    OpenRouterError,
    cache_breakpoint,
    strict_schema,
)
from vmlab.retrieval.bm25 import BM25, tokenise
from vmlab.retrieval.retriever import FAULT, RetrievedChunk

logger = logging.getLogger(__name__)

# The client's own illustrated standards. Each always has a page among the
# candidates, so the reranker can judge every one of them against the photo.
STANDARDS = ("VMLAB-VM-001", "VMLAB-VM-002", "VMLAB-VM-003", "VMLAB-VM-004", "VMLAB-VM-005")

# Reciprocal rank fusion: what a place in a list is worth. 60 is the value from the
# method's original paper; it lets agreement between lists beat one high place.
RRF_K = 60
RRF_DEPTH = 60

# Document 29 §13: the most similar text is not necessarily the governing rule.
AUTHORITY_WEIGHT = {"canonical": 1.0, "guidance": 0.85, "illustrative": 0.7, "historical": 0.4}

PAGE_CANDIDATES = 20
# With finder notes loaded (see Card). The right page was among the first 24 for 74 of 75
# tuning questions, against 68 among the first 12 without them.
PAGE_CANDIDATES_WITH_NOTES = 24
# Pages picked from the list of contents for each thing noticed and each question.
CONTENTS_PICKS = 3
OWN_PLACE = 10  # how many of the questions get their own best page among the candidates
PASSAGE_CANDIDATES_PER_AGENT = 2
ISSUE_CANDIDATES = 4  # pages compared for one issue that has none
MAX_PAGES_PER_DOCUMENT = 6
MAX_PAGES_PER_GUIDE = 3  # general guides match every photo a little

# The longer side of the photo and of each candidate's picture when reranking, and of a
# page's picture when the agents read it.
RERANK_PX = 1024
SWEEP_PX = 1024
RERANK_GROUPS = 3  # at least; more when there are more than 21 pages to compare
PAGES_PER_GROUP = 8  # in one reranking call: fewer pages means a closer look at each
CANDIDATE_CHARS = 380
NOTES_CHARS = 220  # what sets the page apart; the facts in its picture come after that
THUMB_PX = 512
PAGE_PX = 900


@dataclass(slots=True)
class Card:
    id: str
    document_id: str
    title: str
    heading: str
    kind: str  # "page" or "passage"
    page: int | None
    agents: list[str]
    sector: str
    authority: str
    rule_ids: list[str]
    cite_as: list[str]
    content: str
    picture: str = ""
    situations: list[str] = field(default_factory=list)
    image_path: str | None = None
    tenant_id: str | None = None
    # Finder notes (kb_card_vectors): what sets a page apart from its near-twins with the
    # facts in its picture, and the questions it answers. Many pages of the standards share
    # almost the same drawing and heading, and these are what tell them apart.
    notes: str = ""
    asks: list[str] = field(default_factory=list)


def _words(card: Card, *, pictures: bool) -> list[str]:
    """What the keyword search reads. Rule numbers and the heading count double."""
    parts = [card.heading, card.heading, " ".join(card.rule_ids * 2), card.content]
    if card.sector != "any":
        parts.append(card.sector)
    if pictures:
        parts += [card.picture, " ".join(card.situations), card.notes, " ".join(card.asks)]
    return tokenise("\n".join(parts))


def _unit(matrix: np.ndarray) -> np.ndarray:
    matrix = np.asarray(matrix, dtype=np.float32)
    if matrix.size == 0:
        return matrix.reshape(0, get_settings().knowledge_embedding_dimensions)
    return matrix / np.maximum(np.linalg.norm(matrix, axis=1, keepdims=True), 1e-9)


def fuse(rankings: Iterable[tuple[np.ndarray, float]], size: int) -> np.ndarray:
    """Merge ranked lists of rows into one score per row (reciprocal rank fusion).

    Ranks rather than scores, because a cosine similarity and a BM25 score are on
    scales that cannot be added. Each list comes with the weight of its query.
    """
    total = np.zeros(size, dtype=np.float64)
    for ranking, weight in rankings:
        top = ranking[:RRF_DEPTH]
        total[top] += weight / (RRF_K + 1 + np.arange(len(top)))
    return total


class KnowledgeIndex:
    """Every card, its vectors and its words, in memory."""

    def __init__(
        self, cards: list[Card], text: np.ndarray, picture: np.ndarray, picture_rows: np.ndarray,
        notes: np.ndarray | None = None, notes_rows: np.ndarray | None = None,
    ):
        """`notes` holds any number of further vectors per card: its finder notes."""
        if notes is None or notes_rows is None:
            notes, notes_rows = np.zeros((0, text.shape[1]), dtype=np.float32), np.zeros(0, dtype=np.int64)
        if len(cards) != len(text) or len(picture) != len(picture_rows) or len(notes) != len(notes_rows):
            raise ValueError("cards and vectors do not line up")
        self.cards = cards
        self.row = {card.id: row for row, card in enumerate(cards)}
        self._text = _unit(text)
        self._picture = _unit(picture)
        self._picture_rows = np.asarray(picture_rows, dtype=np.int64)
        self._notes = _unit(notes)
        self._notes_rows = np.asarray(notes_rows, dtype=np.int64)
        self.has_notes = len(notes) > 0
        self._keywords = BM25([_words(card, pictures=True) for card in cards])
        self._keywords_text_only: BM25 | None = None
        self.is_page = np.array([card.kind == "page" for card in cards], dtype=bool)
        # What `read_contents` chooses from: the client's own standards, shared by everyone.
        self.contents = [
            row for row, card in enumerate(cards)
            if card.kind == "page" and card.document_id in STANDARDS and card.tenant_id is None
        ]
        self.weight = np.array([AUTHORITY_WEIGHT.get(card.authority, 0.5) for card in cards])
        self._for_agent = {
            p.value: np.array([p.value in card.agents for card in cards], dtype=bool)
            for p in Perspective
        }

    def for_agent(self, agent: str) -> np.ndarray:
        return self._for_agent[agent]

    def visible_to(self, tenant_id: str | None) -> np.ndarray:
        """Shared cards, plus this workspace's own. Never another workspace's."""
        return np.array([c.tenant_id is None or c.tenant_id == tenant_id for c in self.cards], dtype=bool)

    def by_meaning(self, vector: np.ndarray, *, pictures: bool = True) -> np.ndarray:
        """Cosine similarity; a page scores by the best match among its text, its picture,
        its notes and the questions it answers."""
        vector = np.asarray(vector, dtype=np.float32)
        vector = vector / max(float(np.linalg.norm(vector)), 1e-9)
        scores = self._text @ vector
        if pictures and len(self._picture_rows):
            found = self._picture @ vector
            scores[self._picture_rows] = np.maximum(scores[self._picture_rows], found)
        if pictures and self.has_notes:
            np.maximum.at(scores, self._notes_rows, self._notes @ vector)
        return scores

    def by_words(self, query: str, *, pictures: bool = True) -> np.ndarray:
        if pictures:
            return self._keywords.scores(tokenise(query))
        if self._keywords_text_only is None:
            self._keywords_text_only = BM25([_words(card, pictures=False) for card in self.cards])
        return self._keywords_text_only.scores(tokenise(query))

    def rank(
        self,
        queries: list[str],
        vectors: list[np.ndarray] | None,
        *,
        within: np.ndarray,
        meaning: bool = True,
        words: bool = True,
        pictures: bool = True,
        weights: list[float] | None = None,
        picks: list[list[int]] | None = None,
    ) -> list[int]:
        """Rows matching any of the queries, best first, limited to the mask `within`.

        `picks` are further ranked lists to merge in: what was chosen from the contents.
        """
        rankings: list[tuple[np.ndarray, float]] = [
            (np.array([row for row in own if within[row]], dtype=np.int64), 1.0) for own in picks or []
        ]
        for number, query in enumerate(queries):
            weight = weights[number] if weights else 1.0
            if meaning and vectors is not None:
                scores = np.where(within, self.by_meaning(vectors[number], pictures=pictures), -np.inf)
                order = np.argsort(-scores, kind="stable")[:RRF_DEPTH]
                rankings.append((order[np.isfinite(scores[order])], weight))
            if words:
                scores = np.where(within, self.by_words(query, pictures=pictures), 0.0)
                order = np.argsort(-scores, kind="stable")[:RRF_DEPTH]
                rankings.append((order[scores[order] > 0], weight))
        merged = fuse(rankings, len(self.cards)) * self.weight
        order = np.argsort(-merged, kind="stable")
        return [int(row) for row in order[merged[order] > 0]]


# ----------------------------------------------------------- the questions ----


class LookUp(BaseModel):
    """What a model looking at the photo found odd, and what it wants to look up.

    Product names find pages that share a product and nothing else; the standards are
    written by principle. So the search is asked for principles.
    """

    display: str = ""
    stands_out: list[str] = Field(default_factory=list)
    questions: list[str] = Field(default_factory=list)


class _Sweep(BaseModel):
    found: list[str]


class _Questions(BaseModel):
    display: str
    questions: list[str]


SWEEP_PROMPT = """You look at one shop display before anyone reviews it, to catch what is out of place. {part}Go along every shelf, rail, row and surface from left to right, then over the floor and the walls.

found: up to {most} things, the most striking first, each in one short line with its exact place:
- a single item that differs from the ones around it: of another kind, colour or size, turned away, lying down, leaning, pushed back, hidden, damaged or empty;
- an empty stretch on a shelf, rail or table where the rows around it are filled, or a row that stops short;
- a row or group that is crooked, uneven, jumbled or out of size order;
- something stacked, leaning or hanging over an edge;
- a sign, ticket or prop that covers a product or has slipped.
State facts only: no judgement, no advice, no praise."""

# Half the photo at a time, enlarged. On a photo with two gaps one above the other the
# whole-photo look named the lower one 3 times in 6, the halves 6 times in 6.
SWEEP_HALF = (
    "You see the whole display first, small, only to know where you are, and then its {side} half "
    "enlarged. List what you find in the enlarged half, and give each place as it is in the whole "
    "display. "
)
HALF = 0.56  # a little over half, so that what stands on the cut is whole in one of them

QUESTIONS_PROMPT = """You are about to judge this shop display against a library of merchandising standards. First decide what to look up. Look at the photograph closely.

- display: the kind of display, its fixtures and the kind of products, in one line.
- questions: 10 short lines to search the library with. Each joins something you can see here to the principle behind it, for example "one box on a shelf turned side-on", "space left in a row of bottles", "main product lost among many small items", "price tickets on a table of mixed products", "one odd colour in a colour-blocked wall". Name the fixture or the kind of product where it helps. Cover different principles: which way products face, gaps and stock position, alignment and spacing, grouping and size or price order, colour, the main product and how it stands out, signs and prices, lighting, height and reach, crowding and choice, products sold together."""


def halves(photo_url: str) -> list[tuple[str, str, str]]:
    """The photo cut in two across its longer side: each half's name, the whole photo
    small, and the half enlarged.

    Empty when the photo is so small that a half would show nothing the whole does not, or
    cannot be read here; then the whole of it is looked at once.
    """

    def copy(picture: Image.Image, max_px: int) -> str:
        picture, buffer = picture.copy(), io.BytesIO()
        picture.thumbnail((max_px, max_px))
        picture.save(buffer, "JPEG", quality=85)
        return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")

    try:
        image = Image.open(io.BytesIO(base64.b64decode(photo_url.split(";base64,", 1)[1])))
        image = ImageOps.exif_transpose(image).convert("RGB")
        wide, high = image.size
        if max(wide, high) <= SWEEP_PX:
            return []
        if wide >= high:
            cut = round(wide * HALF)
            boxes = {"left": (0, 0, cut, high), "right": (wide - cut, 0, wide, high)}
        else:
            cut = round(high * HALF)
            boxes = {"upper": (0, 0, wide, cut), "lower": (0, high - cut, wide, high)}
        small = copy(image, THUMB_PX)
        return [(side, small, copy(image.crop(box), SWEEP_PX)) for side, box in boxes.items()]
    except Exception:  # noqa: BLE001 - the whole photo still does
        logger.warning("the photo could not be cut in halves", exc_info=True)
        return []


async def look_up(
    client: OpenRouterClient, *, photo_url: str, small_photo_url: str | None = None
) -> tuple[LookUp, float]:
    """Quick looks at the photo, at the same time: what is out of place in each half, and
    what to look up. One call asked for both missed faults that a call with a single job
    found. Any of them can fail alone; raises if none gives anything."""
    settings = get_settings()
    whole = small_photo_url or photo_url
    sweeps = [
        (SWEEP_PROMPT.format(part=SWEEP_HALF.format(side=side), most=5), [small, half])
        for side, small, half in await asyncio.to_thread(halves, photo_url)
    ] or [(SWEEP_PROMPT.format(part="", most=10), [whole])]

    async def look(
        prompt: str, pictures: list[str], schema: type[BaseModel], name: str
    ) -> tuple[Any, float]:
        answer = await client.complete(
            model=settings.knowledge_question_model,
            messages=[{"role": "user", "content": [
                {"type": "text", "text": prompt},
                *({"type": "image_url", "image_url": {"url": url}} for url in pictures),
            ]}],
            max_tokens=3000, json_object=True, json_schema=strict_schema(schema.model_json_schema()),
            schema_name=name, reasoning={"effort": "low"},
            hedge_after=settings.knowledge_question_hedge_seconds,
        )
        return schema.model_validate(answer.as_json()), answer.cost_usd

    results = await asyncio.gather(*(
        asyncio.wait_for(look(*job), settings.knowledge_question_timeout_seconds)
        for job in (
            *((prompt, pictures, _Sweep, "sweep") for prompt, pictures in sweeps),
            (QUESTIONS_PROMPT, [whole], _Questions, "questions"),
        )
    ), return_exceptions=True)
    wanted, cost, found = LookUp(), 0.0, []
    for result in results:
        if isinstance(result, BaseException):
            logger.warning("part of the look-up failed: %s", result or type(result).__name__)
            continue
        answer, paid = result
        cost += paid
        if isinstance(answer, _Sweep):
            found.append([line for line in answer.found[:10] if line.strip()])
        else:
            wanted.display, wanted.questions = answer.display, answer.questions[:10]
    # In turn from each half, so that the most striking things of both come first.
    wanted.stands_out = list(dict.fromkeys(line for row in zip_longest(*found) for line in row if line))
    if not (wanted.stands_out or wanted.questions):
        raise OpenRouterError("the look-up gave nothing to search for")
    return wanted, cost


def build_queries(wanted: LookUp, *, objective: str | None = None) -> tuple[list[str], list[float]]:
    """Several short queries, and how much each counts when their results are merged.

    One query holding everything lands between its subjects and near none of them.
    """
    weighted = [(question, 2.0) for question in wanted.questions[:10]]
    weighted += [(fact, 1.0) for fact in wanted.stands_out[:10]]
    weighted.append((wanted.display, 0.5))
    if objective:
        weighted.append((objective, 1.0))
    kept: dict[str, float] = {}
    for query, weight in weighted:
        if query := " ".join(query.split())[:400]:
            kept.setdefault(query, weight)
    return list(kept), list(kept.values())


# ------------------------------------------------- reading the list of contents ----


class _LinePages(BaseModel):
    line: int
    pages: list[int]


class _ContentsAnswer(BaseModel):
    lines: list[_LinePages]


# The standards are written as rules and a photo shows incidents. "A red toolbox stands
# between two grey pots" shares no word and little meaning with "Group products by
# category", so neither search finds it. A model that sees all the titles at once does: for
# 48 such lines the right page was among three picks 25 times, and among the first three
# of the two searches 9 times.
CONTENTS_SYSTEM = """\
You find pages in a library of visual merchandising standards by reading its list of contents. Every page is one rule or one kind of display.

You get lines about one shop display, each something a person noticed in a photograph or a question about it. For each line give the numbers of the pages whose rule that thing breaks or is about, the closest first, at most {most}. Judge by the principle, not by the product: a page on facing boxes fits a jar turned sideways. Prefer the page for the same sector when there is one, and give pages with different principles when a line can be read in two ways. Give no page for a line that breaks nothing."""


def contents_list(index: KnowledgeIndex) -> str:
    """Every page of the standards as one numbered line: what it teaches, and for whom."""
    return "\n".join(
        f"{number}. {card.heading}" + ("" if card.sector == "any" else f" ({card.sector})")
        for number, card in enumerate((index.cards[row] for row in index.contents), 1)
    )


async def read_contents(
    client: OpenRouterClient, index: KnowledgeIndex, lines: list[str], *, model: str
) -> tuple[list[list[int]], float]:
    """For each line, the rows of the standards' pages that deal with it, closest first."""
    answer = await client.complete(
        model=model,
        messages=[
            {"role": "system", "content": CONTENTS_SYSTEM.format(most=CONTENTS_PICKS)},
            {"role": "user", "content": [
                # The same for every photo, so it is stored and the next review reads it back.
                {"type": "text", "text": f"THE CONTENTS\n{contents_list(index)}", **cache_breakpoint()},
                {"type": "text", "text": "THE DISPLAY\n" + "\n".join(
                    f"{number}. {' '.join(line.split())[:300]}" for number, line in enumerate(lines, 1)
                )},
            ]},
        ],
        max_tokens=3000, json_object=True, json_schema=strict_schema(_ContentsAnswer.model_json_schema()),
        schema_name="contents", reasoning={"effort": "low"},
        hedge_after=get_settings().knowledge_contents_hedge_seconds,
    )
    picked: list[list[int]] = [[] for _ in lines]
    for own in _ContentsAnswer.model_validate(answer.as_json()).lines:
        if 1 <= own.line <= len(lines):
            rows = [index.contents[n - 1] for n in own.pages if 1 <= n <= len(index.contents)]
            picked[own.line - 1] = list(dict.fromkeys([*picked[own.line - 1], *rows]))[:CONTENTS_PICKS]
    return picked, answer.cost_usd


# ------------------------------------------------------------- pictures ----


class PageImages:
    """The page pictures: fetched once each, then kept, resized, in memory."""

    def __init__(self, fetch: Callable[[str], Awaitable[bytes]]):
        self._fetch = fetch
        self._kept: dict[str, bytes] = {}

    async def load(self, paths: Iterable[str | None]) -> None:
        """Fetch what is not here yet. A picture that cannot be had is skipped."""

        async def one(path: str) -> None:
            try:
                self._kept[path] = await self._fetch(path)
            except Exception as exc:  # noqa: BLE001 - the page's text still stands
                logger.warning("page picture %s unavailable: %s", path, exc)

        wanted = {path for path in paths if path and path not in self._kept}
        if wanted:
            await asyncio.gather(*(one(path) for path in wanted))

    def url(self, path: str | None, max_px: int) -> str | None:
        """The picture as a data URL at most `max_px` along its longer side."""
        if not path or path not in self._kept:
            return None
        return _picture_url(self._kept[path], max_px)


@lru_cache(maxsize=1500)
def _picture_url(data: bytes, max_px: int) -> str | None:
    try:
        image = Image.open(io.BytesIO(data))
        if max(image.size) > max_px:
            image = image.convert("RGB")
            image.thumbnail((max_px, max_px))
            buffer = io.BytesIO()
            image.save(buffer, "JPEG", quality=82)
            data = buffer.getvalue()
    except Exception:  # noqa: BLE001 - as above
        logger.warning("a page picture could not be read", exc_info=True)
        return None
    return "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii")


# ------------------------------------------------------------ reranking ----


class Match(BaseModel):
    n: int
    fit: Literal["fault", "choice"]
    where: str
    weight: int = Field(description="1, 2 or 3")


class _Matches(BaseModel):
    matches: list[Match]


class _Passage(BaseModel):
    n: int
    reviewer: Literal["creative_vm", "retail_psychology", "commercial"]


class _Passages(BaseModel):
    passages: list[_Passage]


COMPARE_SYSTEM = """\
You compare one shop display with pages from a library of merchandising standards. You get a photograph of the display and notes on it, then numbered pages, most with their picture.

Take the pages one by one. Judge a page by its principle, not by its product: a page on shirts turned sideways fits boxes turned sideways, and a page on kitchenware fits a kitchenware display only if its advice does. For each page ask whether something in this photograph looks like its poor example or misses what it asks for. Search the photograph for it: every row and shelf, single items, edges and corners, as well as the whole.

matches: the pages that fit this display. For each:
- n: the page's number.
- fit: "fault" when something in this display breaks the page. "choice" when nothing does but the display makes the kind of arrangement the page is about, so the page says how to do it well.
- where: the item, its exact place in the photograph, and what is wrong with it or what it does. At most 18 words. Only what you can see here, never what the page shows.
- weight: 3 when a shopper would notice it at once or it spoils the display, 2 when a merchandiser would correct it, 1 when it is a detail.

When two pages match the same thing, keep the one that deals with it most directly, and the retailer's standard rather than a guide. Leave out pages about a kind of display this is not, and pages you cannot tie to a particular item or area here."""

PASSAGES_SYSTEM = """\
You choose background reading for three reviewers of one shop display. You get a photograph of the display and notes on it, then numbered passages from a library of merchandising handbooks and studies.

passages: for each reviewer, at most {passages} passages that would change what it says about this display. creative_vm: how the display is executed and styled. retail_psychology: what shoppers notice, understand and feel. commercial: main product, prices, offers, range, products sold together. None is better than one that does not fit."""


BACK_UP_SYSTEM = """\
You look for the rule behind one remark about a shop display. You get a photograph of the display and the remark, then numbered pages from a library of merchandising standards, most with their picture.

page: the number of the page whose own advice, followed in this display, would put right the very problem in the remark. A manager who opens the page must see at once that it is the rule for this. Judge by the principle, not by the product: a page on shirts turned sideways fits boxes turned sideways. A page that only shares a product, a word or a general aim does not fit. When two fit, take the more direct one, and the retailer's standard rather than a guide. 0 when none fits, which is common and a good answer."""


class _Backing(BaseModel):
    page: int
    why: str = Field(description="At most 12 words")


def candidate_blocks(
    cards: list[tuple[int, Card]], images: PageImages, *, pictures: bool, notes_chars: int = NOTES_CHARS
) -> list[dict[str, Any]]:
    """Numbered candidates as prompt blocks, each page with its picture."""
    blocks: list[dict[str, Any]] = []
    for number, card in cards:
        kind = "passage" if card.kind != "page" else (
            "page, the retailer's standard" if card.authority == "canonical" else "page, guide"
        )
        heading = f"{card.heading}. " if card.heading else ""
        text = " ".join(card.content.split())[:CANDIDATE_CHARS]
        if pictures and card.notes:
            text = f"{' '.join(card.notes.split())[:notes_chars]} || {text}"
        blocks.append({"type": "text", "text": f"[{number}] ({kind}) {heading}{text}"})
        url = images.url(card.image_path, THUMB_PX) if pictures else None
        if url:
            blocks.append({"type": "image_url", "image_url": {"url": url}})
    return blocks


async def _judge(
    client: OpenRouterClient, *, system: str, notes: str, photo_url: str | None,
    blocks: list[dict[str, Any]], schema: type[BaseModel], name: str, model: str,
) -> tuple[Any, float]:
    content: list[dict[str, Any]] = [{"type": "text", "text": f"THE DISPLAY\n{notes}"}]
    if photo_url:
        content.append({"type": "image_url", "image_url": {"url": photo_url}})
    answer = await client.complete(
        model=model,
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": [*content, {"type": "text", "text": "THE CANDIDATES"}, *blocks]},
        ],
        max_tokens=3000, json_object=True, json_schema=strict_schema(schema.model_json_schema()),
        schema_name=name, reasoning={"effort": "low"},
        hedge_after=get_settings().knowledge_rerank_hedge_seconds,
    )
    return schema.model_validate(answer.as_json()), answer.cost_usd


async def rerank(
    client: OpenRouterClient,
    *,
    photo_url: str | None,
    notes: str,
    cards: list[Card],
    images: PageImages,
    pictures: bool,
    model: str,
    timeout: float,
) -> tuple[list[Match], list[_Passage], float]:
    """Hold the candidates against the photo: which pages fit, where, and how much it matters.

    The pages are compared in a few groups at the same time. Fewer pages per call means a
    closer look at each, and the whole takes as long as one group. Raises if no group
    answers in time; a group that fails costs only its own pages.
    """
    pages = [(n, card) for n, card in enumerate(cards, 1) if card.kind == "page"]
    passages = [(n, card) for n, card in enumerate(cards, 1) if card.kind != "page"]
    # Dealt out in turn, so every group gets strong and weak candidates.
    count = max(RERANK_GROUPS, -(-len(pages) // PAGES_PER_GROUP))
    groups = [pages[start::count] for start in range(count)]
    calls = [
        _judge(
            client, system=COMPARE_SYSTEM, notes=notes, photo_url=photo_url, model=model,
            blocks=candidate_blocks(group, images, pictures=pictures), schema=_Matches, name="matches",
        )
        for group in groups if group
    ]
    if passages:
        calls.append(_judge(
            client, notes=notes, photo_url=photo_url, model=model,
            system=PASSAGES_SYSTEM.format(passages=get_settings().knowledge_passages),
            blocks=candidate_blocks(passages, images, pictures=False), schema=_Passages, name="passages",
        ))
    tasks = [asyncio.create_task(call) for call in calls]
    done, late = await asyncio.wait(tasks, timeout=timeout)
    for task in late:
        task.cancel()
    cost, matches, chosen, problems, answered = 0.0, [], [], [], False
    for task in tasks:
        if task not in done or task.exception():
            problems.append("no answer in time" if task not in done else str(task.exception()))
            continue
        answer, paid = task.result()
        cost += paid
        if isinstance(answer, _Matches):
            answered = True
            matches += answer.matches
        else:
            chosen = answer.passages
    if problems:
        logger.warning("part of the reranking failed: %s", "; ".join(problems)[:300])
    if pages and not answered:
        raise OpenRouterError(f"the reranker did not answer: {'; '.join(problems)[:200]}")

    page_numbers, passage_numbers = {n for n, _ in pages}, {n for n, _ in passages}
    first: dict[int, Match] = {}
    for match in matches:
        if match.n in page_numbers and match.where.strip():
            first.setdefault(match.n, match)
    # Candidates are numbered in search order, so equal weights fall back to it.
    ordered = sorted(first.values(), key=lambda m: (m.fit != "fault", -m.weight, m.n))
    return ordered, [p for p in chosen if p.n in passage_numbers], cost


# ----------------------------------------------------------- the search ----


@dataclass
class Found:
    """What one review gets from the knowledge base."""

    pages: list[RetrievedChunk] = field(default_factory=list)  # for the whole team
    passages: dict[str, list[RetrievedChunk]] = field(default_factory=dict)  # per specialist
    cost_usd: float = 0.0
    lookup: dict[str, Any] = field(default_factory=dict)  # the LookUp it was searched with
    notes: list[str] = field(default_factory=list)  # what degraded, if anything
    timings_ms: dict[str, int] = field(default_factory=dict)


class Knowledge(Protocol):
    """What the pipeline needs. The tests pass versions without pictures or pages."""

    async def find(
        self, client: OpenRouterClient, *, photo_url: str, small_photo_url: str | None,
        tenant_id: str | None, objective: str | None, lookup: dict[str, Any] | None,
    ) -> Found: ...


class KnowledgeBase:
    def __init__(self, index: KnowledgeIndex, images: PageImages, *, pictures: bool = True):
        self.index = index
        self.images = images
        # False only in the tests, for the version that gets the documents as text.
        self.pictures = pictures

    def candidates(
        self, queries: list[str], vectors: list[np.ndarray] | None,
        *, weights: list[float] | None = None, tenant_id: str | None = None,
        picks: list[list[int]] | None = None,
    ) -> list[int]:
        """The rows worth a closer look: pages first, then passages for each agent.

        `picks` are the pages chosen from the list of contents, per line. The first of each
        is always a candidate: nothing else finds the rule behind a single odd item as well.
        """
        index = self.index
        most_pages = PAGE_CANDIDATES_WITH_NOTES if index.has_notes and self.pictures else PAGE_CANDIDATES
        allowed = index.visible_to(tenant_id)
        ranked = index.rank(
            queries, vectors, within=allowed & index.is_page, pictures=self.pictures, weights=weights,
            picks=picks,
        )

        chosen: list[int] = []
        for own in picks or []:
            if own and own[0] not in chosen and allowed[own[0]] and len(chosen) < most_pages:
                chosen.append(own[0])
        for standard in STANDARDS:
            if any(index.cards[row].document_id == standard for row in chosen):
                continue
            best = next((r for r in ranked if index.cards[r].document_id == standard), None)
            if best is not None:
                chosen.append(best)
        # The best page for each question on its own. Merging favours pages that match
        # many questions a little; a fault usually matches one question well. With picks
        # from the contents this found no more fitting pages, only more near-twins.
        for number in range(0 if any(picks or []) else min(len(queries), OWN_PLACE)):
            own = index.rank(
                queries[number : number + 1], vectors[number : number + 1] if vectors else None,
                within=allowed & index.is_page, pictures=self.pictures,
            )
            if own and own[0] not in chosen and len(chosen) < most_pages:
                chosen.append(own[0])
        per_document = Counter(index.cards[row].document_id for row in chosen)
        for row in ranked:
            if len(chosen) >= most_pages:
                break
            document = index.cards[row].document_id
            most = MAX_PAGES_PER_DOCUMENT if document in STANDARDS else MAX_PAGES_PER_GUIDE
            if row in chosen or per_document[document] >= most:
                continue
            chosen.append(row)
            per_document[document] += 1
        place = {row: n for n, row in enumerate(ranked)}
        chosen.sort(key=place.__getitem__)

        for perspective in Perspective:
            mask = allowed & ~index.is_page & index.for_agent(perspective.value)
            passages = index.rank(
                queries, vectors, within=mask, pictures=self.pictures, weights=weights
            )
            documents: set[str] = set()
            for row in passages:
                if len(documents) >= PASSAGE_CANDIDATES_PER_AGENT:
                    break
                # One passage a document: three from one handbook is one opinion.
                if index.cards[row].document_id not in documents and row not in chosen:
                    documents.add(index.cards[row].document_id)
                    chosen.append(row)
        return chosen

    def chunk(self, card: Card) -> RetrievedChunk:
        """A card in the shape the rest of the pipeline already speaks."""
        return RetrievedChunk(
            id=card.id, document_id=card.document_id, title=card.title,
            domain=card.agents[0] if card.agents else "creative_vm",
            authority=card.authority, content=card.content, section_path=None, page=card.page,
            rule_ids=list(card.rule_ids), distance=0.0, kind=card.kind, cite_as=list(card.cite_as),
            heading=card.heading, picture=card.picture if self.pictures else "",
            image_url=self.images.url(card.image_path, PAGE_PX) if self.pictures else None,
        )

    async def find(
        self, client: OpenRouterClient, *, photo_url: str, small_photo_url: str | None = None,
        tenant_id: str | None = None, objective: str | None = None,
        lookup: dict[str, Any] | None = None,
    ) -> Found:
        """The pages and passages for one photo. `lookup` reuses questions made earlier."""
        settings = get_settings()
        found = Found(passages={p.value: [] for p in Perspective})
        started = time.monotonic()
        if lookup:
            wanted = LookUp.model_validate(lookup)
        else:
            wanted, found.cost_usd = await look_up(
                client, photo_url=photo_url, small_photo_url=small_photo_url
            )
        found.lookup = wanted.model_dump()
        found.timings_ms["questions"] = int((time.monotonic() - started) * 1000)

        started = time.monotonic()
        queries, weights = build_queries(wanted, objective=objective)
        lines = [line for line in (*wanted.stands_out[:10], *wanted.questions[:10]) if line.strip()]
        reading = None
        if settings.knowledge_contents_search and self.pictures and self.index.has_notes and self.index.contents:
            reading = asyncio.create_task(asyncio.wait_for(
                read_contents(client, self.index, lines, model=settings.knowledge_question_model),
                timeout=settings.knowledge_contents_timeout_seconds,
            ))
        vectors: list[np.ndarray] | None = None
        before = getattr(client, "embedding_cost_usd", 0.0)
        try:
            raw = await asyncio.wait_for(
                client.embed(queries, model=settings.knowledge_embedding_model),
                timeout=settings.knowledge_embed_timeout_seconds,
            )
            vectors = [np.asarray(vector, dtype=np.float32) for vector in raw]
        except Exception as exc:  # noqa: BLE001 - the keyword search still answers
            logger.warning("embeddings unavailable (%s); keyword search only", exc or type(exc).__name__)
            found.notes.append("embeddings were unavailable; the keyword search was used alone")
        found.cost_usd += getattr(client, "embedding_cost_usd", 0.0) - before

        picks: list[list[int]] | None = None
        if reading is not None:
            try:
                picks, cost = await reading
                found.cost_usd += cost
            except Exception as exc:  # noqa: BLE001 - the other two searches still answer
                logger.warning("the list of contents could not be read: %s", exc or type(exc).__name__)
                found.notes.append("the list of contents could not be read; the other searches were used")
            found.timings_ms["contents"] = int((time.monotonic() - started) * 1000)

        rows = await asyncio.to_thread(
            self.candidates, queries, vectors, weights=weights, tenant_id=tenant_id, picks=picks
        )
        cards = [self.index.cards[row] for row in rows]
        if self.pictures:
            await self.images.load(card.image_path for card in cards)
        found.timings_ms["search"] = int((time.monotonic() - started) * 1000)

        started = time.monotonic()
        notes = "\n- ".join([wanted.display, *wanted.stands_out[:10]])
        try:
            matches, passages, cost = await rerank(
                client, photo_url=small_photo_url or photo_url, notes=notes, cards=cards,
                images=self.images, pictures=self.pictures, model=settings.knowledge_rerank_model,
                timeout=settings.knowledge_rerank_timeout_seconds,
            )
            found.cost_usd += cost
        except OpenRouterError as exc:
            logger.warning("reranker unavailable (%s); using the merged order", exc)
            found.notes.append("reranking was unavailable; the merged search order was used")
            matches = [
                Match(n=n, fit="choice", where="", weight=1)
                for n, card in enumerate(cards, 1) if card.kind == "page"
            ][: settings.knowledge_pages]
            passages = [
                _Passage(n=n, reviewer=card.agents[0])
                for n, card in enumerate(cards, 1) if card.kind != "page" and card.agents
            ]
        else:
            faults = [m for m in matches if m.fit == "fault"]
            choices = [m for m in matches if m.fit != "fault"][: settings.knowledge_choice_pages]
            matches = [*faults, *choices][: settings.knowledge_pages]
        found.timings_ms["rerank"] = int((time.monotonic() - started) * 1000)

        for match in matches:
            page = self.chunk(cards[match.n - 1])
            if where := " ".join(match.where.split()):
                page.match = FAULT + where if match.fit == "fault" else where
            found.pages.append(page)
        for passage in passages:
            own = found.passages[passage.reviewer]
            if len(own) < settings.knowledge_passages:
                own.append(self.chunk(cards[passage.n - 1]))
        logger.info(
            "knowledge: %d pages (%d with a picture), %s passages",
            len(found.pages), sum(bool(p.image_url) for p in found.pages),
            "/".join(str(len(v)) for v in found.passages.values()),
        )
        return found

    async def back_up(
        self, client: OpenRouterClient, *, issue: str, photo_url: str | None,
        tenant_id: str | None = None, known: Iterable[str] = (),
    ) -> tuple[RetrievedChunk | None, float]:
        """The page with the rule behind one planned issue, or none, and what it cost.

        `known` are the pages the review already has: the planner saw them and gave this
        issue none of them. May raise; the caller sets the time limit.
        """
        settings, index = get_settings(), self.index
        within = index.visible_to(tenant_id) & index.is_page
        for id in known:
            if id in index.row:
                within[index.row[id]] = False
        before = getattr(client, "embedding_cost_usd", 0.0)
        vectors: list[np.ndarray] | None = None
        try:
            raw = await asyncio.wait_for(
                client.embed([issue], model=settings.knowledge_embedding_model),
                timeout=settings.knowledge_issue_timeout_seconds / 3,
            )
            vectors = [np.asarray(raw[0], dtype=np.float32)]
        except Exception as exc:  # noqa: BLE001 - the keyword search still answers
            logger.warning("no embedding for an issue (%s); keywords only", exc or type(exc).__name__)
        cost = getattr(client, "embedding_cost_usd", 0.0) - before
        rows = await asyncio.to_thread(
            index.rank, [issue], vectors, within=within, pictures=self.pictures
        )
        cards = [c for c in (index.cards[row] for row in rows) if c.cite_as or c.rule_ids]
        cards = cards[:ISSUE_CANDIDATES]
        if not cards:
            return None, cost
        if self.pictures:
            await self.images.load(card.image_path for card in cards)
        answer, paid = await _judge(
            client, system=BACK_UP_SYSTEM, notes=f"The remark: {issue}", photo_url=photo_url,
            blocks=candidate_blocks(list(enumerate(cards, 1)), self.images, pictures=self.pictures),
            schema=_Backing, name="backing", model=settings.knowledge_rerank_model,
        )
        found = self.chunk(cards[answer.page - 1]) if 1 <= answer.page <= len(cards) else None
        return found, cost + paid

    async def fetch(self, ids: list[str], tenant_id: str | None) -> list[RetrievedChunk]:
        """The cards a saved review used, in the order given, with their pictures."""
        cards = [self.index.cards[self.index.row[i]] for i in ids if i in self.index.row]
        cards = [card for card in cards if card.tenant_id is None or card.tenant_id == tenant_id]
        if self.pictures:
            await self.images.load(card.image_path for card in cards)
        return [self.chunk(card) for card in cards]


# -------------------------------------------------------------- loading ----

_COLUMNS = (
    "id, document_id, title, heading, kind, page, agents, sector, authority, rule_ids, cite_as,"
    " content, picture, situations, image_path, tenant_id"
)


async def load_index(connection: AsyncConnection) -> KnowledgeIndex:
    """Read kb_cards into memory.

    Vectors come over as their binary form (`vector_send`): 4 KB each instead of the
    13 KB of their text form, which is most of the time this takes.
    """
    async with connection.cursor(row_factory=dict_row) as cursor:
        await cursor.execute(
            f"select {_COLUMNS}, vector_send(text_embedding) as text_vector,"
            " vector_send(picture_embedding) as picture_vector"
            " from public.kb_cards order by document_id, page nulls last, id"
        )
        rows = await cursor.fetchall()
        # Optional: without the table, or with an empty one, the search works as it did
        # before finder notes existed.
        notes: list[dict[str, Any]] = []
        if get_settings().knowledge_finder_notes:
            await cursor.execute("select to_regclass('public.kb_card_vectors') is not null as there")
            if (await cursor.fetchone())["there"]:
                await cursor.execute(
                    "select card_id, kind, content, vector_send(embedding) as vector"
                    " from public.kb_card_vectors order by card_id, kind, n"
                )
                notes = await cursor.fetchall()
    if not rows:
        raise LookupError("kb_cards is empty: run scripts/build_multimodal_index.py publish")
    # A few seconds of arithmetic, in a thread so that requests are still answered.
    return await asyncio.to_thread(_index_of, rows, notes)


def _index_of(rows: list[dict[str, Any]], notes: list[dict[str, Any]] | None = None) -> KnowledgeIndex:
    def vector(raw: bytes) -> np.ndarray:
        # Two 2-byte integers (dimensions, unused), then big-endian 4-byte floats.
        return np.frombuffer(raw, dtype=">f4", offset=4).astype(np.float32)

    cards, text, picture, picture_rows = [], [], [], []
    for number, row in enumerate(rows):
        text.append(vector(row.pop("text_vector")))
        if (raw := row.pop("picture_vector")) is not None:
            picture.append(vector(raw))
            picture_rows.append(number)
        row["id"] = str(row["id"])
        row["tenant_id"] = str(row["tenant_id"]) if row["tenant_id"] else None
        cards.append(Card(**row))
    note_vectors, note_rows = [], []
    row_of = {card.id: number for number, card in enumerate(cards)}
    for note in notes or []:
        number = row_of.get(str(note["card_id"]))
        if number is None:
            continue
        if note["kind"] == "notes":
            cards[number].notes = note["content"]
        else:
            cards[number].asks.append(note["content"])
        note_vectors.append(vector(note["vector"]))
        note_rows.append(number)
    return KnowledgeIndex(
        cards, np.stack(text),
        np.stack(picture) if picture else np.zeros((0, text[0].size), dtype=np.float32),
        np.array(picture_rows, dtype=np.int64),
        np.stack(note_vectors) if note_vectors else None,
        np.array(note_rows, dtype=np.int64) if note_rows else None,
    )


async def _load() -> KnowledgeBase:
    from vmlab import storage
    from vmlab.tenancy.session import service_session

    started = time.monotonic()
    async with service_session() as connection:
        index = await load_index(connection)
    bucket = storage.for_settings(bucket=get_settings().knowledge_bucket)
    logger.info(
        "knowledge index loaded: %d cards, %d pages, %.1fs",
        len(index.cards), int(index.is_page.sum()), time.monotonic() - started,
    )
    return KnowledgeBase(index, PageImages(bucket.get))


_loading: asyncio.Task[KnowledgeBase] | None = None


async def shared_knowledge(timeout: float | None = None) -> KnowledgeBase:
    """The one copy this process uses. Raises if it cannot load, or not within `timeout`.

    The first caller starts the load, which the API does at start-up, and everyone
    shares it. Giving up waiting does not stop it: the next review finds it further on
    or done. A failed load is not remembered, so the next review tries again.
    """
    global _loading
    if _loading is None or (_loading.done() and (_loading.cancelled() or _loading.exception())):
        _loading = asyncio.create_task(_load())
    return await asyncio.wait_for(asyncio.shield(_loading), timeout)


def knowledge_loaded() -> bool:
    return bool(_loading and _loading.done() and not _loading.cancelled() and not _loading.exception())


def finder_notes_loaded() -> bool:
    """Whether the improved search is the one in use (reported by /health/db)."""
    return knowledge_loaded() and _loading.result().index.has_notes


def forget_shared_knowledge() -> None:
    """Drop the loaded copy (tests, and after the index is published again)."""
    global _loading
    _loading = None


async def fetch_saved(
    connection: AsyncConnection, ids: list[str], tenant_id: str | None
) -> list[RetrievedChunk]:
    """What a saved review used, whichever search it came from, pictures included."""
    from vmlab.retrieval.retriever import Retriever

    chunks = await Retriever(connection).fetch(ids, tenant_id)
    if missing := [i for i in ids if i not in {chunk.id for chunk in chunks}]:
        try:
            knowledge = await shared_knowledge(get_settings().knowledge_load_timeout_seconds)
            chunks = [*await knowledge.fetch(missing, tenant_id), *chunks]
        except Exception:  # noqa: BLE001 - a revision can still be made from the rest
            logger.warning("could not load the pages this review used", exc_info=True)
    return chunks
