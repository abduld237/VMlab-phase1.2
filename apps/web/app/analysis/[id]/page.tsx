"use client";

/**
 * Screens 4 and 5: processing states, then the result.
 *
 * The PRD (§7.1) asks for named progress states rather than a spinner, because
 * an analysis takes tens of seconds and an unlabelled wait reads as a hang. The
 * stages shown here mirror the actual pipeline, so what the user sees is what
 * the backend is really doing.
 */

import { useEffect, useRef, useState } from "react";
import { use } from "react";
import BeforeAfter from "@/components/BeforeAfter";
import TrafficLight from "@/components/TrafficLight";
import LiveProgress from "@/components/LiveProgress";
import Results from "@/components/Results";
import { ApiError, getAnalysis, type Analysis } from "@/lib/api";
import AppShell from "@/components/AppShell";
import { ButtonLink, Card, Loading, Notice, PageTitle, TipBox } from "@/components/ui";
import { ArrowRight, Check, Clock } from "@/components/icons";

const POLL_MS = 2000;
// The server abandons its own analyses at 180s. This only has to outlast that,
// and exists for the case where polling cannot reach the server at all rather
// than for a slow analysis. It was ten minutes when a run could genuinely take
// six.
const GIVE_UP_MS = 240_000;
// The AI-edited picture starts only once the review is saved, and the server
// abandons it after 90s. Polling for it gets its own allowance, counted from the
// moment the review completed, so a slow picture never cuts the review short.
const IMAGE_GIVE_UP_MS = 150_000;
// The traffic-light inventory runs beside the picture; the server abandons it
// after 240s, and a dense shelf genuinely takes two to four minutes.
const INVENTORY_GIVE_UP_MS = 300_000;
// A revision after approved feedback takes 10-20s, and the server abandons one
// after two minutes. Counted from when the page first saw it pending.
const REVISION_GIVE_UP_MS = 150_000;
// Feedback is classified before the API answers, so by the time the page asks
// again a revision, if one was started, already shows as pending.
const AFTER_FEEDBACK_MS = 500;

export default function AnalysisPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const [analysis, setAnalysis] = useState<Analysis | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [imageGaveUp, setImageGaveUp] = useState(false);
  const [inventoryGaveUp, setInventoryGaveUp] = useState(false);
  const startedAt = useRef(Date.now());
  const completedAt = useRef<number | null>(null);
  const revisingSince = useRef<number | null>(null);
  const refresh = useRef<() => void>(() => {});

  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;

    async function poll() {
      try {
        const next = await getAnalysis(id);
        if (cancelled) return;
        setAnalysis(next);

        if (next.status === "failed") return;
        if (next.status === "complete") {
          // The review is done; keep polling only while its picture is coming
          // or an agent is revising its review after approved feedback.
          let waiting = false;
          if (next.image_status === "pending") {
            completedAt.current ??= Date.now();
            if (Date.now() - completedAt.current > IMAGE_GIVE_UP_MS) setImageGaveUp(true);
            else waiting = true;
          }
          if (next.inventory_status === "pending") {
            completedAt.current ??= Date.now();
            if (Date.now() - completedAt.current > INVENTORY_GIVE_UP_MS) setInventoryGaveUp(true);
            else waiting = true;
          }
          if (next.sections.some((s) => s.revision_status === "pending")) {
            revisingSince.current ??= Date.now();
            if (Date.now() - revisingSince.current <= REVISION_GIVE_UP_MS) waiting = true;
          } else {
            revisingSince.current = null;
          }
          if (waiting) timer = setTimeout(poll, POLL_MS);
          return;
        }

        if (Date.now() - startedAt.current > GIVE_UP_MS) {
          setError("This is taking longer than expected. Please try again.");
          return;
        }
        timer = setTimeout(poll, POLL_MS);
      } catch (err) {
        if (cancelled) return;
        setError(
          err instanceof ApiError && err.status === 404
            ? "That analysis could not be found."
            : "Could not load this analysis.",
        );
      }
    }

    refresh.current = () => {
      clearTimeout(timer);
      timer = setTimeout(poll, AFTER_FEEDBACK_MS);
    };

    poll();
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [id]);

  if (error) {
    return (
      <AppShell>
        <Notice tone="error">{error}</Notice>
        <div className="mt-4">
          <ButtonLink href="/" variant="secondary" icon={<ArrowRight size={16} />}>Start another review</ButtonLink>
        </div>
      </AppShell>
    );
  }

  if (!analysis) {
    return (
      <AppShell>
        <Loading />
      </AppShell>
    );
  }

  if (analysis.status === "failed") {
    return (
      <AppShell>
        <PageTitle sub={analysis.error_detail ?? "Something went wrong while analysing this image. Your photo was saved."}>
          Analysis failed
        </PageTitle>
        <div className="mt-6">
          <ButtonLink href="/" icon={<ArrowRight size={18} />}>Try another photo</ButtonLink>
        </div>
      </AppShell>
    );
  }

  if (analysis.status !== "complete") {
    return (
      <AppShell>
        <PageTitle sub="Three specialists are reviewing your photo. This usually takes under a minute.">
          Analysing your display
        </PageTitle>
        <div className="mt-6">
          <LiveProgress analysis={analysis} />
        </div>
        <TipBox className="mt-4">You can leave this page. The review keeps running and appears under Past Reviews.</TipBox>
      </AppShell>
    );
  }

  const totalMs = analysis.stage_timings_ms?.total;

  return (
    <AppShell>

      <PageTitle sub="Three specialist perspectives on your display, the actions that matter most, and a picture of them applied.">
        AI Display Review
      </PageTitle>

      <div className="mt-6">
        <Results
          analysis={analysis}
          afterActions={
            <div className="space-y-6">
              <BeforeAfter analysis={analysis} gaveUp={imageGaveUp} />
              <TrafficLight analysis={analysis} gaveUp={inventoryGaveUp} />
            </div>
          }
          onFeedbackSent={() => refresh.current()}
        />
      </div>

      {totalMs != null && (
        <p className="mt-8 flex items-center justify-center gap-1.5 text-xs text-ink-faint">
          <Clock size={14} /> Completed in {(totalMs / 1000).toFixed(1)}s
        </p>
      )}
    </AppShell>
  );
}
