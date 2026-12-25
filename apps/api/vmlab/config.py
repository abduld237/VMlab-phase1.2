"""Runtime configuration, read from the environment.

Everything the client is paying for runs through OpenRouter, so there is one
model gateway and one key here rather than a provider per capability. Model IDs
are configurable because swapping models without touching pipeline code was an
explicit promise in the technical approach document (§3).
"""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

# The repo root, four levels up from apps/api/vmlab/config.py. Resolved from
# __file__ rather than the working directory so `uvicorn` started from apps/api
# and `pytest` started from the root both find the same file.
#
# Deployment flattens this. Railway's Root Directory setting copies apps/api to
# the image root, leaving only /app/vmlab/config.py -- three levels, and
# parents[3] is an IndexError raised at import, before logging exists to report
# it. There is no repo root there and nothing needs one: the .env files below
# do not exist in a container, and injected environment variables outrank them
# anyway. So fall back to the deepest parent rather than failing to start.
_CONFIG_PARENTS = Path(__file__).resolve().parents
_REPO_ROOT = _CONFIG_PARENTS[3] if len(_CONFIG_PARENTS) > 3 else _CONFIG_PARENTS[-1]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        # Repo-root .env first, then a local override beside the API if one
        # exists. Real environment variables still win over both, which is what
        # makes Railway's injected config authoritative in deployment.
        env_file=(_REPO_ROOT / ".env", _REPO_ROOT / "apps" / "api" / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    environment: str = "development"

    # Browser origins allowed to call this API, comma separated. Empty in
    # development, where any origin is accepted; required in production, where
    # the deployed frontend is a different origin to the API and every request
    # fails preflight without it. Set it to the web service's public URL, e.g.
    # `https://vmlab-web-production.up.railway.app`.
    cors_allowed_origins: str = ""

    # --- Database ----------------------------------------------------------
    database_url: str = "postgresql://postgres:vmlab@localhost:55432/vmlab"

    # --- Supabase ----------------------------------------------------------
    supabase_url: str = ""
    supabase_anon_key: str = ""
    # Used to verify access tokens. Without it the API cannot authenticate, and
    # deliberately fails closed rather than skipping signature verification.
    supabase_jwt_secret: str = ""
    # Server-side only. Bypasses RLS, so it must never reach the browser --
    # ingestion and admin tasks use it, request handling never does.
    supabase_service_role_key: str = ""
    storage_bucket: str = "display-uploads"

    # --- OpenRouter --------------------------------------------------------
    openrouter_api_key: str = ""
    openrouter_base_url: str = "https://openrouter.ai/api/v1"

    # --- OpenAI (direct) -----------------------------------------------------
    # A model id written `openai:<id>` -- e.g. `openai:gpt-6.2-sol` -- is sent to
    # OpenAI's own API with this key; any other id still goes to OpenRouter. That
    # keeps every call site unchanged: switching provider is a .env edit.
    # Embeddings stay on OpenRouter whatever the chat models are, because moving
    # them means re-embedding the whole knowledge base.
    openai_api_key: str = ""
    openai_base_url: str = "https://api.openai.com/v1"
    # OpenAI does not report cost, so it is computed from token usage at these
    # prices (USD per million tokens, Standard tier, short context), checked on
    # developers.openai.com/api/docs/pricing on 2026-12-16. Update them if the
    # model or OpenAI's prices change, or reported costs will drift.
    openai_price_prompt: float = 2.00
    openai_price_cached_prompt: float = 0.10
    # Storing a prompt for reuse costs 1.25 times the input rate. OpenAI does it by
    # default on every call over 1,024 tokens, whether or not it is ever read back.
    openai_price_cache_write: float = 2.50
    openai_price_completion: float = 10.00
    openai_image_price_text_in: float = 5.00
    openai_image_price_image_in: float = 8.00
    openai_image_price_image_out: float = 30.00
    # Image edits: medium quality was measured at 11-16s and about $0.06 an
    # image on two benchmark photos; high quality is slower and dearer.
    openai_image_quality: str = "medium"

    # All three IDs were checked against OpenRouter's live /models listing on
    # 2026-08-04. Verify again before changing one -- the catalogue moves fast
    # and a stale ID fails at request time, not at startup.

    # Vision model for evidence extraction: one call per analysis, and for a
    # long time the single slowest stage in the pipeline by a wide margin.
    #
    # Measured on six benchmark photographs, mean wall time per call:
    #
    #   qwen/qwen3.7-flash                44.1s   6-7 observations
    #   qwen/qwen3.7-flash, thinking off  23.7s   5 observations, thinner notes
    #   google/gemini-2.5-flash-lite       6.1s   6-7 observations
    #
    # qwen is served by exactly one endpoint at 24 tokens/second, so there is no
    # routing fix for it and its reasoning-effort setting is ignored -- only
    # disabling thinking outright moves it, and that costs evidence detail.
    # gemini-2.5-flash-lite is served by five endpoints, honours the controlled
    # vocabulary in the schema more faithfully, and supports strict structured
    # outputs, which removes the retry risk from the most expensive call.
    #
    # It costs $0.10/M in against qwen's $0.03/M -- about $0.0004 more per
    # analysis, which is noise inside the $0.01-0.05 quoted to the client.
    #
    # One known trait: it reports model_confidence as 1.0 on almost every
    # observation, where qwen discriminates between 0.8 and 0.95. That affects
    # the internal evidence record, not the confidence shown to the user, which
    # comes from the specialists. Worth revisiting if the evidence confidence
    # ever drives a decision.
    #
    # Any replacement must support structured outputs, or the strict-schema
    # request below will find no eligible provider and fail with a 404.
    vision_model: str = "google/gemini-2.5-flash-lite"
    # The planner, the three specialists, the synthesiser and revisions.
    #
    # It takes images: each specialist sees the photo as well as the extracted
    # evidence (`specialists_see_image`). Chosen 2026-11-10 over
    # openai/gpt-oss-120b (text-only, used until then) for stronger domain
    # reasoning grounded in what is visible; claude-sonnet-5.5 and
    # gpt-6.1-terra were the other candidates. About $0.83/M in, $4.12/M out.
    # Any replacement must accept images (or switch specialists_see_image off)
    # and support strict structured outputs -- scripts/check_models.py checks.
    reasoning_model: str = "google/gemini-3.8-flash"
    # Open-weight, 1024 dimensions -- fits pgvector's 2000-dim HNSW ceiling
    # natively. Changing this requires re-embedding the corpus and a migration.
    # Embedding models are not returned by /models, so this one is taken from
    # OpenRouter's embeddings collection and confirmed by scripts/check_models.py.
    embedding_model: str = "baai/bge-m3"
    embedding_dimensions: int = 1024

    # --- Provider routing ---------------------------------------------------
    # One model id is not one service. openai/gpt-oss-120b is served by twenty
    # endpoints whose measured throughput spans 18 to 940 tokens/second, and
    # OpenRouter routes by *price* unless told otherwise -- so the default picks
    # from the slow tail. That, not the prompts, is what made the same analysis
    # take 119s one run and 360s the next: identical work, identical token
    # counts, whichever cheap provider happened to catch the call.
    #
    # Sorting by throughput with a price ceiling buys the fast mid-tier
    # (Groq, Nebius, BaseTen at 240-395 tok/s) while excluding the premium tier.
    # Prices are US dollars per million tokens. Set provider_sort to "" to
    # restore OpenRouter's default routing.
    provider_sort: str = "throughput"
    #
    # The ceiling has to sit above the reasoning model's own price or no
    # provider qualifies and every call fails: it was 0.15/0.60 for
    # gpt-oss-120b, and gemini-3.8-flash lists at 0.83/4.12.
    provider_max_price_prompt: float = 1.0
    provider_max_price_completion: float = 5.0
    # Only route to providers that honour every parameter we send. Without it a
    # request asking for a strict JSON schema can land on a provider that
    # ignores it and answers in prose.
    provider_require_parameters: bool = True

    # How hard the reasoning model thinks before answering. Empty leaves it at
    # the model's own default, which is deliberately what we do.
    #
    # "low" was tried and measured against the default on the same eight images:
    # it saved 2.5s (p50 15.1s against 17.6s) and a third of the cost, but
    # returned 17% fewer citations (31.6 per run against 38.0) and dropped the
    # thinnest perspective from four items to three. Once routing made both
    # options finish in under twenty seconds, spending 2.5s on better-supported
    # findings was the easy trade -- the client judges this on whether the
    # recommendations are useful, and a citation is what makes one checkable.
    #
    # Set to "low" if latency ever becomes tight again; it is the cheapest
    # remaining lever and it costs evidence quality rather than correctness.
    #
    # That was gpt-oss-120b. With google/gemini-3.8-flash (2026-11-10) the
    # measurement went the other way, on the same wall-bay photo:
    #
    #   default thinking  145s  $0.079  4/4/4 points, 3 actions, all cited
    #   "low"              32s  $0.028  4/4/4 points, 3 actions, all cited
    #
    # Default thinking pushed specialists to 25-70s each, the planner and the
    # duplicate judge past their deadlines, and the review to 2.5 minutes. Low
    # (no hidden thinking on this model) read the same details off the photo --
    # it quoted the promotion sign -- for a quarter of the time. "" restores
    # the model's default thinking if depth ever matters more than speed.
    reasoning_effort: str = "low"
    # Strict provider-side schema enforcement, so a malformed response cannot
    # happen rather than being caught and retried. Every retry is a duplicate
    # call, and the retry tail is where the worst latency lives.
    use_strict_schemas: bool = True

    # Each specialist (first pass, backfill and revision) receives the display
    # photo beside the extracted evidence, so its points can rest on what is
    # actually visible rather than on another model's description of it. The
    # photo goes as a smaller copy: it is sent to three or more calls per
    # review. Switch off if a text-only reasoning model is ever configured.
    specialists_see_image: bool = True
    # Extra output tokens on every call to the reasoning model, for its hidden
    # thinking. gemini-3.8-flash thinks before answering (650-1650 tokens on a
    # specialist task, measured; it cannot be switched off) and those tokens
    # count against max_tokens, so the old caps cut the JSON off mid-string and
    # every retry hit the same wall. A cap, not a spend: only what the model
    # actually generates is billed.
    reasoning_token_headroom: int = 6000
    agent_image_max_px: int = 1024

    # --- Multimodal knowledge (retrieval/multimodal.py) ----------------------
    # "multimodal": reviews use the picture-and-text index, with hybrid search,
    # reranking and the standards' own pictures shown to the planner and the
    # specialists. "text": the review exactly as it was before 2026-12-19 -- one
    # embedding search over text passages. Setting it to "text" is the way back.
    knowledge_mode: Literal["multimodal", "text"] = "multimodal"
    # Vectors from two embedding models can never be compared, so the new index
    # has its own model and its own table (kb_cards). Today's kb_chunks stay on
    # EMBEDDING_MODEL. 1024 of the model's 3072 dimensions: a third of the memory.
    knowledge_embedding_model: str = "openai:text-embedding-3-large"
    knowledge_embedding_dimensions: int = 1024
    # Private bucket of page pictures. No signed-in user can read it: the pages are
    # the client's confidential standards.
    knowledge_bucket: str = "kb-pages"
    # Use the finder notes (kb_card_vectors) when they are published: more ways to find a
    # page, and more candidates for the reranker. False is the search of 2026-12-19.
    knowledge_finder_notes: bool = True
    # Also let a model read the standards' list of contents and pick the rules for what it
    # saw. Needs the finder notes; without them the search is the earlier one throughout.
    knowledge_contents_search: bool = True
    # Looks at the display photo for what is out of place, and writes the search questions.
    knowledge_question_model: str = "openai:gpt-6.2-sol"
    # Compares the display photo with the best candidates, pictures included. OpenAI has
    # no reranking model, so a vision model does it.
    knowledge_rerank_model: str = "openai:gpt-6.2-sol"
    # Pages shown to the whole team, and text passages to each specialist.
    knowledge_pages: int = 10
    # Of those, pages the display does not break but that say how to do well what it does.
    knowledge_choice_pages: int = 4
    knowledge_passages: int = 2
    # The short object list the agents read (graph/nodes/inventory.py). Empty model
    # means reasoning_model; 0 objects switches the step off.
    object_list_model: str = ""
    object_list_max: int = 16
    object_list_timeout_seconds: float = 25.0
    # How hard the vision model thinks about the evidence record. The fallback review
    # leaves it at the model's default, as before.
    evidence_reasoning_effort: str = "low"
    # How long a review waits for the index when it arrives before it is loaded. After
    # that the review runs on the old search rather than fail.
    knowledge_load_timeout_seconds: float = 20.0
    # Past these the search goes on without embeddings, or without reranking. Without
    # questions there is nothing to search for, and the review uses the earlier search.
    knowledge_question_timeout_seconds: float = 18.0
    knowledge_embed_timeout_seconds: float = 6.0
    knowledge_contents_timeout_seconds: float = 12.0
    knowledge_contents_hedge_seconds: float = 8.0
    knowledge_rerank_timeout_seconds: float = 18.0
    # Now and then a call takes several times as long as the rest: one of 48s was seen where
    # 7s is usual. Past these a second copy is sent and the first answer used. Both are
    # counted in the cost.
    knowledge_question_hedge_seconds: float = 9.0
    knowledge_rerank_hedge_seconds: float = 9.0
    review_hedge_seconds: float = 18.0

    # --- Pipeline limits ---------------------------------------------------
    # The client's own Photo Standards sheet specifies a 1600px long edge, so
    # the pipeline resizes to match what its knowledge base was written around.
    image_long_edge_px: int = 1600
    max_upload_bytes: int = 15 * 1024 * 1024
    # PRD §8 targets a result inside 60s. Measured over all twenty benchmark
    # photographs from Dhaka against the live knowledge base: p50 14.5s, p90
    # 18.1s, slowest 20.5s, 20 of 20 inside the target.
    #
    # This is the backstop before a run is abandoned, not the expected duration.
    # 120s is roughly six times the slowest measured run, which leaves room for
    # a bad provider day without letting a genuinely stuck analysis sit for
    # seven minutes. It was 420s when a normal run took 200-360s.
    #
    # A previous version of this comment blamed the latency on the Dhaka-to-
    # London database round trip. That was wrong, and worth recording as wrong:
    # retrieval was 6-8s of a 119-360s run. The cost was provider routing --
    # OpenRouter sorts by price by default, and the cheapest endpoints serving
    # our reasoning model run at 18-25 tokens/second against Groq's 395.
    #
    # Raised to 180 on 2026-11-10 with the switch to google/gemini-3.8-flash,
    # which thinks before it answers and cannot be told not to.
    analysis_timeout_seconds: int = 180
    retrieval_top_k: int = 8
    # Extra slots per specialist for third-party research (authority 'guidance':
    # the academic papers ingested 2026-11-26 and the five in the Commercial
    # folder). Without them research never reached a prompt; see the research
    # CTE in retrieval/retriever.py. 0 turns research off.
    retrieval_research_quota: int = 2

    # When two findings from *different* perspectives are the same point, so the
    # lower-weighted one is dropped and the survivor credits it. See
    # graph/nodes/reconcile.py.
    #
    # A fixed cosine threshold was tried first and does not work, which is worth
    # recording because it is the obvious thing to reach for again. Measured on
    # two real analyses against hand-labelled duplicates:
    #
    #   run          true duplicates      first genuinely distinct pair
    #   balanced     .858 .836 .807 .785  .775
    #   lopsided     .754 .719            .683
    #
    # The bands do not overlap *within* a run, but they sit at different heights
    # *between* runs -- a threshold catching the lopsided run's duplicates at
    # .719 would delete four distinct findings from the balanced one. There is
    # no single number that works, because the absolute level tracks how much
    # vocabulary a given photograph's findings happen to share.
    #
    # So the comparison is relative to each analysis's own spread, on
    # mean-centred vectors -- centring removes the "this display" component that
    # every finding shares and that inflates the baseline. A pair is a duplicate
    # when it sits at least `duplicate_sigma` deviations above the *median* of
    # that analysis's cross-perspective pairs, measured by median absolute
    # deviation and scaled by 1.4826 so the number reads as a normal sigma.
    #
    # Median and MAD rather than mean and standard deviation, because both of
    # those are moved by the very outliers being looked for. Two cases show it:
    # an analysis with no duplicates has a tight distribution, so its most
    # similar pair sits two standard deviations out by construction and gets
    # struck; and an analysis where nearly every finding is duplicated inflates
    # the standard deviation so far that the bar rises above every real
    # duplicate and nothing is caught at all. The robust statistics handle both
    # -- verified on the two runs above plus six synthetic distributions from
    # zero duplicates to all-duplicates, with every labelled duplicate caught
    # and no false positives.
    #
    # 3.5 is the middle of a working range of roughly 3.0 to 3.9 on that set,
    # rather than a value fitted to it. Lower it to remove more, raise it to
    # remove less. Recalibrate by reading all three sections of real analyses;
    # stub embeddings tell you nothing.
    duplicate_sigma: float = 3.5
    # The floor is what stops a relative rule manufacturing duplicates in a
    # report that has none: some pair is always the furthest out. Nothing below
    # this is a duplicate however far from its own distribution it sits. 0.20
    # sits under the weakest real duplicate measured (0.223) and over the
    # strongest genuinely distinct pair in the run that produced it (0.075).
    duplicate_similarity_floor: float = 0.20
    # How long to wait for the one embedding call reconciliation needs before
    # giving up on it. Measured at 2.3s, 3.5s and once 21.7s -- that last one on
    # a rate-limited endpoint backing off, which is exactly the case worth
    # capping. A tidier report is not worth a third of the 60s budget, and the
    # stage already degrades to passing findings through untouched.
    reconcile_embed_timeout_seconds: float = 8.0
    # The duplicate judge reads every item and groups those making the same
    # point; it is what makes "no agent repeats another" a guarantee. If it
    # overruns or fails, the embedding rule above takes over for that analysis,
    # and the switch is recorded in the analysis errors.
    duplicate_judge_timeout_seconds: float = 20.0
    # Whether a section left short by the duplicate check is asked for new
    # points. Off by default, on measurement: once the planner was in place,
    # replacements repeated something again in eight of nine backfills and were
    # dropped, so sections ended short anyway -- while the extra specialist call
    # and second judge pass added 10-15s and caused both runs over 60s. A short
    # section is recorded in the analysis errors either way.
    duplicate_backfill_enabled: bool = False
    # The planner divides the display's issues between the specialists before
    # they run, which is what keeps them from writing the same point in the first
    # place; the judge above is then a safety net that rarely has anything to do.
    # Empty model means reasoning_model. If the planner fails or overruns, the
    # specialists run unassigned as they did before it existed.
    planner_model: str = ""
    # Medium, not low: measured on the benchmark photos, low effort split one
    # problem between two owners (prices to commercial, "missing price cues" to
    # retail_psychology) where medium merged it, for about two seconds more --
    # mostly hidden, since the planner runs alongside retrieval.
    #
    # Low for gemini-3.8-flash: medium thought for 30s+ and timed out, where low
    # planned all nine issues in 5s on the same photo.
    planner_reasoning_effort: str = "low"
    # Medium effort usually plans in 3-8s, with a tail to 17s. At 12s two
    # analyses in twenty lost their plan and dropped twice as many points, so 15
    # trades a little worst-case latency for that.
    # Raised to 30 for gemini-3.8-flash, whose medium-effort thinking overran
    # 15 on the first live runs; it still runs alongside retrieval.
    planner_timeout_seconds: float = 30.0
    # The multimodal planner reads the photo and a dozen illustrated pages first: 10-15s
    # usually, with a tail.
    page_planner_timeout_seconds: float = 45.0

    # --- Approved feedback --------------------------------------------------
    # Approved feedback on one agent makes that agent revise its review of the
    # analysis (shown beside the original), and every later analysis in the
    # workspace reads the workspace's approved feedback. One revision costs about
    # one specialist call plus a duplicate check: roughly $0.002 and 10-20s.
    revision_enabled: bool = True
    revision_timeout_seconds: float = 60.0
    feedback_guidance_enabled: bool = True

    # --- Feedback sentiment ------------------------------------------------
    # Written feedback is classified as positive, neutral or negative, and only
    # confidently positive feedback is approved without a person looking at it.
    # Everything else waits for a workspace admin -- nothing is discarded,
    # because negative feedback is the most useful signal the product gets.
    #
    # A small, cheap model is plenty for three-way sentiment on a short comment:
    # about $0.0001 a classification. It must support strict structured outputs.
    sentiment_model: str = "google/gemini-2.5-flash-lite"
    # Below this the classifier's "positive" is not trusted to bypass review.
    # Raising it sends more to the admin; lowering it approves more on its own.
    sentiment_approval_threshold: float = 0.7
    # Classification runs inside the feedback request, so it is capped. Running
    # out of time leaves the feedback pending review -- never approved.
    sentiment_timeout_seconds: float = 8.0

    # --- The picture of the changes ------------------------------------------
    # Made after the text review is saved. Since 25 December 2026 it is the user's own
    # photo with every point marked in it (image_mode, below), and no image model is asked.
    #
    # image_edit_model is for the picture before that, image_mode "reset": the photo is
    # edited to show the top three actions applied -- the deck's "Before / After" view. It
    # is labelled illustrative in the interface, because it is.
    #
    # Measured on real photos from the live database, 2026-10-15:
    #
    #   gemini-3.1-flash-lite-image   9s  $0.034   redraws the scene: replaced the
    #                                              place settings, removed the table
    #                                              runner, invented a brand logo
    #   gemini-2.5-flash-image       11-20s $0.039  edits: keeps the room, furniture
    #                                              and products; changes only what
    #                                              the actions ask for
    #
    # The cheaper model is not an editor, so 2.5-flash-image was the default
    # until 2026-11-10, when google/gemini-nano-banana-2.1 replaced it at the
    # same ~$0.04 an image (14s on a test edit) as the newer, stronger editor.
    # Both earlier models invented legible prices until the prompt forbade them
    # (visualise.py); that rule matters as much as the model. Any replacement
    # must accept an image as input and return one -- check with OpenRouter's
    # /models before switching. 2026-12-16: OpenAI's gpt-image-2.6-flare is the
    # editor when the openai: models are configured (see openrouter.py).
    image_generation_enabled: bool = True
    image_edit_model: str = "google/gemini-nano-banana-2.1"
    # Generous: a slow image only delays the picture, never the review, which
    # is already on screen by the time this starts.
    image_timeout_seconds: float = 90.0
    # What the picture shows. "marks": the user's own photo, unchanged, with every point of
    # the review at its place, and what should stand elsewhere slides there (graph/marks.py;
    # needs migration 0013). About $0.05 and 16 s, 25 December 2026. "reset": the whole
    # display tidied up in one AI edit, which also changed the goods themselves in every
    # picture that was looked at. It is the way back.
    image_mode: Literal["reset", "marks"] = "marks"
    marks_timeout_seconds: float = 60.0
    # The rest is for an after-image that moves the real items (graph/rearrange.py). It
    # missed its test twice (docs/after-image-protocol.md), so the app does not offer it;
    # scripts/test_pictures.py still runs it. "marks" shares its effort setting.
    rearrange_max_changes: int = 4
    # The whole picture, and until when a refused place gets its second try.
    rearrange_timeout_seconds: float = 100.0
    rearrange_retry_within_seconds: float = 45.0
    # How large one place is drawn. The image model takes no fewer than 655,360 pixels.
    # It only fills the gap where an item stood, so the lowest quality is enough: $0.032
    # instead of $0.053 an edit, 25 December 2026.
    rearrange_edit_pixels: int = 700_000
    rearrange_edit_pixels_most: int = 1_200_000
    rearrange_quality: str = "low"
    # "low" keeps an edit to the one thing asked for (OpenAI's image guide).
    rearrange_complexity: str = "low"
    # A red line around what is taken away, sent as a separate layer.
    rearrange_marks: bool = True
    rearrange_effort: str = "low"
    # Compares each place before and after. Empty means reasoning_model.
    rearrange_check_model: str = ""

    # --- Traffic-light inventory (graph/nodes/inventory.py) -----------------
    # Every visible object boxed and rated green/amber/red, after the review is
    # saved. Off since 2026-12-19: the view was taken out of the app, so the run
    # would cost about $0.065 a photo for something nobody sees. Switch it on to
    # score the boxes against an expert's reference list. Empty model means
    # reasoning_model. Box quality varies a lot between
    # models (feasibility test 2026-12-15: qwen/qwen3.8-flash boxed 147 objects
    # on a dense wall where gemini-3.8-flash boxed 37), so this is separate.
    inventory_enabled: bool = False
    inventory_model: str = ""
    inventory_max_tokens: int = 16000
    # A dense wall runs to 150+ objects; gpt-6.2-sol needed over 180s to write
    # them all out (2026-12-16), while a simple window takes under a minute.
    inventory_timeout_seconds: float = 240.0

    # --- Tracing -----------------------------------------------------------
    # LangSmith is off unless explicitly switched on. It is a debugging tool,
    # not part of the product: when enabled, every graph run -- including the
    # retrieved knowledge-base excerpts carried in the prompts -- is uploaded
    # to LangChain's servers. That corpus is the client's confidential
    # material, so the default has to be off and the switch has to be obvious.
    langsmith_tracing: bool = False
    langsmith_api_key: str = ""
    langsmith_endpoint: str = "https://api.smith.langchain.com"
    langsmith_project: str = "vmlab-phase1"

    @property
    def is_production(self) -> bool:
        return self.environment == "production"

    @property
    def cors_origins(self) -> list[str]:
        return [o.strip() for o in self.cors_allowed_origins.split(",") if o.strip()]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
