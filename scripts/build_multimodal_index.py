"""Build the multimodal knowledge index, then publish it to Supabase.

    python scripts/build_multimodal_index.py pages      # pictures and descriptions
    python scripts/build_multimodal_index.py cut        # cut the pictures again (free)
    python scripts/build_multimodal_index.py passages   # copy the other text passages
    python scripts/build_multimodal_index.py finders    # a second look: more ways to find a page
    python scripts/build_multimodal_index.py embed      # OpenAI embeddings for all of it
    python scripts/build_multimodal_index.py publish    # write it to Supabase
    python scripts/build_multimodal_index.py publish-notes  # only what `finders` made
    python scripts/build_multimodal_index.py status

Everything is kept in data/multimodal/ (never in git: it is made from the client's
confidential documents) and every step can be run again: finished work is skipped.

Pages of the client's five VM Lab standards, the Retail Institute study, two
small-retailer guides and the figure pages of the research papers become picture
cards. Every other active passage is copied from kb_chunks and embedded again,
because vectors from two models cannot be compared.

`publish` needs db/migrations/0011_multimodal_knowledge.sql and 0012_card_vectors.sql
applied first. It only writes to kb_cards, kb_card_vectors and the kb-pages bucket;
kb_chunks and kb_documents are read, never changed.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import sys
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

import httpx
import numpy as np

from spend import ROOT, MeteredClient, spent

from vmlab.config import get_settings  # noqa: E402 - spend puts apps/api on the path
from vmlab.ingestion import visual
from vmlab.models.openrouter import OpenRouterError

CLIENT = ROOT.parent
OUT = ROOT / "data" / "multimodal"
PAGES = OUT / "pages"
PAGE_CARDS = OUT / "page_cards.jsonl"
PASSAGES = OUT / "passages.jsonl"
VECTORS = OUT / "vectors.npz"
FINDERS = OUT / "finder_notes.jsonl"
DESCRIBE_MODEL = "openai:gpt-6.1-terra"

# A card keeps its id when the index is rebuilt, so a saved review still points at
# the page it used.
NAMESPACE = uuid.UUID("7d0f6c1e-4a0b-5b7e-9a53-0b6f2f1c9e11")


def span(*parts: int | tuple[int, int]) -> list[int]:
    pages: list[int] = []
    for part in parts:
        pages += [part] if isinstance(part, int) else range(part[0], part[1] + 1)
    return list(pages)


@dataclass
class Source:
    document_id: str  # as in kb_documents
    path: str
    short: str  # how a reader is told where a point comes from
    pages: list[int]
    # Line drawings and tables have no solid area to cut out: show the whole page.
    whole_page: bool = False
    # Whether the page cards stand in for all of this document's text passages.
    replaces_passages: bool = True
    authority: str = "canonical"


RAG = "new-docs-for-rag/"
NEW = "new-docs/"
DECKS = "RVMLab_extracted/R.VMLab/VM Display /"

SOURCES = [
    # Left out of the standards: covers, contents, and the pages on datasets, AI
    # training and evaluation. VM-002's "AI assessment" pages are folded into the
    # page before them (see `_extra_text`).
    Source("VMLAB-VM-001", RAG + "VM_Lab_VM-001_Illustrated_Standards_v2.1.pdf", "VM-001",
           span((3, 30), 36)),
    Source("VMLAB-VM-002", RAG + "VM_Lab_VM-002_Stock_Forward_and_Gap_Management_v1.2.pdf", "VM-002",
           span(2, 3, *range(4, 26, 2), 26, (31, 36))),
    Source("VMLAB-VM-003", RAG + "VM_Lab_VM-003_Product_Alignment_v1.0.pdf", "VM-003", span((3, 50))),
    Source("VMLAB-VM-004", RAG + "VM_Lab_VM-004_Colour_Strategy_v1.2_Colour_Harmony.pdf", "VM-004",
           span((2, 26), (28, 88), 95, 96)),
    Source("VMLAB-VM-005", RAG + "VM_Lab_VM-005_v2.2_Photographic_Training_Edition.pdf", "VM-005",
           span((6, 67), (74, 105), (113, 123), (128, 157))),
    Source("research-retail-institute-2023-overload",
           NEW + "retail-overload---confusion-in-the-shopping-experience.pdf",
           "Retail overload study", span((3, 30)), authority="guidance"),
    Source("research-vm-guide-small-retailers",
           RAG + "Visual-Merchanising-A-Guide-for-Small-Retailers.pdf", "Small retailers guide",
           span((15, 21), (23, 33), (35, 59)), whole_page=True, authority="guidance"),
    Source("shops-that-shine-guide-to-visual-merchandising",
           DECKS + "shops-that-shine-guide-to-visual-merchandising.pdf", "Shops that shine",
           span((3, 31)), authority="guidance"),
]

# Figures and tables only; the papers' text stays in as passages.
_PAPERS = {
    "research-chuang-2015-osa-audits": ("ssrn_id3116669_code634979.pdf", "Chuang 2015",
                                        [8, 9, 11, 12, 14, 17, 18, 21, 22]),
    "research-endcap-location-sales": ("content.pdf", "Endcap location study", [3, 8, 11, 15, 17, 19, 20]),
    "research-fitting-room-traffic": ("ssrn_id3378837_code2326794.pdf", "Fitting room study",
                                      [2, 8, 12, 13, 15, 16, 17, 19, 24, 25, 26, 27]),
    "research-flagships-visual-merchandising": (
        "content (1).pdf", "Flagship store study",
        span((9, 11), (37, 39), 47, (52, 54), 56, 58, 59, (61, 64), 68, 69, 71, 72, 77)),
    "research-florea-2025-fashion-vm-layout": ("jtaer-20-00040.pdf", "Florea 2025",
                                               [12, 14, 15, 16, 17, 18]),
    "research-hm-flagship-emotional-stimuli": ("document_2_.pdf", "H&M flagship study", [7, 8, 9, 11]),
    "research-impulse-buying-determinants": ("Determinants_of_Impulse_Buying_Behaviour_of_Consum.pdf",
                                             "Impulse buying study", [8, 9, 10]),
    "research-kim-2012-human-factors": ("KimandKim2012.pdf", "Kim & Kim 2012", [4]),
    "research-kim-2020-mental-imagery": ("2020_KimKimYooPark_IJRDM.pdf", "Kim 2020", [8, 10, 13, 14]),
    "research-musalem-shelf-position": (
        "5199344.pdf", "Musalem shelf position study",
        [11, 13, 15, 16, 17, 21, 22, 24, 29, 30, 33, 34, 35, 36, 37]),
    "research-pak-promo-display-skus": ("ssrn_id3506709_code617694.pdf", "Pak promotional display study",
                                        [8, 15, *range(20, 32)]),
    "research-product-placement-experiments": ("ssrn_id3288604_code3242128.pdf", "Product placement study",
                                               [22, 24, *range(34, 40)]),
    "research-ranjan-layout-planning": (
        "Ranjan_rochester_0188E_11446.pdf", "Ranjan layout study",
        [31, 35, 37, 38, 39, 40, 41, 44, 45, 49, 50, 51, 52, 53, 56, 58, 59, 61, 62, 63]),
    "research-streicher-2026-aisle-crowding": ("pone.0346492.pdf", "Streicher 2026", [6, 11]),
    "research-thomas-stranger-influence": ("TheInfluenceofStrangerInteractions.pdf", "Thomas stranger study",
                                           [7, 9, 11, 15, 21, 23, 24, 25, 26, 32]),
    "research-bohl-2012-store-atmosphere": ("CMT_2012-1.pdf", "Bohl 2012", [4]),
}
SOURCES += [
    Source(doc, NEW + name, short, pages, whole_page=True, replaces_passages=False, authority="guidance")
    for doc, (name, short, pages) in _PAPERS.items()
]
REPLACED = {source.document_id for source in SOURCES if source.replaces_passages}


@dataclass
class CardRow:
    """One row of kb_cards, as kept on disk between steps."""

    id: str
    document_id: str
    title: str
    heading: str
    kind: str  # page | passage
    page: int | None
    agents: list[str]
    sector: str
    authority: str
    rule_ids: list[str]
    cite_as: list[str]  # what a finding may cite for this card
    content: str
    picture: str = ""
    situations: list[str] = field(default_factory=list)
    image_path: str | None = None


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line]


def _rest() -> httpx.Client:
    """Read-only use of Supabase's REST API with the server key."""
    s = get_settings()
    key = s.supabase_service_role_key
    return httpx.Client(
        base_url=f"{s.supabase_url}/rest/v1",
        headers={"apikey": key, "Authorization": f"Bearer {key}"}, timeout=60,
    )


# ---------------------------------------------------------------- pages ----


def _extra_text(source: Source, page: int, texts: list[str]) -> str:
    """VM-002 puts each sector's exceptions on the page after its pictures."""
    if source.document_id == "VMLAB-VM-002" and 4 <= page <= 24 and page % 2 == 0:
        following = visual.clean_page_text(texts[page])
        found = re.search(r"Intentional exception\n(.+)", following, re.S)
        return "\nIntentional exception\n" + found.group(1).strip() if found else ""
    return ""


async def build_pages() -> None:
    PAGES.mkdir(parents=True, exist_ok=True)
    titles = {
        row["document_id"]: row["title"]
        for row in _rest().get("/kb_documents", params={"select": "document_id,title"}).json()
    }
    done = {(row["document_id"], row["page"]) for row in read_jsonl(PAGE_CARDS)}
    texts = {s.document_id: visual.page_texts(str(CLIENT / s.path)) for s in SOURCES}
    todo = [(s, p) for s in SOURCES for p in s.pages if (s.document_id, p) not in done]
    print(f"{len(done)} pages done, {len(todo)} to go; spent so far ${spent():.2f}")

    gate = asyncio.Semaphore(32)
    failed: list[str] = []

    async def one(client: MeteredClient, source: Source, page: int) -> None:
        async with gate:
            raw = texts[source.document_id][page - 1]
            text = visual.clean_page_text(raw) + _extra_text(source, page, texts[source.document_id])
            image = await asyncio.to_thread(visual.render_page, str(CLIENT / source.path), page)
            try:
                notes, _ = await visual.describe_page(
                    client, page=image, text=text,
                    document=titles.get(source.document_id, source.short), model=DESCRIBE_MODEL,
                )
            except Exception as exc:  # noqa: BLE001 - reported at the end, run again to fill in
                failed.append(f"{source.short} p{page}: {type(exc).__name__} {str(exc)[:120]}")
                return
            cut = visual.cut_picture(image, whole_page=source.whole_page) if notes.picture else None
            name = f"{source.document_id}/p{page:03d}.jpg"
            if cut is not None:
                (PAGES / name).parent.mkdir(parents=True, exist_ok=True)
                (PAGES / name).write_bytes(visual.jpeg(cut))
            rules = visual.heading_rule_ids(raw) if source.short.startswith("VM-") else []
            card = CardRow(
                id=str(uuid.uuid5(NAMESPACE, f"{source.document_id}#p{page}")),
                document_id=source.document_id,
                title=titles.get(source.document_id, source.short),
                heading=notes.name, kind="page", page=page,
                agents=list(dict.fromkeys(notes.agents)), sector=notes.sector,
                authority=source.authority, rule_ids=rules,
                cite_as=rules or [f"{source.short} p{page}"],
                content=text[:6000], picture=notes.picture, situations=notes.situations[:6],
                image_path=name if cut is not None else None,
            )
            with PAGE_CARDS.open("a") as handle:
                handle.write(json.dumps({**asdict(card), "useful": notes.useful}) + "\n")

    async with MeteredClient("index: describing pages", flex=True) as client:
        client.store_every_prompt = False
        await asyncio.gather(*(one(client, source, page) for source, page in todo))
    print(f"{len(read_jsonl(PAGE_CARDS))} pages described; failed: {failed or 'none'}")


def _cut_one(job: tuple[str, int, bool, str]) -> int:
    path, page, whole, name = job
    cut = visual.cut_picture(visual.render_page(path, page), whole_page=whole)
    (PAGES / name).write_bytes(visual.jpeg(cut))
    return cut.width * cut.height


def cut_again() -> None:
    """Cut every page picture again after a change to the cropping. No model calls."""
    from concurrent.futures import ProcessPoolExecutor

    sources = {s.document_id: s for s in SOURCES}
    jobs = []
    for row in read_jsonl(PAGE_CARDS):
        if row["image_path"] and row["useful"]:
            source = sources[row["document_id"]]
            jobs.append((str(CLIENT / source.path), row["page"], source.whole_page, row["image_path"]))
    with ProcessPoolExecutor(10) as pool:
        areas = list(pool.map(_cut_one, jobs, chunksize=8))
    print(f"{len(areas)} pictures cut, average {sum(areas) / len(areas) / 1e6:.2f} megapixels")


# -------------------------------------------------- more ways to find a page ----


def similar_pages(pages: list[dict], vectors: np.ndarray, most: int = 5, least: float = 0.8) -> dict[str, list[dict]]:
    """For each page, the pages whose picture descriptions are close to its own."""
    unit = vectors / np.linalg.norm(vectors, axis=1, keepdims=True)
    close = unit @ unit.T
    np.fill_diagonal(close, -1)
    out = {}
    for row, page in enumerate(pages):
        best = [int(n) for n in np.argsort(-close[row])[:most] if close[row, n] >= least]
        out[page["id"]] = [pages[n] for n in best]
    return out


async def build_finders() -> None:
    """Details, what sets a page apart and the questions it answers, for every useful page."""
    pages = [card for card in load_cards() if card["kind"] == "page"]
    with np.load(VECTORS) as saved:
        picture_rows = [int(r) for r in saved["picture_rows"]]
        similar = similar_pages([pages[r] for r in picture_rows], saved["picture"])
    sources = {s.document_id: s for s in SOURCES}
    done = {row["id"] for row in read_jsonl(FINDERS)}
    todo = [card for card in pages if card["id"] not in done]
    print(f"{len(done)} done, {len(todo)} to go; {sum(bool(v) for v in similar.values())} pages have a close "
          f"neighbour; spent so far ${spent():.2f}")
    gate, failed = asyncio.Semaphore(32), []

    async with MeteredClient("round 2: finder notes", flex=True) as client:
        client.store_every_prompt = False

        async def one(card: dict) -> None:
            async with gate:
                image = await asyncio.to_thread(
                    visual.render_page, str(CLIENT / sources[card["document_id"]].path), card["page"])
                for attempt in range(2):
                    try:
                        notes, _ = await visual.finder_notes(
                            client, page=image, text=card["content"], document=card["title"], model=DESCRIBE_MODEL,
                            similar=[f"{o['heading']}. {' '.join(o['content'].split())[:260]}"
                                     for o in similar.get(card["id"], [])],
                        )
                        break
                    except Exception as exc:  # noqa: BLE001 - reported at the end, run again to fill in
                        if attempt:
                            failed.append(f"{card['cite_as'][0]}: {type(exc).__name__} {str(exc)[:120]}")
                            return
                with FINDERS.open("a") as handle:
                    handle.write(json.dumps({"id": card["id"], **notes.model_dump()}) + "\n")

        await asyncio.gather(*(one(card) for card in todo))
    print(f"{len(read_jsonl(FINDERS))} pages with finder notes; failed: {failed or 'none'}")


# ------------------------------------------------------------- passages ----


# Short names a reader can recognise, for documents whose title is a file name or a
# whole sentence. Papers with picture cards use the same short name as their cards.
_SHORT = {
    "content": "Market basket study", "vol-2_issue-3": "IJRCM journal",
    "sensors-15-21114": "Planogram sensor study", "Principles-Retailing-Course-Taster": "Principles of Retailing",
    "research-btec-l2-retailers-spec": "BTEC retailer specification",
    "research-tfl-retail-design-standards": "TfL retail design standards",
    "research-psychology-behind-consumer": "Consumer behaviour review 2023",
    "research-mutoni-psychology-consumer": "Mutoni consumer behaviour study",
    "research-argo-2005-social-presence": "Argo 2005", "research-chandon-2009-shelf-facings": "Chandon 2009",
    "research-ecr-optimal-shelf-availability": "ECR Europe shelf availability",
    "research-psych-aspects-decision-making": "Consumer decision study",
    "K-MeansClustering-BasedMarketBasketAnalysis-U.K.OnlineE-CommerceRetailerIEEEPublished": "Basket analysis study",
    **{document_id: short for document_id, (_, short, _) in _PAPERS.items()},
}


def _passage_label(document_id: str, authority: str, page: int | None) -> list[str]:
    """What a finding may cite for a passage that carries no rule number.

    Nothing for illustrative material: handbooks and other brands' guideline decks
    inform the reviewers and are never named as a source, as it has always been.
    """
    if authority == "illustrative":
        return []
    if found := re.search(r"VMLAB-(KB-[\w.]+)", document_id):
        name = found.group(1)
    elif found := re.match(r"VMlab_Document_(\d+)", document_id):
        name = f"Document {found.group(1)}"
    else:
        name = _SHORT.get(document_id) or document_id
    return [f"{name} p{page}" if page else name]


def copy_passages() -> None:
    rest = _rest()
    documents = {
        row["id"]: row
        for row in rest.get("/kb_documents", params={"select": "id,document_id,title"}).json()
    }
    rows: list[dict] = []
    while True:
        batch = rest.get(
            "/kb_chunks",
            params={
                "select": "id,kb_document_id,domain,authority,section_path,page,rule_ids,content,scope",
                "validity_status": "eq.active", "order": "id", "limit": 1000, "offset": len(rows),
            },
        ).json()
        rows += batch
        if len(batch) < 1000:
            break
    if any(row["scope"] != "universal" for row in rows):
        raise SystemExit("a tenant's private passage is in kb_chunks; this script copies shared ones only")
    cards = []
    for row in rows:
        document = documents[row["kb_document_id"]]
        if document["document_id"] in REPLACED:
            continue
        rules = row["rule_ids"] or []
        cards.append(
            CardRow(
                id=str(uuid.uuid5(NAMESPACE, f"passage#{row['id']}")),
                document_id=document["document_id"], title=document["title"],
                heading=row["section_path"] or "", kind="passage", page=row["page"],
                # `system` passages describe how an AI should score; no reviewer needs them.
                agents=[row["domain"]] if row["domain"] != "system" else [],
                sector="any", authority=row["authority"], rule_ids=rules,
                cite_as=rules or _passage_label(document["document_id"], row["authority"], row["page"]),
                content=row["content"],
            )
        )
    PASSAGES.write_text("".join(json.dumps(asdict(card)) + "\n" for card in cards))
    print(f"{len(rows)} active passages, {len(cards)} copied, {len(rows) - len(cards)} replaced by page cards")


# ----------------------------------------------------------- embeddings ----


def load_cards() -> list[dict]:
    """Every card that goes into the index, picture cards first, in a fixed order."""
    pages = [row for row in read_jsonl(PAGE_CARDS) if row.pop("useful")]
    pages.sort(key=lambda row: (row["document_id"], row["page"]))
    return pages + read_jsonl(PASSAGES)


def text_to_embed(card: dict) -> str:
    """The card's own words. Never the picture description: Text only must not see it."""
    sector = "" if card["sector"] == "any" else f" ({card['sector']})"
    head = f"{card['title']}{sector}" if card["kind"] == "passage" else f"{card['heading']}{sector}"
    return f"{head}\n{card['content']}"[:7000]


def picture_to_embed(card: dict) -> str:
    return f"{card['heading']}\n{card['picture']}\n" + "\n".join(card["situations"])


def finder_texts(cards: list[dict]) -> list[tuple[int, str, int, str, str]]:
    """(row of the card, kind, number, what is stored, what is embedded) per finder note."""
    notes = {row["id"]: row for row in read_jsonl(FINDERS)}
    out = []
    for row, card in enumerate(cards):
        if own := notes.get(card["id"]):
            text = f"{own['apart']}\n{own['details']}".strip()
            out.append((row, "notes", 0, text, f"{card['heading']}\n{text}"))
            out += [(row, "question", n, q, q) for n, q in enumerate(own["questions"][:8])]
    return out


async def embed_all() -> None:
    cards = load_cards()
    picture_rows = [row for row, card in enumerate(cards) if card["picture"]]
    texts = [text_to_embed(c) for c in cards] + [picture_to_embed(cards[r]) for r in picture_rows]
    cut = len(texts)
    finders = finder_texts(cards)
    texts += [embedded for *_, embedded in finders]

    # Vectors are kept by the text they came from, so a rebuild embeds only what changed.
    store = OUT / "embedded.npz"
    known: dict[str, np.ndarray] = {}
    if store.exists():
        with np.load(store) as saved:
            known = dict(zip(saved["keys"].tolist(), saved["vectors"], strict=True))
    keys = [hashlib.sha256(text.encode()).hexdigest() for text in texts]
    missing = [(key, text) for key, text in dict(zip(keys, texts, strict=True)).items() if key not in known]
    print(f"{len(texts)} texts, {len(missing)} to embed, {sum(len(t) for _, t in missing) / 1e6:.1f}M characters")

    model = get_settings().knowledge_embedding_model
    # The key allows a limited number of tokens a minute, so more at once only waits.
    gate = asyncio.Semaphore(3)

    async with MeteredClient("index: embeddings") as client:

        async def batch(part: list[tuple[str, str]]) -> None:
            async with gate:
                for attempt in range(6):
                    try:
                        vectors = await client.embed([text for _, text in part], model=model)
                        break
                    except OpenRouterError:
                        if attempt == 5:
                            raise
                        await asyncio.sleep(10)
                for (key, _), vector in zip(part, vectors, strict=True):
                    known[key] = np.asarray(vector, dtype=np.float32)

        try:
            await asyncio.gather(*(batch(missing[i : i + 64]) for i in range(0, len(missing), 64)))
        finally:
            if known:
                np.savez(store, keys=np.array(list(known)), vectors=np.stack(list(known.values())))

    matrix = np.stack([known[key] for key in keys])
    np.savez(
        VECTORS, ids=np.array([c["id"] for c in cards]), text=matrix[: len(cards)],
        picture=matrix[len(cards) : cut], picture_rows=np.array(picture_rows, dtype=np.int32),
        notes=matrix[cut:], notes_rows=np.array([row for row, *_ in finders], dtype=np.int32),
    )
    print(f"index: {len(cards)} cards, {len(picture_rows)} with a picture description, {len(finders)} finder notes; spent ${spent():.2f}")


# -------------------------------------------------------------- publish ----


async def publish() -> None:
    """Write the page pictures and the cards to Supabase. Safe to run again."""
    s = get_settings()
    await publish_pictures()
    publish_cards(s.database_url)


async def publish_pictures() -> None:
    s = get_settings()
    cards = load_cards()
    paths = sorted({card["image_path"] for card in cards if card["image_path"]})
    headers = {"apikey": s.supabase_service_role_key, "Authorization": f"Bearer {s.supabase_service_role_key}"}
    gate = asyncio.Semaphore(16)
    async with httpx.AsyncClient(timeout=60, headers=headers) as http:

        async def upload(path: str) -> None:
            async with gate:
                for attempt in range(3):
                    try:
                        answer = await http.post(
                            f"{s.supabase_url}/storage/v1/object/{s.knowledge_bucket}/{path}",
                            content=(PAGES / path).read_bytes(),
                            headers={"Content-Type": "image/jpeg", "x-upsert": "true"},
                        )
                        answer.raise_for_status()
                        return
                    except httpx.HTTPError:
                        if attempt == 2:
                            raise
                        await asyncio.sleep(1 + attempt)

        await asyncio.gather(*(upload(path) for path in paths))
    print(f"{len(paths)} page pictures in the private bucket {s.knowledge_bucket}")


def _as_vector(row: np.ndarray) -> str:
    return "[" + ",".join(f"{value:.7g}" for value in row) + "]"


def _copy_notes(cursor, cards: list[dict]) -> int:
    """The finder notes of `cards`, whose rows are in the database already."""
    with np.load(VECTORS) as saved:
        notes, notes_rows = saved["notes"], saved["notes_rows"].tolist()
    finders = finder_texts(cards)
    if notes_rows != [row for row, *_ in finders]:
        raise SystemExit("the vectors were made from other finder notes: run `embed` first")
    with cursor.copy("copy public.kb_card_vectors (card_id, kind, n, content, embedding) from stdin") as copy:
        for (row, kind, n, content, _), values in zip(finders, notes, strict=True):
            copy.write_row((cards[row]["id"], kind, n, content, _as_vector(values)))
    return len(finders)


def publish_notes(database_url: str) -> None:
    """Only the finder notes. Cards and pictures stay as they are; all or nothing."""
    import psycopg

    cards = load_cards()
    with psycopg.connect(database_url, connect_timeout=15, prepare_threshold=None) as connection:
        with connection.cursor() as cursor:
            cursor.execute("select id::text, content from public.kb_cards where tenant_id is null")
            there = dict(cursor.fetchall())
            if there != {card["id"]: card["content"] for card in cards}:
                raise SystemExit("the database holds other cards than the ones these notes are about: run `publish`")
            cursor.execute("delete from public.kb_card_vectors")
            print(f"kb_card_vectors: {_copy_notes(cursor, cards)} rows; {len(there)} cards left as they were")


def publish_cards(database_url: str) -> None:
    import psycopg

    cards = load_cards()
    with np.load(VECTORS) as saved:
        ids, text, picture = saved["ids"].tolist(), saved["text"], saved["picture"]
        picture_of = {int(row): n for n, row in enumerate(saved["picture_rows"])}
    if ids != [card["id"] for card in cards]:
        raise SystemExit("the vectors were made from other cards: run `embed` first")

    with psycopg.connect(database_url, connect_timeout=15, prepare_threshold=None) as connection:
        with connection.cursor() as cursor:
            # All or nothing: the live API never loads half an index.
            cursor.execute("delete from public.kb_cards where tenant_id is null")
            with cursor.copy(
                "copy public.kb_cards (id, document_id, title, heading, kind, page, agents, sector,"
                " authority, rule_ids, cite_as, content, picture, situations, image_path,"
                " text_embedding, picture_embedding) from stdin"
            ) as copy:
                for row, card in enumerate(cards):
                    copy.write_row((
                        card["id"], card["document_id"], card["title"], card["heading"], card["kind"],
                        card["page"], card["agents"], card["sector"], card["authority"],
                        card["rule_ids"], card["cite_as"], card["content"], card["picture"],
                        card["situations"], card["image_path"], _as_vector(text[row]),
                        _as_vector(picture[picture_of[row]]) if row in picture_of else None,
                    ))
            _copy_notes(cursor, cards)
            cursor.execute("select count(*), count(picture_embedding), count(image_path) from public.kb_cards")
            print("kb_cards: %d cards, %d with a picture description, %d with a picture" % cursor.fetchone())


def status() -> None:
    rows = read_jsonl(PAGE_CARDS)
    useful = [row for row in rows if row["useful"]]
    print(f"pages described {len(rows)} of {sum(len(s.pages) for s in SOURCES)}, useful {len(useful)}, "
          f"with a picture {sum(bool(r['image_path']) for r in useful)}")
    for source in SOURCES:
        mine = [r for r in rows if r["document_id"] == source.document_id]
        print(f"  {source.short:32} {len(mine):4} described, {sum(r['useful'] for r in mine):4} useful, "
              f"{sum(bool(r['image_path']) and r['useful'] for r in mine):4} with a picture")
    size = sum(p.stat().st_size for p in PAGES.rglob("*.jpg")) / 1e6 if PAGES.exists() else 0
    print(f"pictures {size:.1f} MB; passages {len(read_jsonl(PASSAGES))}; spent ${spent():.2f}")


if __name__ == "__main__":
    step = sys.argv[1] if len(sys.argv) > 1 else "status"
    if step == "pages":
        asyncio.run(build_pages())
    elif step == "finders":
        asyncio.run(build_finders())
    elif step == "cut":
        cut_again()
    elif step == "passages":
        copy_passages()
    elif step == "embed":
        asyncio.run(embed_all())
    elif step == "publish":
        asyncio.run(publish())
    elif step == "publish-notes":
        publish_notes(get_settings().database_url)
    status()
