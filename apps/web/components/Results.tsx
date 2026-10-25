"use client";

/**
 * The results view: three specialist sections, the prioritised top three, and
 * feedback controls.
 *
 * Two PRD constraints shape this file more than anything else. The three
 * perspectives must be visually distinct *without implying one is superior*
 * (§7.1) -- so each gets its own accent colour but identical typography,
 * spacing and ordering weight, and none is ever collapsed by default. And no
 * fabricated percentages or uplifts may be shown as fact, so confidence is
 * rendered as a qualitative band rather than a spurious "87% confident".
 */

import { useState, type ReactNode } from "react";
import {
  EFFORT_LABELS,
  PERSPECTIVE_LABELS,
  submitFeedback,
  type Analysis,
  type AnalysisSection,
  type Perspective,
  type PrioritisedAction,
  type SpecialistItem,
} from "@/lib/api";
import { Button, Card, Chip, Notice, Pill, SectionHeader, TextArea, cx } from "@/components/ui";
import { Check, Sparkles } from "@/components/icons";

/** Short forms, for the "also raised by" line where the full labels crowd. */
const SHORT_LABELS: Record<Perspective, string> = {
  creative_vm: "Creative / VM",
  retail_psychology: "Retail Psychology",
  commercial: "Commercial",
};

/** A coloured top edge per perspective: distinct, equal in weight. */
const EDGE: Record<Perspective, string> = {
  creative_vm: "before:bg-creative",
  retail_psychology: "before:bg-psychology",
  commercial: "before:bg-commercial",
};

const DOT: Record<Perspective, string> = {
  creative_vm: "bg-creative",
  retail_psychology: "bg-psychology",
  commercial: "bg-commercial",
};

/** Confidence as a band, never a fabricated precise figure. */
function confidenceLabel(value: number | null): string {
  if (value === null) return "Unrated";
  if (value >= 0.75) return "High confidence";
  if (value >= 0.5) return "Moderate confidence";
  return "Low confidence";
}

type Verdict = "useful" | "partly_useful" | "not_useful";

const VERDICT_LABELS: Record<Verdict, string> = {
  useful: "Useful",
  partly_useful: "Partly useful",
  not_useful: "Not useful",
};

/** Must match the API's limit on a comment. */
const MAX_COMMENT = 2000;

function Thanks({ children, onDark }: { children: ReactNode; onDark?: boolean }) {
  return (
    <p className={`mt-3 inline-flex items-center gap-1.5 text-xs font-medium ${onDark ? "text-emerald-300" : "text-emerald-700"}`}>
      <Check size={14} strokeWidth={2.2} /> {children}
    </p>
  );
}

/**
 * Rate one recommendation, with an optional comment.
 *
 * Choosing a verdict no longer sends it straight away: it opens a comment box,
 * because the written reason is what makes a rating useful to whoever reviews
 * it. One submission, one row, verdict and comment together.
 *
 * Whether the feedback was approved is deliberately not shown. Approval is an
 * internal review step, and telling someone their criticism is "pending" would
 * read as being ignored.
 */
function FeedbackButtons({
  analysisId,
  target,
  onSent,
  onDark,
}: {
  analysisId: string;
  target: { perspective?: Perspective; item_index?: number; action_rank?: number };
  onSent?: () => void;
  /** Sits on the dark highlight card: outlined light buttons instead of white chips. */
  onDark?: boolean;
}) {
  const [verdict, setVerdict] = useState<Verdict | null>(null);
  const [comment, setComment] = useState("");
  const [sent, setSent] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);

  async function send() {
    if (!verdict) return;
    setBusy(true);
    setFailed(false);
    try {
      await submitFeedback(analysisId, {
        verdict,
        correction: comment.trim() || undefined,
        ...target,
      });
      setSent(true);
      onSent?.();
    } catch {
      setFailed(true);
    } finally {
      setBusy(false);
    }
  }

  if (sent) return <Thanks onDark={onDark}>Thanks — feedback recorded.</Thanks>;

  return (
    <div className="mt-3">
      <div className="flex flex-wrap gap-2">
        {(Object.keys(VERDICT_LABELS) as Verdict[]).map((option) =>
          onDark ? (
            <button
              key={option}
              type="button"
              aria-pressed={verdict === option}
              onClick={() => setVerdict(option)}
              className={`rounded-full border px-3 py-1 text-xs font-medium transition ${
                verdict === option
                  ? "border-white bg-white text-ink"
                  : "border-white/30 text-white/85 hover:border-white/60 hover:text-white"
              }`}
            >
              {VERDICT_LABELS[option]}
            </button>
          ) : (
            <Chip key={option} size="sm" selected={verdict === option} onClick={() => setVerdict(option)}>
              {VERDICT_LABELS[option]}
            </Chip>
          ),
        )}
      </div>

      {verdict && (
        <div className="mt-3 space-y-2">
          <TextArea
            value={comment}
            onChange={(event) => setComment(event.target.value.slice(0, MAX_COMMENT))}
            rows={2}
            placeholder="Anything to add? (optional)"
          />
          <Button size="sm" onClick={send} busy={busy}>
            {busy ? "Sending…" : "Send feedback"}
          </Button>
        </div>
      )}

      {failed && <p className={`mt-2 text-xs ${onDark ? "text-red-300" : "text-red-600"}`}>Could not record that — please try again.</p>}
    </div>
  );
}

/**
 * A written comment on one agent's review as a whole.
 *
 * Separate from the per-recommendation ratings because the question is
 * different: not "was this one point useful?" but "how did this specialist do?"
 * — which is what the client wants to hear about each agent individually.
 */
function AgentFeedback({
  analysisId,
  perspective,
  onSent,
}: {
  analysisId: string;
  perspective: Perspective;
  onSent?: () => void;
}) {
  const [comment, setComment] = useState("");
  const [sent, setSent] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);

  async function send() {
    const text = comment.trim();
    if (!text) return;
    setBusy(true);
    setFailed(false);
    try {
      await submitFeedback(analysisId, { perspective, correction: text });
      setSent(true);
      onSent?.();
    } catch {
      setFailed(true);
    } finally {
      setBusy(false);
    }
  }

  if (sent) {
    return (
      <div className="mt-5 border-t border-line pt-4">
        <Thanks>Thanks — your comments on this review were recorded.</Thanks>
      </div>
    );
  }

  return (
    <div className="mt-5 border-t border-line pt-4">
      <TextArea
        label={`What did you think of the ${SHORT_LABELS[perspective]} review?`}
        value={comment}
        onChange={(event) => setComment(event.target.value.slice(0, MAX_COMMENT))}
        rows={3}
        placeholder="What was useful, what was missing, what was wrong…"
      />
      <div className="mt-2 flex items-center justify-between gap-3">
        <span className="text-xs text-ink-faint">
          {comment.length > MAX_COMMENT - 200 ? `${MAX_COMMENT - comment.length} characters left` : ""}
        </span>
        <Button size="sm" onClick={send} busy={busy} disabled={!comment.trim()}>
          {busy ? "Sending…" : "Send comments"}
        </Button>
      </div>
      {failed && <p className="mt-2 text-xs text-red-600">Could not record that — please try again.</p>}
    </div>
  );
}

function Item({
  item,
  analysisId,
  perspective,
  index,
  readOnly,
  onSent,
}: {
  item: SpecialistItem;
  analysisId: string;
  perspective: Perspective;
  index: number;
  /** The original of a revised review: shown for reference, not rated. */
  readOnly?: boolean;
  onSent?: () => void;
}) {
  return (
    <li className="border-t border-line py-5 first:border-t-0 first:pt-0">
      <p className="text-sm leading-relaxed text-ink-muted">{item.observation}</p>
      <p className="mt-2 text-[0.98rem] font-semibold leading-snug text-ink">{item.recommendation}</p>
      <p className="mt-1.5 text-sm leading-relaxed text-ink-soft">{item.reason}</p>

      <div className="mt-3 flex flex-wrap items-center gap-2 text-xs">
        <Pill>{confidenceLabel(item.confidence)}</Pill>
        {item.supporting_rule_ids.length > 0 && (
          // Rule IDs are the whole basis of the "grounded, not generic" claim,
          // so they are shown rather than hidden behind a disclosure.
          <span className="font-mono text-[0.7rem] text-ink-faint">
            {item.supporting_rule_ids.join(", ")}
          </span>
        )}
        {item.also_raised_by && item.also_raised_by.length > 0 && (
          // Another perspective reached the same conclusion and its copy was
          // removed rather than shown twice. Saying so keeps the corroboration
          // -- two specialists agreeing is a severity signal -- without the
          // reader having to read the same finding again to discover it.
          <Pill tone="violet">
            Also raised by {item.also_raised_by.map((p) => SHORT_LABELS[p]).join(" and ")}
          </Pill>
        )}
      </div>

      {!readOnly && (
        <FeedbackButtons
          analysisId={analysisId}
          target={{ perspective, item_index: index }}
          onSent={onSent}
        />
      )}
    </li>
  );
}

function revisedOn(iso: string | null): string {
  if (!iso) return "";
  return new Date(iso).toLocaleString(undefined, {
    day: "numeric", month: "short", hour: "2-digit", minute: "2-digit",
  });
}

/**
 * One agent's review. Once approved feedback has made the agent revise it, the
 * revision is shown by default and the original stays one click away: what the
 * AI first said is part of the record, and a reader should be able to see what
 * the feedback changed.
 */
function SectionCard({
  section,
  analysisId,
  weight,
  onSent,
}: {
  section: AnalysisSection;
  analysisId: string;
  weight?: number;
  onSent?: () => void;
}) {
  const perspective = section.perspective;
  const [showOriginal, setShowOriginal] = useState(false);
  const revised = section.revised_items;
  const hasRevision = !!revised && revised.length > 0;
  const viewingOriginal = !hasRevision || showOriginal;
  const items = viewingOriginal ? section.items : revised!;

  return (
    <article
      className={cx(
        "relative overflow-hidden rounded-card border border-line bg-white/90 p-5 pt-6 shadow-card sm:p-6 sm:pt-7",
        "before:absolute before:inset-x-0 before:top-0 before:h-1",
        EDGE[perspective],
      )}
    >
      <h3 className="flex items-center gap-2.5 text-base font-semibold text-ink">
        <span className={`h-2.5 w-2.5 shrink-0 rounded-full ${DOT[perspective]}`} />
        {PERSPECTIVE_LABELS[perspective]}
        {weight !== undefined && (
          // The mix is what decided how long this section is and which
          // contested points it kept, so a reader comparing two reviews of the
          // same display needs it on the page.
          <span className="ml-auto shrink-0 rounded-full bg-cream-deep px-2.5 py-0.5 text-xs font-medium text-ink-muted">
            {weight}% priority
          </span>
        )}
      </h3>

      {hasRevision && (
        <div className="mt-3 flex flex-wrap items-center gap-2 text-xs">
          <Pill tone={viewingOriginal ? "neutral" : "violet"}>
            {!viewingOriginal && <Sparkles size={13} />}
            {viewingOriginal
              ? "Original review"
              : `Revised after feedback${section.revised_at ? ` · ${revisedOn(section.revised_at)}` : ""}`}
          </Pill>
          <button
            onClick={() => setShowOriginal((value) => !value)}
            className="rounded-full px-2 py-0.5 font-semibold text-violet-700 hover:bg-violet-50"
          >
            {viewingOriginal ? "Show revised" : "Show original"}
          </button>
        </div>
      )}

      {section.revision_status === "pending" && (
        <p className="mt-3 flex items-center gap-2 rounded-xl bg-lavender px-3 py-2 text-xs font-medium text-violet-900" aria-live="polite">
          <span className="h-3.5 w-3.5 animate-spin rounded-full border-2 border-violet-500 border-r-transparent" />
          Updating this review with the feedback…
        </p>
      )}
      {section.revision_status === "failed" && !hasRevision && (
        <p className="mt-3 text-xs text-ink-muted">
          This review could not be updated with the feedback, so the original is shown.
        </p>
      )}

      <ul className="mt-5">
        {items.map((item, index) => (
          <Item
            key={`${viewingOriginal ? "o" : "r"}-${index}`}
            item={item}
            index={index}
            perspective={perspective}
            analysisId={analysisId}
            readOnly={hasRevision && viewingOriginal}
            onSent={onSent}
          />
        ))}
      </ul>
      {hasRevision && viewingOriginal ? (
        <p className="mt-5 border-t border-line pt-4 text-xs text-ink-muted">
          This is the review as first written. Feedback goes on the revised version.
        </p>
      ) : (
        <AgentFeedback analysisId={analysisId} perspective={perspective} onSent={onSent} />
      )}
    </article>
  );
}

function ActionCard({
  action,
  analysisId,
}: {
  action: PrioritisedAction;
  analysisId: string;
}) {
  return (
    <li className="h-full rounded-card border border-line bg-white/90 p-5 shadow-card">
      <div className="flex items-start gap-4">
        <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-brand-gradient text-sm font-bold text-white shadow-glow">
          {action.rank}
        </span>
        <div className="min-w-0 flex-1">
          <p className="text-[0.98rem] font-semibold leading-snug text-ink">{action.action}</p>
          <p className="mt-1.5 text-sm leading-relaxed text-ink-soft">{action.rationale}</p>

          {action.trade_off && (
            // Where specialists disagreed the PRD requires the trade-off be
            // stated, not hidden by silently picking a side.
            <p className="mt-3 rounded-xl border-l-2 border-amber-400 bg-amber-50 px-3 py-2 text-sm text-amber-900">
              <span className="font-semibold">Trade-off: </span>
              {action.trade_off}
            </p>
          )}

          <div className="mt-3 flex flex-wrap items-center gap-2">
            <Pill tone="violet">{EFFORT_LABELS[action.effort]}</Pill>
            <Pill>{confidenceLabel(action.confidence)}</Pill>
          </div>

          <FeedbackButtons analysisId={analysisId} target={{ action_rank: action.rank }} />
        </div>
      </div>
    </li>
  );
}

/**
 * The top action, set apart as the deck's dark highlight card. It is the one
 * thing to do if the reader does nothing else, so it reads first.
 */
function TopActionCard({ action, analysisId }: { action: PrioritisedAction; analysisId: string }) {
  return (
    <div className="relative overflow-hidden rounded-card bg-ink p-6 text-white shadow-card">
      <div aria-hidden className="absolute -right-16 -top-16 h-48 w-48 rounded-full bg-violet-500/30 blur-3xl" />
      <p className="relative inline-flex items-center gap-1.5 text-xs font-semibold uppercase tracking-[0.14em] text-violet-200">
        <Sparkles size={14} /> Biggest opportunity
      </p>
      <p className="relative mt-3 font-display text-2xl font-normal leading-snug">{action.action}</p>
      <p className="relative mt-3 text-sm leading-relaxed text-white/75">{action.rationale}</p>
      {action.trade_off && (
        <p className="relative mt-3 rounded-xl bg-white/10 px-3 py-2 text-sm text-white/85">
          <span className="font-semibold">Trade-off: </span>
          {action.trade_off}
        </p>
      )}
      <div className="relative mt-4 flex flex-wrap gap-2">
        <span className="rounded-full bg-white/15 px-2.5 py-0.5 text-xs font-medium">{EFFORT_LABELS[action.effort]}</span>
        <span className="rounded-full bg-white/15 px-2.5 py-0.5 text-xs font-medium">{confidenceLabel(action.confidence)}</span>
      </div>
      <div className="relative mt-5 border-t border-white/15 pt-1">
        <FeedbackButtons analysisId={analysisId} target={{ action_rank: action.rank }} onDark />
      </div>
    </div>
  );
}

export default function Results({
  analysis,
  afterActions,
  onFeedbackSent,
}: {
  analysis: Analysis;
  /** Shown straight after the top three actions — the before/after picture of them. */
  afterActions?: ReactNode;
  /** Called after any feedback is recorded, so the page can watch for a revision. */
  onFeedbackSent?: () => void;
}) {
  const ordered: Perspective[] = ["creative_vm", "retail_psychology", "commercial"];
  // Empty for analyses run before the sliders existed. Showing nothing is the
  // honest rendering of that -- filling in 34/33/33 would claim a mix the user
  // never chose.
  const weights = analysis.priority_weights ?? {};
  const present = new Set(analysis.sections.map((s) => s.perspective));
  const missing = ordered.filter((p) => !present.has(p));

  const [top, ...rest] = analysis.actions;

  return (
    <div className="space-y-8">
      {/* ---- hero: the display itself beside what VMlab made of it ---- */}
      <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
        {analysis.photo_url && (
          // The whole photo, never cropped: the advice can point at any part of
          // the display. A blurred copy of it fills the rest of the frame.
          <div className="relative flex min-h-64 items-center justify-center overflow-hidden rounded-card bg-ink shadow-card">
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img
              src={analysis.photo_url}
              alt=""
              aria-hidden
              className="absolute inset-0 h-full w-full scale-110 object-cover opacity-60 blur-2xl"
            />
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img
              src={analysis.photo_url}
              alt="The display that was reviewed"
              className="relative max-h-[36rem] w-auto max-w-full object-contain p-4 pt-14 sm:p-6 sm:pt-14"
            />
            <span className="absolute left-4 top-4 rounded-full bg-white/90 px-3 py-1 text-xs font-semibold text-ink backdrop-blur">
              Your display
            </span>
          </div>
        )}
        <div className="space-y-4">
          {analysis.overall_summary && (
            <Card>
              <SectionHeader icon={<Sparkles size={20} />} title="Summary" />
              <p className="text-[0.98rem] leading-relaxed text-ink-soft">{analysis.overall_summary}</p>
            </Card>
          )}
          {(analysis.uncertainty_note || missing.length > 0) && (
            <Notice tone="warning" title="Read this result with care">
              {analysis.uncertainty_note && <p>{analysis.uncertainty_note}</p>}
              {missing.length > 0 && (
                <p className={analysis.uncertainty_note ? "mt-1" : undefined}>
                  Missing perspective{missing.length > 1 ? "s" : ""}:{" "}
                  {missing.map((p) => PERSPECTIVE_LABELS[p]).join(", ")}.
                </p>
              )}
            </Notice>
          )}
          {top && <TopActionCard action={top} analysisId={analysis.id} />}
        </div>
      </div>

      {rest.length > 0 && (
        <section>
          <h2 className="mb-3 font-display text-2xl font-normal text-ink">
            Top priorities<span className="text-violet-600">.</span>
          </h2>
          <ul className="grid gap-3 md:grid-cols-2">
            {rest.map((action) => (
              <ActionCard key={action.rank} action={action} analysisId={analysis.id} />
            ))}
          </ul>
        </section>
      )}

      {afterActions}

      <section>
        <h2 className="mb-3 font-display text-2xl font-normal text-ink">
          AI Specialist Review<span className="text-violet-600">.</span>
        </h2>
        <div className="grid items-start gap-4 xl:grid-cols-3">
          {ordered.map((perspective) => {
            const section = analysis.sections.find((s) => s.perspective === perspective);
            if (!section) return null;
            return (
              <SectionCard
                key={perspective}
                section={section}
                analysisId={analysis.id}
                weight={weights[perspective]}
                onSent={onFeedbackSent}
              />
            );
          })}
        </div>
      </section>

      <Card>
        <SectionHeader title="How was this review overall?" />
        <FeedbackButtons analysisId={analysis.id} target={{}} />
      </Card>
    </div>
  );
}
