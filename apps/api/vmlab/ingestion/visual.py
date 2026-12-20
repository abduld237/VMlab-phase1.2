"""Turn document pages into picture cards for the multimodal index.

One card per page. The knowledge base before this held text only: passages of
about 3,500 characters that ran several rules together and dropped every picture.
In the client's VM Lab standards one page is one rule with its own good and poor
example, so the page is the natural unit.

A card holds the page's text, the picture cut out of the page, and a description
of that picture written by a vision model. The description is what makes the
picture searchable: OpenAI has no image embedding model (checked 2026-12-19), and
the client's VM-002 page 28 asks for the same design -- "Index rules and image
captions together; store full-resolution images separately."

Used by scripts/build_multimodal_index.py only. The deployed API reads the result
from the database and never opens a document.
"""

from __future__ import annotations

import base64
import io
import re
import subprocess
from typing import Literal

import numpy as np
from PIL import Image
from pydantic import BaseModel, Field, ValidationError

from vmlab.models.openrouter import OpenRouterClient, OpenRouterError, strict_schema

# Sharp enough to tell a shirt front from its back in pictures printed 8 cm wide,
# and small enough that a page costs an agent 150 to 550 tokens.
PAGE_DPI = 100

Agent = Literal["creative_vm", "retail_psychology", "commercial"]
SECTORS = (
    "any", "fashion", "home", "kitchenware", "grocery", "beauty", "pharmacy",
    "footwear", "diy", "electronics", "furniture", "jewellery",
)


# ------------------------------------------------------------- page text ----

# Lines that repeat on every page and say nothing about a display.
_NOISE = re.compile(
    r"""^(
        VM\ LAB\ /.*
      | Version\ \d.*\|.*
      | DEVELOPMENT\ DRAFT.*
      | Controlled\ schematic.*
      | Illustrative\ schematic.*
      | objective\ applies\.
      | Synthetic\ (illustration|photographic|panel).*
      | Top-down\ schematic.*
      | Context\ labels\ are.*
      | changes\ reflect\ depth;.*
      | presentation\ line\.
      | ingestion\.
      | Evidence\ class:.*
      | Source:\ User-supplied.*
      | range\ item;\ X\ =.*
      | appearance\.
      | .{1,2}
      | \d{1,3}
    )$""",
    re.VERBOSE | re.IGNORECASE,
)

# The standards were written to train an AI as much as to guide a shop: "mark not
# assessable rather than guessing", "request a clearer view", "confirm with the
# catalogue". Read as advice, those lines had the agents telling shops to check
# things instead of change them, so the sections that hold them are left out.
_DROP_SECTIONS = re.compile(
    r"""^(
        AI\ assessment | AI\ evidence | AI\ task | Expected\ AI\ (behaviour|output)
      | Expected\ (output|response) | Annotation\ instructions | Insufficient\ evidence
      | Evidence\ to\ locate | E\ /\ Evidence\ sufficiency | Cross-reference | Boundary
      | Evidence | Control | Decision\ standard | Agent\ (ownership|coordination)
      | Assessment(?=:\ the\ left) | Capture\ task | Primary\ owner | Commercial\ interpretation
      | Commercial\ objective
    )\b\s*(?=[:—-]|$)""",
    re.VERBOSE,
)
# Any of these starts a section worth keeping, which also ends a dropped one.
_KEEP_SECTIONS = re.compile(
    r"""^(
        Purpose | Observable\ evidence | Exceptions?(\ and\ uncertainty)? | Corrective\ action
      | Action | Assessment | Operational\ rule.* | Required\ evidence.* | Training\ scenario.*
      | Principle | Valid\ exception.* | Execution\ standard | Preferred\ approach
      | Context\ /\ exception | Visible\ technique | AI\ learning\ objective
      | [A-D]\ /\ .* | Correct\ execution | Poor\ execution | Partial\ execution | Stock\ gap
      | Intentional\ exception | Candidate\ hierarchy | Example | VISUAL\ REFERENCE.*
      | Scenario\ .* | [A-D]\ (Baseline|Contextual|Alternative|Competing).*
    )\s*(?=[:—-]|$)""",
    re.VERBOSE,
)


def _is_diagram_label(line: str) -> bool:
    """"Pans Pans Pots Pots Pans": words lifted off a drawing, not a sentence."""
    words = line.split()
    return 2 <= len(words) <= 30 and len(set(words)) / len(words) < 0.7 and "." not in line


def clean_page_text(text: str) -> str:
    """The page's own guidance, without running headers or notes to AI engineers."""
    kept: list[str] = []
    dropping = False
    for raw in text.splitlines():
        line = re.sub(r"\s+", " ", raw).strip()
        if not line or _NOISE.match(line) or _is_diagram_label(line):
            continue
        if _DROP_SECTIONS.match(line):
            dropping = True
            continue
        if _KEEP_SECTIONS.match(line):
            dropping = False
        if not dropping:
            kept.append(line)
    cleaned = "\n".join(kept)
    # Labels that mean something to the author and nothing to a shop.
    for old, new in (
        (" / M - proposed methodology", ""), (" / synthetic", ""), ("Required evidence / V", "Look for"),
        ("AI learning objective", "Look for"), (" / PROPOSED STANDARD", ""), (" / RULE CARD", ""),
        (" / CORE RULE", ""), ("RULE LIBRARY / ", ""), (" / VERSION 2.0 / CREATIVE EXTENSION", ""),
    ):
        cleaned = cleaned.replace(old, new)
    return cleaned.strip()


# The identifier in a page's heading, not one it cross-references further down.
_RULE_ID = re.compile(r"VM-\d{3}(?:-S?\d{2}|\.[A-Z]?\d{2})")


def heading_rule_ids(text: str, lines: int = 8) -> list[str]:
    top = [line for line in text.splitlines() if line.strip()][:lines]
    return list(dict.fromkeys(_RULE_ID.findall(" ".join(top))))


def page_texts(pdf: str) -> list[str]:
    """Text of every page, in order, with the page layout's reading order."""
    out = subprocess.run(
        ["pdftotext", "-layout", pdf, "-"], capture_output=True, text=True, check=True
    ).stdout
    return out.split("\f")[:-1]


# ---------------------------------------------------------- page pictures ----


def render_page(pdf: str, page: int, dpi: int = PAGE_DPI) -> Image.Image:
    png = subprocess.run(
        ["pdftoppm", "-r", str(dpi), "-f", str(page), "-l", str(page), "-png", pdf],
        capture_output=True, check=True,
    ).stdout
    return Image.open(io.BytesIO(png)).convert("RGB")


def picture_area(
    page: Image.Image, *, cell: int = 8, solid: float = 0.92, least: int = 5
) -> tuple[int, int, int, int] | None:
    """The box around a page's pictures and diagrams, or None if it has none.

    Text leaves white between its lines; a photograph or a filled panel does not.
    So the page is cut into small cells and a picture is any patch of at least
    `least` by `least` cells that are almost entirely covered.
    """
    pixels = np.asarray(page)
    height, width = pixels.shape[0] // cell * cell, pixels.shape[1] // cell * cell
    inked = pixels[:height, :width].min(axis=2) < 244
    covered = inked.reshape(height // cell, cell, width // cell, cell).mean(axis=(1, 3)) >= solid
    # A running sum makes "is this whole patch covered" one subtraction per cell.
    sums = np.pad(covered.astype(np.int32).cumsum(0).cumsum(1), ((1, 0), (1, 0)))
    patches = (
        sums[least:, least:] - sums[:-least, least:] - sums[least:, :-least] + sums[:-least, :-least]
    )
    rows, columns = np.nonzero(patches == least * least)
    if rows.size == 0:
        return None
    left, right = int(columns.min()), int(columns.max()) + least
    top, bottom = int(rows.min()), int(rows.max()) + least
    # White label boxes inside a panel split it, and the strip below them is too thin to
    # count as a patch, which cut the foot off some diagrams. Grow to the next mostly
    # covered row as long as it is close. Lines of text are never mostly covered.
    filled = covered[:, left:right].mean(axis=1) >= 0.55
    reach = 8
    while (ahead := np.flatnonzero(filled[bottom : bottom + reach])).size:
        bottom += int(ahead[-1]) + 1
    while (behind := np.flatnonzero(filled[max(0, top - reach) : top])).size:
        top = max(0, top - reach) + int(behind[0])
    return left * cell, top * cell, right * cell, bottom * cell


def cut_picture(page: Image.Image, *, whole_page: bool = False) -> Image.Image | None:
    """The part of the page an agent should see, or None for a page of text.

    A margin above and below keeps the labels that say which example is the good
    one. `whole_page` is for line drawings, which have no solid area to find.
    """
    if whole_page:
        inked = np.asarray(page).min(axis=2) < 244
        rows, columns = np.flatnonzero(inked.any(axis=1)), np.flatnonzero(inked.any(axis=0))
        if rows.size == 0:
            return None
        box = (int(columns[0]), int(rows[0]), int(columns[-1]) + 1, int(rows[-1]) + 1)
        above = below = beside = 8
    else:
        found = picture_area(page)
        if found is None:
            return None
        box, above, below, beside = found, 52, 46, 16
    left, top, right, bottom = box
    return page.crop(
        (
            max(0, left - beside), max(0, top - above),
            min(page.width, right + beside), min(page.height, bottom + below),
        )
    )


def jpeg(image: Image.Image, quality: int = 84) -> bytes:
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, "JPEG", quality=quality, optimize=True)
    return buffer.getvalue()


# ------------------------------------------------------ what the page shows ----


class PageNotes(BaseModel):
    """What a vision model says about one page, so it can be found."""

    useful: bool = Field(description="whether the page helps judge or improve a real shop display")
    name: str = Field(description="what the page teaches, at most 8 words")
    sector: Literal[
        "any", "fashion", "home", "kitchenware", "grocery", "beauty", "pharmacy",
        "footwear", "diy", "electronics", "furniture", "jewellery",
    ]
    agents: list[Agent]
    picture: str = Field(description="what the pictures show; empty if there are none")
    situations: list[str]


DESCRIBE_SYSTEM = """\
You prepare pages from a visual merchandising library, so that someone looking at a photograph of a real shop display can find the page that fits it. You get one page as an image, with its text. Look at the pictures closely: they matter more than the text.

Return JSON:
- useful: true if the page helps to judge or improve a real shop display. False for covers, contents, sources, glossaries, and pages about datasets, AI training, annotation, testing, statistics or measuring results.
- name: what the page teaches, at most 8 words, in plain words.
- sector: the product sector the page is about, or "any".
- agents: which reviewers need this page. creative_vm judges how the display is executed and styled: facing, gaps, alignment, grouping, colour, size order, props. retail_psychology judges what shoppers notice, understand and feel: attention, eye flow, clarity, crowding, trust. commercial judges whether it sells: the main product, prices, offers, range, linked products. One or two, three only if it really concerns all of them.
- picture: what the pictures or diagrams show, for someone who can't see them: which products, on which fixture, how they are arranged, and exactly what differs between the good and the poor example. Say which side or label is which. At most 110 words. An empty string if the page has no picture or diagram. Describe only what is drawn or photographed, not what the text says.
- situations: 4 to 6 short phrases, each naming something that could be seen in a photograph of a real display this page applies to, when it is done well and when it is done badly. Name the products and fixtures, for example "one shirt on a front-facing arm turned sideways among shirts facing forward"."""


async def describe_page(
    client: OpenRouterClient, *, page: Image.Image, text: str, document: str, model: str
) -> tuple[PageNotes, float]:
    """One vision call over the whole page. Returns the notes and what they cost."""
    encoded = base64.b64encode(jpeg(page)).decode("ascii")
    messages = [
        {"role": "system", "content": DESCRIBE_SYSTEM},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": f"From: {document}\n\nText on the page:\n{text[:3500]}"},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{encoded}"}},
            ],
        },
    ]
    cost, last = 0.0, None
    for _ in range(2):
        answer = await client.complete(
            model=model, messages=messages, max_tokens=2500, json_object=True,
            json_schema=strict_schema(PageNotes.model_json_schema()), schema_name="pagenotes",
            reasoning={"effort": "low"},
        )
        cost += answer.cost_usd
        try:
            return PageNotes.model_validate(answer.as_json()), cost
        except (ValidationError, OpenRouterError) as exc:
            last = exc
    raise OpenRouterError(f"page description unusable: {last}")


# --------------------------------------------- more ways to find the same page ----


class FinderNotes(BaseModel):
    """A second look at a page, written only so that a search can find it."""

    details: str = Field(description="what is where in the picture; empty if there is none")
    apart: str = Field(description="what this page has that the similar pages do not")
    questions: list[str]


FINDER_SYSTEM = """\
You help a search system find the right page in a library of visual merchandising standards. Several pages look almost the same. You get one page as an image, with its text, and short notes on the pages most like it.

Return JSON:
- details: the facts in the picture that a person could ask about and a general description leaves out: what stands where (left, right, top, bottom, front, behind), the order of colours or sizes from left to right, how many there are, shapes, labels, what covers or touches what, and how example A differs from example B. At most 130 words, plain facts. An empty string if the page has no picture.
- apart: one or two sentences saying what this page teaches or shows that the similar pages do not: its rule, its purpose, its product or its exception. Name the thing itself, never "unlike the other pages".
- questions: 8 different questions that a shop manager or merchandiser could ask and this page answers, each at most 25 words. Four about the rule, its exceptions, its limits and what to do; four about what the picture shows (or about the text if there is no picture). Use everyday words rather than the page's own terms."""


async def finder_notes(
    client: OpenRouterClient, *, page: Image.Image, text: str, document: str, similar: list[str], model: str
) -> tuple[FinderNotes, float]:
    """One vision call over the whole page, told which pages it is easily confused with."""
    encoded = base64.b64encode(jpeg(page)).decode("ascii")
    others = "\n".join(f"- {note}" for note in similar) or "none"
    answer = await client.complete(
        model=model,
        messages=[
            {"role": "system", "content": FINDER_SYSTEM},
            {"role": "user", "content": [
                {"type": "text", "text": f"From: {document}\n\nText on the page:\n{text[:3500]}\n\n"
                                         f"Similar pages:\n{others}"},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{encoded}"}},
            ]},
        ],
        max_tokens=2500, json_object=True, json_schema=strict_schema(FinderNotes.model_json_schema()),
        schema_name="findernotes", reasoning={"effort": "low"},
    )
    return FinderNotes.model_validate(answer.as_json()), answer.cost_usd
