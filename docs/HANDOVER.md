# VMlab Phase 1 — Handover

Everything needed to run, operate and continue this system without the original
developer. Written for whoever picks it up next, which may be someone who has
never seen the codebase.

Last updated: 15 August 2026.

---

## 1. Accounts and who owns what

All infrastructure is under **Abdulrazak Mohamed's ownership and billing**, with
the developer as collaborator. Nothing runs on a personal account.

| Service | Purpose | Owner | Where to look |
|---|---|---|---|
| **Supabase** | Postgres, Auth, Storage, pgvector | Abdul | Project ref `iesutfwkzjqwizbmveav`, region `eu-west-2` (London) |
| **OpenRouter** | Vision, reasoning and embedding models | Abdul | One key serves all three |
| **GitHub** | Private repo | Abdul | `abduld237/VMlab-phase1.2`, branch `main` |
| **Railway** | Hosting, Hobby plan (8 GB a service) | Abdul | See §8 |

**Credentials live in `.env` at the repo root and are never committed.**
`.gitignore` covers `.env` and `.env.*`. If you need a value you do not have,
regenerate it from the service rather than asking someone to paste it into chat.

The Supabase **database password** is not recoverable — Supabase never displays
it after project creation. It can only be reset, from
`Settings → Database → Reset database password`, which requires **Owner** on the
organisation.

---

## 2. Environment variables

`.env` at the repo root (backend) — copy from `.env.example`:

| Variable | Notes |
|---|---|
| `ENVIRONMENT` | `development` or `production` |
| `DATABASE_URL` | **Must use the session pooler**, see below |
| `SUPABASE_URL` | `https://iesutfwkzjqwizbmveav.supabase.co` |
| `SUPABASE_ANON_KEY` | The publishable key (`sb_publishable_…`) |
| `SUPABASE_SERVICE_ROLE_KEY` | Server-side only. Bypasses RLS. Never expose to a browser, never give it a `NEXT_PUBLIC_` name |
| `SUPABASE_JWT_SECRET` | Only for projects still on legacy HS256. This project uses asymmetric keys, so the API verifies via JWKS and this is optional |
| `OPENROUTER_API_KEY` | |

`apps/web/.env.local` (frontend) — Next.js only reads `NEXT_PUBLIC_*` from its
own app directory, never the repo root:

```
NEXT_PUBLIC_API_URL=http://localhost:8000
NEXT_PUBLIC_SUPABASE_URL=https://iesutfwkzjqwizbmveav.supabase.co
NEXT_PUBLIC_SUPABASE_ANON_KEY=sb_publishable_…
```

Everything in that file ships to the browser. The service-role key must never
appear in it.

### The connection string is not the one the dashboard shows first

```
postgresql://postgres.iesutfwkzjqwizbmveav:<PASSWORD>@aws-0-eu-west-2.pooler.supabase.com:5432/postgres
```

Two traps. The direct host `db.iesutfwkzjqwizbmveav.supabase.co` is **IPv6-only**
and unreachable from many networks. And the pooler needs the user
`postgres.<project-ref>`, not the bare `postgres` the dashboard string uses.

Percent-encode the password. `,` `+` `@` become `%2C` `%2B` `%40` — un-encoded,
an `@` in the password terminates the userinfo section and the host parses as
nonsense.

---

## 3. Running it locally

Python 3.12+ (numpy needs it; built and verified on 3.13.13, which Railway uses too)
and Node 20+.

### One-time setup

From the repo root:

```bash
python3 -m venv .venv
.venv/bin/pip install -r apps/api/requirements-dev.txt
(cd apps/web && npm install)
```

`apps/api/requirements.txt` is the pinned runtime set — the exact versions this
system was verified against. `requirements-dev.txt` adds pytest and ruff on top.
`pyproject.toml` declares the same dependencies as loose ranges and supports
`pip install -e ".[dev]"` if you prefer that; the pinned files are what to use
when you want the build that is known to work.

**Railway installs `requirements.txt`, not `pyproject.toml`.** A new dependency goes in
both, or the deploy builds and then fails at start-up. To check: install only
`requirements.txt` into an empty venv and `import vmlab.main`.

**Install into the venv, not into a global or conda base environment.** The
`.venv/` directory is gitignored, so it is per-machine and must be recreated
after cloning.

### Every run — two terminals

```bash
# Terminal 1 — backend on :8000
cd apps/api
../../.venv/bin/python -m uvicorn vmlab.main:app --host 127.0.0.1 --port 8000 --reload

# Terminal 2 — frontend on :3000
cd apps/web
npm run dev
```

Open http://localhost:3000/login. The API verifies RLS on all 12 tables at
startup and refuses to serve if any table is unprotected — if startup fails,
read that message before anything else. A healthy boot logs
`row level security verified on 12 tables`.

Start the backend from `apps/api`: the `vmlab` package is imported from the
working directory. Ingestion scripts, by contrast, run from the repo root
because they resolve `data/` relative to it.

If the port is already taken, `uvicorn` still exits non-zero but a stale server
keeps answering on :8000 — and you will spend an hour testing code you did not
just change. Check with `ss -ltnp | grep 8000` before assuming a restart took.

**Tests:**

```bash
cd apps/api && ../../.venv/bin/python -m pytest tests/ -q   # 324 tests; the isolation ones need a local Postgres
bash db/test/run.sh                                          # SQL isolation, needs Docker
```

`db/test/run.sh` spins up a throwaway Postgres. Do not point it at a real
database: it creates fixture tenants and does not clean up after itself.

---

## 4. Database

Migrations are plain SQL in `db/migrations/`, applied in filename order:

```bash
export PGPASSWORD='<password>'
for f in db/migrations/*.sql; do
  psql -h aws-0-eu-west-2.pooler.supabase.com -p 5432 \
       -U postgres.iesutfwkzjqwizbmveav -d postgres -v ON_ERROR_STOP=1 -f "$f"
done
```

They are idempotent — safe to re-run.

**Do not run `supabase init`.** It scaffolds its own migrations directory, and
two migration systems over one database is how a schema becomes unreadable.
`supabase login` and `supabase link --project-ref iesutfwkzjqwizbmveav` are fine.

### Tenant isolation

Row level security is **enabled and forced** on all 12 tables, keyed off the
JWT's subject via `public.current_tenant_id()`. The API connects as a role RLS
applies to and sets identity per transaction; it does not connect as an owner and
filter in application code. A forgotten `WHERE` clause therefore returns nothing
rather than everyone's data.

A cross-tenant request returns **404, not 403** — a 403 would confirm the id
exists.

`revoke update, delete on public.audit_log from authenticated` is deliberate.
Without it a delete silently succeeds against zero rows and looks like it worked.

---

## 5. Knowledge base

**93 documents, 5,949 chunks**, embedded with `baai/bge-m3` at 1024 dimensions:
the client's corpus (62 documents, 4,771 chunks), 23 retail research papers
added 2026-11-26 (858 chunks), and on 2026-11-30 the client's five VM Lab
standards VM-001 to VM-005 (canonical, creative_vm, 90 chunks) plus three
outside guides (guidance, 230 chunks).

### The VM Lab standards (VM-001 to VM-005)

Document ids `VMLAB-VM-001` … `VMLAB-VM-005`, versions from the filenames. They
number rules finely — `VM-001-02`, `VM-002-S03`, `VM-003.P01`, `VM-005.88` — but
`chunking.RULE_ID` stops at `VM-001`, and `VM-00n` is in every page header, so
every chunk would have looked citable and taken the reserved rule slots. They
were ingested with rule ids re-extracted per chunk by
`\bVM-\d{3}[-.][A-Z]?\d{2}\b` (65 of 90 chunks carry one). Re-ingesting them
through `scripts/ingest_kb.py` would lose that; reuse the pattern. They are
marked "expert validation draft" by the client but stored as active canonical.

### Third-party research

Academic papers are stored with authority `guidance`, never `canonical`, so they
can never pass for the client's own standard. Retrieval orders by authority
first, and each domain holds hundreds of canonical chunks, so on their own they
never reached a prompt: the five papers ingested in August were never read once.
`RETRIEVAL_RESEARCH_QUOTA` (default 2) gives each specialist the two nearest
research passages **on top of** its 8 — the client's material loses nothing.
Set it to 0 to turn research off.

The 23 papers came from `/home/remon/Documents/client/new-docs/` and were
ingested by a one-off script with hand-assigned domains and `research-…`
document ids. The ids matter: a plain file stem (`content`) would have replaced
an existing document with the same id. Two AI papers in that folder
(`2611.11344.pdf`, `mka_tech_paper.pdf`) were left out as off-topic.

The dimension is not arbitrary: pgvector's HNSW index caps at 2000 dimensions.
Changing the embedding model to anything larger means a schema migration and a
full re-embed.

### Re-running ingestion

From the repo root:

```bash
.venv/bin/python scripts/split_bundles.py     # splits the merged PDFs; run first
.venv/bin/python scripts/ingest_kb.py --dry-run
.venv/bin/python scripts/ingest_kb.py
```

Ingestion is idempotent per document — re-running replaces a document's chunks
rather than duplicating them, so an interrupted run can simply be repeated.

### Two things about the source corpus that will confuse you

**The filenames lie.** `VMlab_Document_01_Cover_Page_….pdf` is 371 pages holding
Documents 01–16. `Document.pdf` is 464 pages holding Documents 17–30. Neither is
a single document. `scripts/split_bundles.py` splits them at `DOCUMENT nn`
boundaries; without it every citation carries the wrong document id.

**Documents 11 and 12 each appear twice**, an earlier and a later edition. The
split marks the earlier one superseded and gives it a distinct version suffix
(`1.0-prior1`). This matters because `kb_documents` has
`UNIQUE (document_id, version)` — two editions sharing a version means the second
write deletes the first, and the corpus silently loses the current edition. That
happened once and was only caught by a row count.

Documents 25 and 26 are XLSX workbooks, not PDFs.

---

## 6. How an analysis runs

```
POST /api/uploads     validate, normalise to 1600px, store under tenant/{id}/
POST /api/analyses    creates the row, returns 202 immediately
                      the graph runs detached; status advances through
                      validating → extracting → retrieving → reasoning →
                      synthesising → complete
GET  /api/analyses/{id}   polled by the UI for progress and the result
```

The pipeline is a LangGraph `StateGraph` with two shapes. `KNOWLEDGE_MODE` picks one:

- **`multimodal`** (the default since 2026-12-19): the photo is read, its objects are
  listed and the standards are searched at the same time; a planner then holds the photo
  against the pages found, pictures included, and divides the issues between the three
  specialists; a reconcile pass removes what two of them both said; the last step checks
  every finding against the photo and writes the summary and top three. See "The
  multimodal knowledge base" below.
- **`text`**: the review as it was before. One vision call extracts evidence, one
  embedding drives three domain-filtered retrievals while a planner divides the display's
  issues, three specialists run in parallel on their own issues, reconcile, synthesis.
  `tests/test_text_mode.py` holds it to exactly the prompts it had on 2026-12-18.

A multimodal review whose search fails turns into a `text` review on the spot.

A failing specialist **degrades rather than aborts** — two perspectives plus an
honest disclosure beats an error page. The missing perspective is named in the
uncertainty note.

`build_graph` is called inside `run_analysis`, so every analysis compiles its own
graph. There is no cached or long-lived graph object anywhere, and nothing to
invalidate when a setting changes.

### The multimodal knowledge base (migration 0011, 2026-12-19)

**Two things went live together here. Keep them apart in anything written for the client:**

| | Asked for by the client | Rakibul's own additions |
|---|---|---|
| What | Multimodal RAG with OpenAI embeddings (on a call, 19 December): pages and pictures in the index, found by meaning, shown to the planner and the specialists | Search: BM25 and merging, reranking, ten questions from the photo, finder notes, list of contents, 24 candidates. Reviews: first look for faults, planner sees the photo, closing check, advice that says what to change, object list. Running it: traffic light out, knowledge tables closed, fallbacks, second request when slow, storing charge counted |
| Right page in the top five | 13 to 36 of 60 | 36 to 48 of 60, then 53 of 60 new questions |
| Whole reviews | with documents against without: 4 won, 6 lost, 5 undecided | old version against no documents: 49% to 82% relevant and accurate, 6 to 9 of 12 planted faults |
| Client document | `VMlab_Multimodal_RAG_Feasibility.docx` | `VMlab_Additional_Improvements.docx` |

The client's proposal of 9 December does name two of the additions: chapter 03 says "Test hybrid
search, reranking", and chapter 01 wants every agent to look at the original photo. Never write that
those were only our idea. Multimodal RAG on its own, without BM25 and reranking, was measured in the
question test only, never in whole reviews.

Why it was built: agents read text passages only, so no agent had ever seen a picture
from the client's illustrated standards; VM-001 to VM-005 were filed under one agent and
made up 23 of the 510 passages used in December's 17 reviews before this build; search
compared meaning only; and the planner chose the issues without seeing any document.

**The index** is `kb_cards` plus the private bucket `kb-pages`:

- One card for each useful page of VM-001 to VM-005, the three guides and the figure and
  table pages of the research papers: its cleaned text, a written description of its
  pictures (by gpt-6.1-terra), its rule numbers, sector and the agents it concerns, and
  the page's picture as a JPEG.
- One card for every other active passage, copied from `kb_chunks`.
- `openai:text-embedding-3-large` at 1,024 dimensions, one vector for the text and one for
  the picture description. OpenAI has no image embedding model, so pictures are found
  through their descriptions.

The API loads the whole table into memory at start-up (`retrieval/multimodal.py`,
`GET /health/db` shows `index_loaded`) and searches there. That takes 3 seconds on
Railway and over a minute from a home connection; a review that comes in before it is
done waits up to 20 seconds and then uses the old search. With the index and its
pictures the API uses about 600 MB, against 180 MB before, which Railway bills at $10 per
GB a month. Nothing but the server may
read `kb_cards`, `kb_chunks`, `kb_documents` or the bucket: 0011 also closed the direct
access every signed-in user had to the older two. `kb_chunks` is unchanged and is what a
`text` review and the fallback search.

**One review's search** (`KnowledgeBase.find`):

1. Quick looks at the photo, at the same time: what is out of place, in each enlarged half
   of it, and ten questions to look up, written by principle ("one box on a shelf turned
   side-on") rather than by product. Halves, because a gap in one of many rows was named
   in 3 of 6 looks at a whole photo and in 6 of 6 at the half.
2. Every question and every odd thing is searched twice: by meaning, and by exact words
   (`retrieval/bm25.py`, which keeps rule numbers whole). The ranked lists are merged by
   place (reciprocal rank fusion). BM25 runs here because Supabase offers no extension
   for it.
3. Twenty pages (always the best one of each standard) and up to six passages are
   compared with the photo by gpt-6.2-sol, pictures included, in three groups at once. A
   page stays only with a place in the photo it applies to: a possible fault, or a choice
   the page says how to do well. At most ten go on.
4. The planner and all three specialists get the photo, those pages and their pictures.

**From faults to findings.** The planner first says which of the odd things are plainly
wrong, at most three; the code makes sure each has a place in its plan (`_add_forgotten`).
An amber object can be such a fault: a toolbox left on a shelf is amber, because what it
is for is in doubt. Only issues about red objects alone are dropped. Each specialist gets
one issue more than it needs and leaves out the weakest, and the closing step holds every
finding against the photo: wrong and trivial ones go, and a change that could not be
carried out is rewritten (`_after_check`; each section keeps at least two).

**What the prompts rely on** (`graph/nodes/team.py`): those four calls share one stored
opening, read back at a twentieth of the price. Different text before the mark, or a
different answer format, breaks that silently and the review costs more.
`tests/test_multimodal.py` checks both.

**When something fails:** no embeddings, keyword search alone; no reranking, the merged
order; no search at all, the old search and prompts for that review. Each is written to
the review's errors. A call that is slow to answer gets a second copy, and the first
answer wins (`hedge_after`); both are counted in the cost.

**Changing the documents:**

```bash
.venv/bin/python scripts/build_multimodal_index.py pages      # describe pages (model calls)
.venv/bin/python scripts/build_multimodal_index.py passages   # copy the other passages
.venv/bin/python scripts/build_multimodal_index.py finders    # second look at each page (model calls)
.venv/bin/python scripts/build_multimodal_index.py embed
.venv/bin/python scripts/build_multimodal_index.py publish    # to Supabase (needs 0011 and 0012)
.venv/bin/python scripts/build_multimodal_index.py publish-notes   # only what `finders` made
```

Then restart the API, which reads the table once. Which pages of which file are used is
the `SOURCES` list in that script; the PDFs are in the client folder, not the repo, and
neither are the cut pictures (`data/multimodal/`, ignored by git).

**Tests and results:** `docs/multimodal-rag-protocol.md` (written before the first run),
`scripts/test_multimodal_rag.py`, and the Word report in `vmlab-roadmap/`.

**What the final tests of 19 December 2026 said** (15 photos and 12 planted faults that
tuning never saw; the judge was gpt-6.3-astra, blind and in both orders):

| | old version | new, no documents | new version (live) |
|---|---|---|---|
| Blind comparison with the new version | lost 10, won 3, 2 undecided | won 6, lost 4, 5 undecided | |
| Findings relevant and accurate | 85 of 175 (49%) | 94 of 114 (82%) | 80 of 109 (73%) |
| Findings not in the photo | 0 | 1 | 3 |
| Planted faults caught | 6 of 12 | 9 of 12 | 10 of 12 |
| Review: time, cost | 40 s, $0.103 | 43 s, $0.100 | 47 s, $0.149 |

The reviews without documents reused the first steps of the new version (reading the photo, object
list, quick looks) and took 31 s and $0.061 as run. The 43 s and $0.100 include those steps. Until 20
December the documents gave the lower figures by mistake.

So the gain comes from the new way of reviewing, not yet from the documents. What the
documents add is a source for 70 of 109 findings, right in 64. Known weak spots: with
documents a price is among the top actions less often (9 of 15 reviews, 13 without); one
item that differs from its neighbours is taken for a deliberate accent (both missed
faults); glare is judged instead of held back on. Do not tune on these 15 photos and then
quote a result on them: the next test needs new ones.

**The way back:** set `KNOWLEDGE_MODE=text` on the API service in Railway and deploy.

### The improved search (migration 0012): live since 20 December 2026

The search of 19 December missed 12 of its 60 test questions. Three things were added, all
on OpenAI; everything else in `KnowledgeBase.find` works as described above.

1. **Finder notes.** `gpt-6.1-terra` looked at each of the 398 pages a second time, with the
   descriptions of the pages most like it at hand, and wrote what sets this page apart, what
   is where in its picture, and eight questions it answers. The notes have one vector in
   `kb_card_vectors` and each question has its own; a page scores by its best match, and BM25
   reads all of it.
2. **The list of contents** (`read_contents`). `gpt-6.2-sol` reads the numbered titles of
   the 301 pages of VM-001 to VM-005 and picks up to three for every odd thing and every
   question. The first pick of each is always a candidate. It is there because the look at
   the photo names an incident ("two wire shelves are empty") and the standards are written as
   principles ("a visible gap is an observation, not proof of an out-of-stock SKU"): neither
   search joins the two.
   `KNOWLEDGE_CONTENTS_SEARCH=false` leaves it out.
3. **24 pages instead of 20** go to the reranker, each with the start of its notes.

Without the table, with an empty table or with `KNOWLEDGE_FINDER_NOTES=false`, the search is
exactly that of 19 December, so the code can be deployed before the migration. `GET
/health/db` shows `finder_notes`. If reading the contents fails, the other two searches carry
on and the review notes it. `kb_card_vectors` is closed to signed-in users like `kb_cards`,
and the API refuses to start if it is there without protection.

**What was tried and left out**, so nobody tries it twice: a vector for each stored
situation, 3,072 numbers per vector, reserved places for each search, other merging weights,
the section heading in front of each text passage, rewriting an observation as a rule, and a
second search when little fits. Figures: `docs/multimodal-rag-protocol.md`, "Changes in round
two"; scripts and vectors: `data/multimodal/runs/better/tuning/` (not in git).

**Results** (`scripts/test_better_retrieval.py`; targets and prompts were committed first, the
60 questions were written after the code was frozen):

| | Target | Search of 19 December | Improved |
|---|---|---|---|
| Right page in the top five, 60 new questions | at least 51, and 4 more than before | 48 | 53 |
| The same, counting any page that answers the question | none | 53 | 58 |
| Planted faults whose rule reaches the reviewers | no fewer | 6 of 12 | 9 of 12 |
| Ten whole reviews, judged blind in both orders | not more lost than won | 4 won | 5 won, 1 undecided |
| Findings in those ten that name one of VM-001 to VM-005 | none | 18 of 70 | 41 of 74 |
| … where that standard fits the finding | none | 16 of 18 | 41 of 41 |
| Findings in those ten that are relevant and accurate | none | 49 of 70 (70%) | 56 of 74 (76%) |
| Findings in those ten that are not in the photo | none | 2 | 0 |
| A review from the start, same three photos | under 60 s, at most $0.02 more | 45 s, $0.150 | 56 s, $0.158 |

All targets were met (the rows without one are for information, and the four about findings were
added after the tests). The advice is level: better retrieval raises how often a finding can
point to a standard, not how good the advice is. All seven questions still missed can only be
answered from a picture; for five of them another page answered as well. In VM-004 exactly the
right page comes up no more often than before (10 of 13).

Two things to know before quoting these figures:

- **The planted faults are closer than 9 against 6.** For two of the nine (F07, the spray
  bottle, and F08, the drill) the rule was passed on because of another object in the photo, a
  glass dome and a watering can. Counting only rules meant for the fault itself it is 7 against
  6, which says nothing either way.
- **VM-004 repeats its drawings.** Its 81 pictures in the index are 35 different ones, and 19 of
  its pages (17 rules and pages 75 and 76) show exactly the same drawing, pixel for pixel. No
  search can tell those apart by their picture. Only new drawings from the client can.

**The way back:** `KNOWLEDGE_FINDER_NOTES=false` on the API service in Railway brings back the search
of 19 December. The table can stay.

For the client all of this is in `VMlab_Additional_Improvements.docx` (in `vmlab-roadmap/new/`,
outside this repository), together with the other additions.

### The priority mix

Three sliders on the capture screen weight the specialists for one analysis.
They total 100, floor at 10 and ceiling at 80 (the ceiling follows from the
floor: the other two cannot go below 10 between them). The mix is stored on
`analyses.priority_weights`, because two runs over the same photograph differ
when the mix differs and an unexplainable report is not worth much.

**The floor is load-bearing.** Zero is always reachable with three sliders and a
fixed total, and zero would silence a perspective FR-07/08/09 require every
analysis to carry. Ten percent is quiet, not absent.

A weight becomes a depth band in `graph/priorities.py` — one place, shared by the
API's request validation and the specialist node:

| weight | items | what changes |
|---|---|---|
| ≤20 | 3 | headline points only, one-sentence reasons |
| 21–45 | 3–4 | **the pre-slider wording, verbatim** |
| 46–65 | 4–5 | full reasoning, secondary points included |
| >65 | 5 | systematic, plus the lead-perspective clause |

Item counts stay inside the PRD's 3–5. The slider moves depth further than it
moves count, and that is deliberate: the count is bounded by a contract, so
stretching it to give the sliders more travel would have broken FR-07/08/09 to
win a presentation point. The middle band is the old instruction word for word,
which is what makes an omitted mix a genuine no-op.

The band sets `min_length`/`max_length` on the response envelope, so the bounds
reach the provider's decoder through the strict schema rather than being trimmed
after we have paid for the tokens. One consequence worth knowing: a heavy slider
asking for five items will *retry* against a model that returns three, and
`_salvage_items` keeps what it got when the retries do not help.

The heaviest slider also becomes the **lead perspective** and is told so — but
only when it leads the runner-up by 5 or more. A balanced 34/33/33 names nobody,
because handing one perspective every contested point on the strength of a
rounding remainder would be arbitrary.

### Repetition across the three sections, and what fixed it

The client reported the same point appearing under all three perspectives. It
was real, and structural: all three reason over one shared `VisualEvidence`, and
the domains genuinely overlap on the same physical facts — a weak focal point is
a composition fault, an attention fault and a hero-visibility fault at once. All
three reported it honestly and the reader saw one problem three times.

**Since the October meeting the requirement is absolute: no agent may repeat
another.** The first fix (below) only made repetition rarer. It is now
prevented before the specialists write, and checked after.

**Prevention: the issue planner** (`reasoning.plan_issues`, prompt
`PLANNER_SYSTEM`). Once the evidence is extracted, one call lists the display's
distinct issues and gives each to exactly one specialist, with fixed owners for
the topics they used to fight over (prices and signage to commercial, lighting
to retail_psychology, layout and colour to creative_vm). Each specialist is
handed its own issues and shown the others' as "do not address". It runs
alongside retrieval, so it adds little wall-clock time (2–5s, about $0.001), and
the specialists still run in parallel. `planner_reasoning_effort` is medium:
at low effort it split one problem between two owners.

This was not the first design. Deleting repeats after the fact was built first
and measured on ten benchmark photos: it removed about three points per review,
cut sections to a single item, and a fresh judge still found repeats in half the
reviews. A stricter re-checking version removed five per review and was worse
on every measure. Reading the judge's groups showed why: the specialists
genuinely see the same problems, so the only reliable fix is to decide who owns
each problem before anyone writes.

If the planner fails or overruns (`planner_timeout_seconds`, 15s), the
specialists run unassigned as before, and the failure is recorded in the
analysis errors. A plan can never fail an analysis.

**Check: `graph/nodes/reconcile.py`**, the safety net, in four steps:

1. **Find.** An LLM judge reads every item from every specialist and groups the
   ones making the same point — the same problem, or recommendations where doing
   one would largely do the other — however differently they are worded. It
   uses `reasoning_model`, costs about $0.001 and is capped at
   `duplicate_judge_timeout_seconds` (20s).
2. **Drop.** One copy of each repeated point survives and **every** other copy
   is removed. If the sliders give one perspective a clear lead (5+ points over
   the next), the lead keeps it. Otherwise the copy stays in whichever section
   has the fewest points left, so losses are spread out and no section can be
   emptied. Ranking by weight alone was measured to hand every contested point
   on a balanced 34/33/33 mix to the same side: Retail Psychology lost points on
   all ten benchmark photos and once lost its whole section. The old floor,
   which kept a duplicate whenever removing it left a section with fewer than
   two items, is gone. It was exactly the hole the client was objecting to.
3. **Backfill — off by default** (`duplicate_backfill_enabled`). When it is on,
   a section left below its band's minimum is asked once more for new points,
   shown everything already in the review (`reasoning.generate_replacements`).
   Once the planner was in place, the replacements repeated something again in
   eight of nine backfills and were dropped, so sections ended short anyway,
   while the extra calls added 10–15s and caused both runs over 60s.
4. **Check.** When backfill is on, the replacements are judged against
   everything else, and any that still repeat a point are removed. A
   replacement always loses that comparison, which is what guarantees the stage
   ends.

A section that still ends short is **shown short**, with the shortfall recorded
in the analysis errors. A perspective left with nothing is omitted, and synthesis
discloses the missing perspective as it always has. An honest shorter section is
the right trade for "never repeats".

`test_no_two_perspectives_ever_share_a_point` states the requirement as a
property of the output, including a case where every replacement tries to repeat
something already said. It was checked against two deliberately broken versions
of the stage and fails on both.

**Layers, as with citations:** `SPECIALIST_BRIEFS` names an owner for each
contested concept, the planner turns that into a concrete division of this
display's issues, and the reconcile stage removes whatever still repeats. The
prompts make repetition rare; the code makes it impossible.

**The embedding rule described below is now the fallback**, used only when the
judge times out or fails, and the switch is recorded in the analysis errors. It
under-removes by design, so an analysis that fell back carries the weaker
guarantee — which is why the fallback is noted rather than silent.

The survivor records the loser in `also_raised_by`, shown in the UI as *"also
raised by Commercial"*. Three specialists independently reaching one finding is
a severity signal — deleting the duplicate without recording it would throw that
away with the noise.

#### The embedding fallback, and why it has no similarity threshold

A fixed cosine cutoff is the obvious design and it does not work. Measured on
two real analyses against hand-labelled duplicates:

| run | true duplicates | first genuinely distinct pair |
|---|---|---|
| balanced | .858 .836 .807 .785 | .775 |
| lopsided | .754 .719 | .683 |

The bands separate cleanly *within* a run but sit at different heights *between*
runs — a cutoff catching the lopsided run's duplicates at .719 would delete four
distinct findings from the balanced one. The absolute level tracks how much
vocabulary a given photograph's findings happen to share, which is not a
property of anything we control.

So the rule is relative to each analysis's own distribution, on **mean-centred**
vectors. Centring subtracts the "this display" component every finding shares —
the part that makes two unrelated findings score 0.6 — and roughly triples the
gap between a real duplicate and a merely adjacent finding. A pair is a
duplicate when it sits `duplicate_sigma` (3.5) deviations above the **median**,
measured by median absolute deviation.

**Median and MAD, not mean and standard deviation**, because both of those are
moved by the outliers being looked for. Two cases show why, and both were caught
in testing rather than in production:

- An analysis with *no* duplicates has a tight distribution, so its most similar
  pair is two standard deviations out by construction and gets struck. This is
  what `duplicate_similarity_floor` (0.20) also guards.
- An analysis where nearly *every* finding is duplicated inflates the standard
  deviation until the bar rises above every real duplicate and nothing at all is
  caught.

The robust form handles both. Verified across the two real runs plus six
synthetic distributions from zero duplicates to all-duplicates: every labelled
duplicate caught, no false positives. 3.5 is the middle of a working range of
about 3.0–3.9 on that set.

Two guards protect the fallback against over-deletion: the floor stops the
relative rule inventing duplicates, and a failed embedding call degrades to no
deduplication with a note in `errors` rather than failing the run.

**The embedding call is capped at 8 seconds** (`reconcile_embed_timeout_seconds`)
and abandoned if it overruns. It normally takes 2–4s, but a rate-limited
endpoint once backed off for 21.7 — a third of the latency target spent on
tidying. Deduplication is the one stage that can be skipped without changing
what the analysis concludes, so it is the one that gives up first.

**Latency.** The planner adds 3–8s net (it overlaps retrieval) and the judge 3–5s.
The judge retries once on malformed JSON within its 20s cap: one provider's
constrained decoder sometimes loops on blank lines until the output is cut off,
and before the retry (and putting `reason` before `items` in its schema) half
the benchmark analyses fell back to the embedding rule.

### Measured, not estimated

All twenty benchmark photographs, run from Dhaka against the live knowledge
base, via `scripts/benchmark_latency.py`:

| | |
|---|---|
| Duration | **p50 18.6s, p90 20.7s, slowest 21.4s** — 20 of 20 inside the 60s target |
| Completion | **20 of 20**, zero retries across 100 model calls |
| Cost | **$0.0066** per analysis, read from OpenRouter's usage accounting |
| Models | vision `google/gemini-2.5-flash-lite`, reasoning `openai/gpt-oss-120b`, embeddings `baai/bge-m3` (the models at the time; see "Model upgrade, 2026-11-10" below) |

Per stage at p50: evidence 5.4s, retrieval 2.3s, specialists 4.8s (three in
parallel), synthesis 5.0s.

### Model upgrade, 2026-11-10

The agents moved from `openai/gpt-oss-120b` (text-only) to
**`google/gemini-3.8-flash`**, and **each specialist now sees the photo** as well
as the extracted evidence and knowledge-base excerpts (`specialists_see_image`;
a 1024px copy, so three calls do not triple the upload). Revisions load the
photo too, and fall back to text if it cannot be read. The before/after model
moved to **`google/gemini-nano-banana-2.1`**, and its prompt now says what the
display is and what its hero product is (prices and quoted names stripped).

Measured on the benchmark photos, one review at a time:

| | Time | Cost (review + image) |
|---|---|---|
| gpt-oss-120b, before | 20–35s | ~$0.01 + $0.04 |
| gemini-3.8-flash, default thinking | 120–150s | $0.05–0.10 + $0.04 |
| **gemini-3.8-flash, `reasoning_effort=low` (default)** | **~32s** | **~$0.03 + $0.04** |

Three things had to change with it, and each fails silently if undone:

- **Thinking counts against `max_tokens`.** Gemini 3.8 Flash cannot switch
  thinking off; at the old caps the JSON was cut off mid-string and every retry
  hit the same wall. `reasoning_token_headroom` (6000) is added to every call on
  the reasoning model (`answer_budget` in `graph/nodes/reasoning.py`).
- **The provider price ceiling** had to rise from 0.15/0.60 to 1.0/5.0, or no
  provider qualifies for the new model and every call fails.
- **Low effort.** Default thinking pushed the planner and duplicate judge past
  their deadlines and reviews to 2.5 minutes; low is a quarter of the time with
  the same number of cited points, still grounded in the photo.

**Live progress.** While a review runs, the progress screen shows each stage's
detail and the three specialists working side by side ("Reviewing the photo, 8
guidance excerpts, 3 assigned issues" → "4 points, 11 rules cited"), from
`vmlab/progress.py`. It is held in memory, which is fine only because the API
runs as one replica (as the analysis itself requires); the GET returns
`progress: null` once the review is over or after a restart. The model's own
thinking is not shown: on `reasoning_effort=low` Gemini 3.8 Flash does not
think, and turning thinking on to stream it would take reviews back to ~2.5
minutes.

### How it got there, and what to do if it regresses

It was **p50 195s, p90 263s, and 6 of 8 completing** as recently as the same
day. Three things account for the whole difference, and any of them can undo it.

**Provider routing is the big one.** OpenRouter sorts by **price** unless told
otherwise. One model id is not one service: `openai/gpt-oss-120b` is served by
twenty endpoints measured between **18 and 940 tokens/second**, and the three
cheapest — the ones price-sorting always picks — run at 25, 21 and 18. That is
why the same analysis took 119s one run and 360s the next with identical token
counts. `provider.sort = "throughput"` under a price ceiling fixed it;
specialists went from 71s to 5s and synthesis from 41s to 5s. The ceiling
(`provider_max_price_*` in `Settings`) is what keeps cost bounded — remove it
and requests go to Cerebras at ten times the price.

**The vision model must have more than one provider.** `qwen/qwen3.7-flash` was
served by a single endpoint at 24 tok/s, so no routing could help it and it
ignored `reasoning_effort` entirely. It cost 44s per analysis on its own.
`gemini-2.5-flash-lite` does the same work in 6s. Any replacement needs to
support **structured outputs**, or the strict-schema request will find no
eligible provider and fail with a 404 rather than falling back.

**Retries were invisible and expensive.** The vision stage was silently retrying
on four images in six, doubling evidence extraction from ~35s to 73–94s, because
the model answered `signage_legible` with what the sign *said* rather than
true/false. See §7.

If latency regresses, run the harness before changing anything — it reports
which provider served each call, which is almost always the answer.

The Dhaka-to-London round trip is **not** a significant factor, despite what an
earlier version of this document and a comment in `config.py` both claimed:
retrieval is 2.3s of an 18.6s run. Deploying in London is worth a second or two,
not sixty.

### Citations are enforced, not requested

Every `supporting_rule_ids` value is filtered against the rule ids actually
present in the chunks the model was shown. Anything else is dropped.

This exists because the model invented citations that looked exactly right —
`V20-10.1`, `V16-19.3` — none of which exist anywhere in the corpus. A fabricated
citation is worse than none: it reads as authoritative and cannot be checked.

Retrieval reserves 3 of 8 slots for canonical chunks that carry rule ids.
Without that reservation, similarity returns narrative sections and the
specialists have nothing citable — which produced three perspectives and zero
citations on a live run.

### The AI-edited "before and after" image (`IMAGE_MODE=reset`): until 25 December 2026

**New reviews no longer get this picture.** They get the marked photo, described in the
next section. Reviews from before keep theirs, and `IMAGE_MODE=reset` brings it back.

After every review is saved, the user's own photo is sent to an image model with
the analysis's top three actions and edited to show them applied. The result
appears under the actions as a drag-to-compare slider, **labelled illustrative**
— an image model drew what the changes might look like; it measured nothing.

It is built so it can never cost the review (the marked photo works the same way):

- It starts only **after** the review is saved, and `image_status` is set to
  `pending` in the same write that completes the review — otherwise the page
  could see a finished review with no image coming and stop polling early.
- Any failure marks `image_status = failed` and is logged. The review is
  untouched and the page says so quietly.
- A row left `pending` by a redeploy is swept to `failed` on the next read, the
  same way stranded analyses are.

**Chosen by looking at real output, not by price.** On photos from the live
database: `gemini-3.1-flash-lite-image` ($0.034, 9s) redrew the scene — it
replaced the place settings, removed the table runner and invented a brand logo.
`gemini-2.5-flash-image` ($0.039, 11–20s) edits: the room, furniture and
products stay, and only what the actions ask for changes. The dearer one is the
default (`image_edit_model`).

**Both models invented legible prices** — "$199.99", "R6,499.00", in whatever
currency they guessed from the photo — until the prompt in
`graph/nodes/visualise.py` forbade any legible prices, numbers, brand or product
names on added signs. That rule matters as much as the model choice; a
fabricated price on a suggested display reads as a recommendation. Re-check it
on real photos if the model or the prompt changes.

**The prompt was rewritten on 2026-12-02** because the "after" barely changed
and the display still looked messy. The old prompt said "change as little as the
actions require" and carried only the three ranked actions, which are often
about signage the no-text rule turns into blank cards — so the result was the
same photo with a few white tickets on it. On a Christmas table it also swapped
the blue table for a wooden one and invented gnomes. The prompt now has labelled
sections:
- **MAKE THESE CHANGES**: the 3 actions, then up to 3 of the Creative
  specialist's own recommendations, most severe first (`_vm_fixes` in
  `api/routes/analyses.py`; `MAX_VM_FIXES`). Those are the physical, drawable
  fixes. A fix repeating an action (60% shared content words) is dropped.
- **THEN RESET THE DISPLAY LIKE A VISUAL MERCHANDISER**: products only from the
  photo; front-face, pull forward, close gaps, straighten, group colours, remove
  cartons and packaging completely, tidy props.
- **KEEP THE SCENE** (same camera, room, fixtures, products: "change the
  arrangement, not the scene"), **NEVER** (the no-text rules), **RESULT**.

Two things learned on 4 real photos:
- **Actions that name a sign's contents get written out.** "Signage confirming
  indoor/outdoor compatibility" produced a readable INDOOR/OUTDOOR board, and a
  "ticket communicating flavour profile and beverage pairing" a readable menu card,
  even with the no-text rule at the bottom. So the rule is also stated at the
  top of MAKE THESE CHANGES ("a plain blank card … even when the change says what
  it should say"). After that: no readable text on any of the 4.
- **The model varies run to run.** The wall bay was clearly re-colour-blocked on
  one run and barely changed on the next. It still sometimes blanks an existing
  price sign, and tidying can leave an odd empty box. Judge it on several photos,
  never one.

**One limit worth knowing:** a photo of a printed page rather than of a display
(one real upload was a photographed guideline sheet) is edited as best the model
can, which may not be what the user expected. Validation accepts such photos
because they are legible images.

**Cost:** about $0.039 per analysis on top of $0.0067 — roughly 6×. This is why
new workspaces are capped at five analyses a day. Turn it off with
`IMAGE_GENERATION_ENABLED=false`. Images are stored as JPEG under the tenant's
own storage path and served through 15-minute signed URLs; raw paths never reach
the browser.

### The marked photo (`IMAGE_MODE=marks`, migration 0013): the default since 25 December 2026

The edited picture above redraws the whole display. In all eight pictures that were looked at, goods had changed
(three spray bottles became six, a two-piece outfit became a dress). The marked photo keeps the shop's own photo and
shows every point of the review at its place. **No image model is involved.**

- `graph/marks.py` looks at the photo once with all findings and top actions. Every point gets a number, a few words, a
  kind (move, take away, add, turn, replace) and its places in percent of the photo. For things that move and are not
  partly covered, a closer look per thing traces its outline. If it is whole and its new spot is free, its own pixels
  slide there in the browser. Otherwise it gets an arrow.
- The result is stored in `analyses.image_changes`; `generated_image_path` stays empty. The page
  (`components/MarkedPhoto.tsx`) draws the marks over the photo. Reviews from before keep their slider.
- About $0.04 to $0.06 and 16 s, against $0.06 and 15 s for the edited picture.
- **Test on three photos, 22 points:** every number and frame was on the right thing, 13 of 14 arrows were right, 4 of the
  5 things that slid landed where they can stand. Most points (17 of 22) do not slide. Full record, faults and ideas:
  `docs/after-image-protocol.md`.

**What it needs:** the column from `db/migrations/0013_image_changes.sql`, which the live database has since
25 December 2026. On a new database, apply it before the first deploy. The API also runs without the column: then only
the marks are missing, and the log says so.

**The way back** is `IMAGE_MODE=reset` on the API service, then a deploy. Reviews that already have marks keep them.

**Known limits**
- The marks show the findings as they were first written. If approved feedback revises a section, they are not made again.
- What hangs can slide to a place without a rail or hook (photo 8, point 7).
- "Take one away and move the other" only frames both things; the words say which one goes.

`graph/rearrange.py` can also make a realistic after-picture out of the item's own pixels. **It missed its test twice and
the app does not offer it:** on most photos nothing could be shown, and what an item had covered was guessed, once by
closing the slit of a skirt. Only `scripts/test_pictures.py` uses it. `marks.py` needs its closer look (`measure`), so
the file has to stay.

### Feedback: written, classified, and reviewed

Each specialist's review ends with its own comment box, and rating an individual
recommendation opens an optional comment field. Every submission is classified
as positive, neutral or negative, and **only confidently positive feedback is
approved without a person looking at it**. Everything else waits for a workspace
admin at `/feedback`. **Nothing is discarded** — negative feedback is the most
informative thing the product gets.

The rules that keep the gate honest, all in `apps/api/vmlab/feedback/sentiment.py`:

- **Approval needs confidence.** Positive at or above `sentiment_approval_threshold`
  (0.7) is approved; a hesitant positive goes to review.
- **Failure is never approval.** A timeout (`sentiment_timeout_seconds`, 8s), a
  provider outage or an unparseable answer leaves the feedback pending with no
  sentiment. The feedback itself is written *before* classification, on its own
  connection, so it cannot be lost either way.
- **A rating with no comment needs no model** — useful → positive, partly useful
  → neutral, not useful → negative.
- **Whoever wrote the feedback is never told** whether it was approved.
- **Instructive corrections score neutral, so they wait for an admin.** Abdul's
  "Side stacking products on top of each other, show off the face of the product.
  Front facing is very important." (2026-11-19) sat pending for two weeks and never
  reached the AI; it was approved by hand on 2026-12-02. Admins need to check the
  queue, or the classifier needs a rule for advice-style comments.

**Where the security sits.** A browser can talk to Postgres directly through
Supabase's Data API with the anon key and its own token, so the API is not the
only door. Migration `0008` therefore enforces the gate in the database:

- members can insert only the columns a person writes — sentiment and approval
  fall to their defaults, so nobody can insert feedback already approved;
- updating feedback is an admin's act, and even then only the review columns;
- members read their own feedback, admins read the workspace's.

`test_the_data_api_cannot_mark_feedback_approved` exercises this as Postgres
itself, not through the API. The sentiment and approval columns are written by
the server through the service session, after the caller's RLS-scoped connection
has confirmed the analysis is theirs.

### The Creative / VM specialist brief (rewritten 2026-12-02)

The first brief asked for "composition … aesthetic effectiveness" and got
design-school critique: symmetry, "datum lines", "harmonise the base perimeter",
recommendations no shop team could carry out, confidence 0.85–0.96 on everything,
half the points uncited. The client's VM Lab standards are about execution, and so
was his feedback. `SPECIALIST_BRIEFS[CREATIVE_VM]` is now the "Visual
Merchandising & Styling specialist" working through six checks in order —
front-facing (VM-001), stock forward and gaps (VM-002), alignment and grouping
(VM-003), colour (VM-004), size order and hero presentation (VM-005), styling,
props and housekeeping — with writing rules: observation says where and what,
recommendation is floor steps with existing products (bigger jobs flagged),
plain-language reason tied to the rule, confidence below 0.8 unless unmistakable,
one optional "keep this" item. `PLANNER_SYSTEM` gives creative_vm the same
ground (facing, gaps, alignment, grouping, size order, packaging and prop clutter).

On the same 4 photos the new points name locations ("centre tabletop", "right-hand
floor basket stand"), give concrete steps ("turn the creamer so its logo faces
forward", "remove the transit cartons and decant the red items into the timber
crates") and cite VM-001/VM-003/VM-005 rule numbers. Still imperfect: it sometimes
suggests buying risers or stands without flagging them as a bigger job, and
confidence stays around 0.8–0.9. The test stub identifies the Creative specialist
by "Visual Merchandising & Styling specialist" (`tests/test_pipeline.py`).

### What approved feedback does (`vmlab/feedback/revise.py`, migration 0009)

Only approved feedback reaches the AI, either automatically (confident positive)
or approved by an admin. Pending or rejected feedback changes nothing.

1. **The agent revises its review of that analysis.** Approved feedback about
   one agent, with a comment or a rating short of "Useful", re-runs that agent
   with the same evidence and the same knowledge chunks it first saw (ids
   recorded per section), plus its current findings and the feedback. The other
   two sections are shown as off limits, and the revised items then go through
   the same duplicate judge, so a revision cannot repeat another agent. It runs
   detached, like the image, in about 10–20s and roughly $0.002.
   The revision is stored in `analysis_sections.revised_items` **beside** the
   original, which is never overwritten. The page shows the revision by default,
   marked "Revised after feedback", with a "Show original" toggle, and polls
   while one is pending. A second approval revises the revision, with all
   approved feedback in hand. One revision runs per section at a time. A
   failure, or a redeploy mid-run, falls back to whatever was shown before.
   Each revision is written to `audit_log` (`analysis.section_revised`),
   including how many revised points were dropped for repeating another agent.
2. **Later analyses read it.** `load_guidance` gives each specialist the
   workspace's latest approved feedback on its perspective (8 lines), plus
   feedback on the analysis overall (4 lines). The prompt frames it as the
   retailer's preferences, not as instructions, because it is user-written text.
   It is read with the tenant fixed server-side, so one workspace's feedback
   never reaches another.

Feedback now records the point it was about (`feedback.item_snapshot`), because
after a revision an item index refers to the revised list, not the original.

Switches: `revision_enabled`, `feedback_guidance_enabled`,
`revision_timeout_seconds` (60).

**Not done:** approved feedback does not change retrieval or the knowledge base.
That remains on the roadmap.

---

### Model providers: OpenRouter or OpenAI direct (2026-12-16)

A model id written `openai:<id>` is sent to OpenAI's own API with `OPENAI_API_KEY`;
any other id goes to OpenRouter as before (`vmlab/models/openrouter.py`). Switching
provider is a `.env` edit; no call site knows which one serves it. Embeddings stay
on OpenRouter (`baai/bge-m3`) whatever the chat models are, because changing them
means re-embedding the knowledge base.

To run every LLM on OpenAI:

    OPENAI_API_KEY=...
    VISION_MODEL=openai:gpt-6.2-sol
    REASONING_MODEL=openai:gpt-6.2-sol
    SENTIMENT_MODEL=openai:gpt-6.2-sol
    IMAGE_EDIT_MODEL=openai:gpt-image-2.6-flare

What differs on the OpenAI path, each found on a live call:

- gpt-6.2-sol rejects any temperature but the default, so none is sent; it takes
  `max_completion_tokens` and `reasoning_effort` (lowest accepted: `low`).
- OpenAI reports tokens, not dollars, so cost is computed from usage at the
  `OPENAI_PRICE_*` settings (developers.openai.com/api/docs/pricing, 2026-12-16:
  gpt-6.2-sol $2 in / $0.10 cached / $10 out per million tokens; gpt-image-2.6
  $5 text in / $8 image in / $30 image out). Update them if prices change.
- gpt-6.2-sol outputs text only. The edited picture (`IMAGE_MODE=reset`) uses `gpt-image-2.6-flare`
  through `/images/edits`: on the same prompt it kept the real fixtures where
  `-sunburst` swapped a table base, and took 11-16s against 38-44s.
- **Production runs on OpenAI since 2026-12-17.** Railway has two services, and
  the names do not say which is which: **`VMlab-phase1.2` is the API** (root
  `/apps/api`, vmlab-phase12-production.up.railway.app) and **`ravishing-courage`
  is the web app**. The model settings belong on the API service:
  `OPENAI_API_KEY`, `VISION_MODEL`, `REASONING_MODEL`, `SENTIMENT_MODEL` and
  `IMAGE_EDIT_MODEL`.
  - The key was first added to the web service by mistake. The API's
    `OPENAI_API_KEY` is now the reference `${{ravishing-courage.OPENAI_API_KEY}}`,
    so the value lives on the web service: do not delete it there. The four
    model variables on the web service are unused.
  - To go back to Gemini, delete the four model variables on the API service
    and deploy. Any one step can also be switched on its own.
- **Railway variable changes need a deploy, not just "Apply".** A plain
  "Redeploy" of an existing deployment failed with "No start command
  detected": it ignored `apps/api/railway.json`. Railway is retiring config
  files ("keep working until 2027-01-01"), so the API's start command is now
  also set in the service settings: Deploy, then Custom Start Command,
  `uvicorn vmlab.main:app --host 0.0.0.0 --port $PORT`. The web service has its
  own there too, `npm run start`, so both are ready for that date.

### The traffic-light diagnostic (migration 0010, `graph/nodes/inventory.py`)

From the client's proposal of 9 December 2026, chapter 01: before any
recommendation is judged, show what the AI actually sees. On the unchanged photo
every visible product, fixture component, prop and sign gets its own numbered
frame, coloured by recognition and understanding, not merchandising quality:

- **green**: identified, and its role in the display understood;
- **amber**: detected, but identity or role is ambiguous (the model says what the
  alternatives are and what would resolve them);
- **red**: detected but not understood; more information needed.

Shares are each colour's count over the objects framed, so they total 100%. They
are the AI's *self-assessment* (`summary.basis = "ai_self_assessment"`): models
seldom use amber or red unprompted, so an expert has to validate the frames and
add missed objects before the shares mean accuracy. That expert step, and
precision/recall against a frozen reference inventory, belong to the feasibility
pilot.

**Off, and out of the app, since 2026-12-19.** The view was removed from the
review page, so `INVENTORY_ENABLED` now defaults to false: the run would cost about
$0.065 a photo for something nobody sees. Reviews made before that keep their
stored results. Switch it on to score the boxes against an expert's reference
list. The agents use a much shorter version of the same green/amber/red idea; see
the multimodal knowledge section below.

When it runs, it runs after the review is saved, side by side with the
picture of the changes, and has the same status contract (`inventory_status`
none/pending/complete/failed, swept to failed if left pending past the timeout).
`INVENTORY_MODEL` is separate from `REASONING_MODEL` because box quality varies a
great deal between models.

**Box format depends on the model family.** Gemini and Qwen are trained on
`[ymin, xmin, ymax, xmax]` over 0-1000. Asked for that, gpt-6.2-sol drew frames
unrelated to the objects; asked for pixel `[x_min, y_min, x_max, y_max]` of the
image it was sent (with `detail: high`), it framed them accurately. The node
asks OpenAI models for pixels and converts, so everything stored is on the grid.

## 7. Operational traps worth knowing

**Never hold a database connection across a model call.** The graph spends
minutes in OpenRouter; a pooled connection left idle that long is dropped by
Supabase's pooler, and psycopg does not notice — the next query waits forever on
a dead socket. One analysis hung 13 minutes past a 180-second timeout that could
not fire because the coroutine was parked below it. `PerQueryRetriever` acquires
per query for this reason.

The pool now also carries TCP keepalives and `tcp_user_timeout`, so a dropped
connection fails fast instead of hanging. Keep `tcp_user_timeout` comfortably
above the slowest legitimate write — at 30s it aborted a 1.5MB vector insert
mid-flight, which looks identical to the bug it prevents.

**Timeouts are layered and independent.** The httpx read timeout bounds a single
model call (240s); `analysis_timeout_seconds` bounds the whole analysis (420s).
Conflating them wastes a lot of debugging.

**`str(TimeoutError())` is the empty string.** Recording it as an error detail
writes a blank reason and shows the user a failure with no explanation.

**A schema mismatch costs a whole call, so coerce where the answer is right.**
Asked whether signage was legible, the vision model replied `"Magnolia"`,
`"Yes ('THE SHOPPE' on the back wall)"` and `["MAGNOLIA JOURNAL", "ELEVATOR"]` —
every one of them a *more* informative answer to a badly posed question. Strict
validation rejected all three and retried the most expensive call in the
pipeline, on four benchmark images in six. `VisualEvidence` now coerces the
descriptive forms: reading a sign is itself proof it was legible. Prefer that to
a retry whenever the model has clearly understood and merely mis-shaped.

**Watch for escape clauses in prompts — the model will take them.** The
specialist prompt said "produce between 3 and 5 items, fewer is acceptable if
the evidence genuinely does not support more", and a perspective duly came back
with one item. This is the second time this exact pattern has bitten: an earlier
citation instruction ended "if no listed rule supports a point, return an empty
array", and the model returned empty arrays every time. If a floor matters,
state it as a floor.

**`capture="environment"` removes the photo library; it does not merely prefer
the camera.** On a phone, a file input carrying that attribute opens the rear
camera and offers no other route, so a merchandiser reviewing a photo taken
earlier has no way to reach it — while desktop, where `capture` is ignored,
looks perfectly fine. The capture screen therefore keeps two inputs, one with
the attribute and one without, and hides the camera button behind
`@media (pointer:coarse)` so that desktop is not offered two buttons that do
the same thing.

**Do not name HEIC in `accept`.** iOS transcodes HEIC to JPEG on upload unless
the accept attribute asks for HEIC, and Pillow — with no `pillow-heif` — cannot
decode HEIF at all. Naming the format means every iPhone photo arrives in
exactly the encoding the server then rejects as "the file is not a readable
image". `accept="image/*"` is both broader for the picker and narrower in what
actually arrives. If HEIC support is ever wanted for its own sake (an Android
or desktop user uploading a `.heic` file), add `pillow-heif` and register the
opener; the accept list is not where that gets fixed.

**Nothing may be added to `SpecialistItemDraft`.** That model is the wire schema:
`_schema_for` builds the strict structured-output schema from it, and
`strict_schema` makes every field required. A field the model has no way to know
about therefore becomes a field it is *forced to invent*. `also_raised_by` lives
one layer up on `SpecialistItem`, which the model never sees, and the lift from
draft to item happens at the end of `run_specialist`. Anything the pipeline
learns about an item after the model returns belongs there too.

**A hardcoded list of migrations in a test will rot.** `test_api_isolation.py`
listed the first four by name, so 0005, 0006 and 0007 were silently absent from
the test schema — a column that existed in production did not exist under test,
and the first thing that noticed was a query failing at runtime. It globs the
directory now. `test_retrieval_cap.py` and `test_tenant_session.py` still list
theirs deliberately: they build a schema *without* RLS on purpose, and globbing
would apply 0004 and break that.

---

## 8. Deployment to Railway

**Deployed and running**, Railway project `scintillating-expression`, EU West:

| | |
|---|---|
| Frontend | https://ravishing-courage-production-7828.up.railway.app |
| API | https://vmlab-phase12-production.up.railway.app |

Health checks: `/health` reports the environment, `/health/db` returns live
tenant and chunk counts. Neither requires a token, so both are safe to curl
when something looks wrong.

Sign-in does not work yet — see the SMTP gap in §10. The site loads and the
API answers; nobody outside the team can get past the login screen.

Two services from the one repo, each with its own **Root Directory** — that
setting is what makes the monorepo work. Without it Railpack inspects the repo
root, finds no Python and no `package.json`, and fails during "Build image"
having never looked inside `apps/`.

Build and start commands live in `apps/api/railway.json` and
`apps/web/railway.json`, so they are versioned rather than typed into a
dashboard nobody else can see. Railway reads that file from the service's root
directory; there is nothing to configure by hand beyond the root directory
itself and the variables.

### The API service

| Setting | Value |
|---|---|
| Root Directory | `apps/api` |
| Region | `europe-west4` (Amsterdam) — Railway has no London region; this is the closest to the `eu-west-2` database |
| Everything else | from `railway.json` |

Variables — all of §2, plus one that only matters here:

```
ENVIRONMENT=production
CORS_ALLOWED_ORIGINS=https://<the web service domain>
DATABASE_URL=...            # session pooler, password percent-encoded
SUPABASE_URL=...
SUPABASE_ANON_KEY=...
SUPABASE_SERVICE_ROLE_KEY=...
OPENROUTER_API_KEY=...
```

Leave `LANGSMITH_TRACING` unset. Enabling it uploads retrieved corpus text —
the client's confidential material — to a third party.

**`CORS_ALLOWED_ORIGINS` is not optional in production.** The API and the
frontend are different origins once deployed, so with it empty every browser
request fails preflight and the UI looks broken while the API answers `curl`
perfectly. Startup logs a warning when production runs without it. It is
chicken-and-egg with the web service's domain: deploy the API, deploy the web
service, then come back and set this.

### The web service

| Setting | Value |
|---|---|
| Root Directory | `apps/web` |
| Region | same as the API |

```
NEXT_PUBLIC_API_URL=https://<the API service domain>
NEXT_PUBLIC_SUPABASE_URL=...
NEXT_PUBLIC_SUPABASE_ANON_KEY=...
```

Next.js inlines `NEXT_PUBLIC_*` at **build** time, not at run time. Changing one
requires a redeploy, not a restart — and the API must have a domain before the
web build runs.

### Supabase, after the domains exist

Authentication → URL Configuration: set **Site URL** to the web service's domain
and add it to **Redirect URLs**. The login page derives its magic-link redirect
from `window.location.origin`, so the code needs no change — but Supabase
refuses redirects to origins it does not know, and the link silently bounces.

Sign-in also needs real SMTP configured (§10). Until it is, nobody outside the
team can log in to the deployed instance.

### Order of operations

1. Deploy the API. Confirm `GET /health` returns `{"status":"ok"}` and
   `GET /health/db` reports the tenant and chunk counts.
2. Deploy the web service with `NEXT_PUBLIC_API_URL` pointing at it.
3. Set `CORS_ALLOWED_ORIGINS` on the API to the web domain; redeploy the API.
4. Add both URLs to Supabase auth configuration.
5. Re-run the §9 verification against the deployed environment. Passing locally
   is not the same claim.

### Two things that will bite

**Keep both services at one replica.** An analysis runs as a detached
`asyncio` task inside the process that accepted the upload
(`analyses.py:226`). A second replica cannot report progress for a run it is
not hosting, and a redeploy mid-analysis strands that row in `processing`
forever — there is no queue and no resume.

**The repo belongs to Abdul's GitHub account.** Deploying from GitHub needs the
Railway app installed on `abduld237/VMlab-phase1.2`, which only someone with
admin on that repo can authorise. `railway up` from the CLI uploads the working
tree directly and needs no GitHub connection at all.

**A trailing slash on `NEXT_PUBLIC_API_URL` used to break every request**, and
the symptom pointed nowhere near the cause. `https://…app/` builds
`https://…app//api/uploads`, which matches no route, so FastAPI answers with
its framework default `{"detail":"Not Found"}` — capitalised, unlike our own
lowercase `"not found"` — and the UI shows "Not Found" under the upload form as
though the record were missing. `lib/api.ts` now strips trailing slashes, so
the value is forgiving. The capitalisation is still the tell: **"Not Found"
means the route does not exist; "not found" means RLS returned no rows.**

**Give the web service only its three `NEXT_PUBLIC_` variables.** Pasting the
API's block into it puts `SUPABASE_SERVICE_ROLE_KEY`, `OPENROUTER_API_KEY` and
`DATABASE_URL` on a service that serves HTML and nothing else. Next.js inlines
only `NEXT_PUBLIC_*` into the bundle, so this does not leak to browsers — but
the service-role key bypasses RLS entirely and has no business being there.
Delete anything else from that service, including the retired
`NEXT_PUBLIC_ALLOW_PASSWORD_LOGIN`, which nothing reads any more.

---

## 9. Verification checklist

Against the environment you intend to demonstrate:

1. Log in as a tenant-A user, land in tenant A's workspace.
2. Upload a display photo; confirm the object is under `tenant/{A}/…`.
3. Watch the analysis complete; record actual latency.
4. Confirm citations resolve — pick a cited rule id and find it in `kb_cards`.
5. Confirm three visually distinct perspectives, 3–5 items each, with a reason
   and confidence on every item.
6. Confirm three ranked actions with effort tags, and a trade-off statement
   where specialists disagree.
7. Submit feedback; confirm the row lands against the right analysis and tenant.
8. **Isolation:** authenticate as tenant B and request tenant A's analysis id and
   storage object directly. Both must fail server-side, not merely be hidden.
9. Run the benchmark set and confirm at least 90% complete and p90 inside 60s:

   ```bash
   .venv/bin/python scripts/benchmark_latency.py --limit 20 --label <name>
   .venv/bin/python scripts/benchmark_latency.py --compare final <name>
   ```

   The harness runs the real graph against the live knowledge base without
   writing analysis rows, and reports per-stage timings, the provider that
   served each call, retry counts and cost. Runs are kept in
   `data/benchmark-runs/`, so `--compare` works across days. Change one thing
   at a time and re-measure; bundled changes cannot be attributed.

---

## 10. Known gaps

- **Nothing tests a push before it goes live.** Both services deploy on every push to
  `main`. Run the tests first, and check `GET /health/db` and one review afterwards.
- **Coverage is uneven by domain.** Commercial has a mature bespoke corpus;
  Creative VM and Retail Psychology are thinner, so Commercial output reads
  sharper. That is a property of the source material, not a pipeline fault —
  do not debug it as one.
- **Retail psychology rule ids are sparse** (9 of 2,302 chunks). The domain is
  dominated by one 1,792-chunk third-party handbook with no rule ids at all.
- **Sign-up needs working email.** Confirmation and password-reset emails go
  through Supabase, whose built-in mailer allows only a few messages an hour and
  will not deliver to arbitrary addresses. Configure real SMTP in
  `Authentication → SMTP` — with an account the client owns, such as Resend —
  before sign-up is announced. Until then, confirmation emails never arrive.
- Test users `remon@vmlab.test` (Pilot Retailer One, admin) and
  `tenant-b@vmlab.test` (Pilot Retailer Two, user) exist for isolation testing.
  Delete both before any real pilot — and note that `tenant-b@vmlab.test` now
  shares Pilot Retailer Two with Abdul, so it can read anything he analyses.
  That is RLS working as designed, not a leak, but it is a test account sitting
  inside a real workspace and it should go.
- **The duplicate rule is calibrated on two analyses, not twenty.** Every
  hand-labelled duplicate in those two is caught with no false positives, and
  the synthetic cases cover the degenerate ends, but two photographs is a small
  sample for a threshold. Read all three sections of a few more real analyses
  before treating `duplicate_sigma` as settled. It currently under-removes by
  design: the weakest real duplicate measured (0.223 centred) sits close enough
  to the strongest distinct pair (0.232 in another run) that catching it
  reliably would mean deleting genuine findings.
- **The design deck has four specialists; the system has three.** The Priority
  Studio screen in `Presentation.pdf` adds a *Graphic Design* agent covering
  messaging, hierarchy and signage clarity. Three is wired into the
  `public.perspective` enum, the RLS policies, the schemas and the UI, so a
  fourth is a Phase 2 scope item rather than an omission. Say so rather than
  letting the client read three sliders against his four-slider design as an
  oversight.

---

## 11. Roles and provisioning

Two roles per tenant, `admin` and `user`, on `profiles`. Authorisation is the
database's: `brand_identity_admin_write` requires `is_tenant_admin()`, and the
route handler deliberately contains no role check of its own, so there is
nothing that can drift out of step with the policy.

**Provisioning is automatic for anyone who signs up.** `/signup` calls
Supabase's `signUp` with `self_signup: true` in the user metadata, and the
`handle_new_user()` trigger (migration `0008`) creates, in the same transaction:
a new tenant named after the company (or "{name}'s workspace"), that tenant's
brand row, and an **admin** profile. The person lands in their own workspace
with nothing for anyone to do.

Three properties worth knowing before changing it:

- **It is opt-in.** Users created any other way — the Supabase dashboard, a
  script, a future invitation that must join an *existing* workspace — carry no
  flag and get nothing. Without that, inviting someone would also silently hand
  them a second, empty workspace.
- **Metadata cannot steer it.** The flag and the names come from the browser,
  so the trigger acts on none of them for anything that matters: it always
  creates a *new* tenant and always makes its creator the admin. A request naming
  another tenant's id, or asking for a role, is ignored — there is a test for it.
- **A failure inside it fails the sign-up**, with an error the user cannot act
  on. That is why the slug logic survives a company name made of nothing but
  symbols, and why the trigger is short.

The login box can no longer create accounts. Supabase's magic-link call defaults
to `shouldCreateUser: true`, which used to mint a workspace-less auth user for
any unknown address; it now passes `false`.

**Manual provisioning still exists for the cases sign-up does not cover** —
putting a second person into an existing workspace, or repairing an account
created before `0008`. `authenticated` has no `insert` on `profiles`, so that
still takes database access:

```bash
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 \
     -v email=them@example.com -v tenant=pilot-three -v role=user \
     -v name='Their Name' -f db/provision_user.sql
```

A signed-in user with no profile row still gets **403 "user is not assigned to a
workspace"** from `deps.py`. After `0008` that only happens to accounts created
outside the sign-up page.

**Each new workspace is capped at 5 analyses a day** (`tenants.daily_analysis_limit`).
Open sign-up means a stranger can run analyses on the client's model account,
and until billing exists the cap is the only thing in the way. The three pilot
workspaces carry `null` — unlimited. Change one with
`update public.tenants set daily_analysis_limit = 20 where slug = '…'`. The
capture screen shows how many are left today.

The workspace assignments as they stand: Abdul is admin of **Pilot Retailer
Two** (`pilot-two`), which was the empty one — the other two hold test
analyses. The tenant names are still the placeholders from
`0005_seed_tenants.sql`; renaming one to a real retailer is
`update public.tenants set name = '…' where slug = 'pilot-two'`, and nothing
references the name.

### A privilege escalation that was live, and how it was found

`profiles_update_self` originally let a user update their own row and checked
only that they did not change tenant. Nothing constrained `role`, so any
standard user could set themselves to `admin` and gain every admin permission in
their workspace — including rewriting the brand profile that conditions every
analysis the whole tenant runs.

It was not reachable only through our API. **Supabase publishes PostgREST at
`/rest/v1/` against the same tables under the same RLS**, so a user's own
session token plus the publishable anon key — both in the browser by design —
were enough:

```
PATCH /rest/v1/profiles?user_id=eq.<self>   {"role": "admin"}
```

Confirmed against the live project: 200, role `admin`, after which a brand write
refused with 403 seconds earlier succeeded. Fixed in migration
`0006_profile_privilege_escalation.sql` and asserted in `db/test/`.

**The lesson generalises.** Our API is not the only door to this database. Any
policy that is loose enough to matter is reachable directly over PostgREST with
credentials the browser already has. Review RLS policies as though the API did
not exist, and prefer `db/test/run.sh` — which drives SQL directly — over
API-level tests when checking an authorisation boundary.
