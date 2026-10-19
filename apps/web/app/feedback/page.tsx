"use client";

/**
 * Feedback review — workspace admins only.
 *
 * Positive feedback is approved automatically; everything else lands here as
 * pending. Nothing is ever discarded: negative feedback is the most useful
 * signal the product gets, so the admin's job is to read it, not to hide it.
 *
 * Approving feedback about one agent makes that agent revise its review of the
 * analysis, and every later analysis in the workspace reads approved feedback
 * (vmlab/feedback/revise.py). Rejected feedback changes nothing.
 *
 * A non-admin who opens this page sees only their own feedback and buttons that
 * do nothing — the database enforces both, so the page needs no guard of its own.
 */

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import Image from "next/image";
import AppShell from "@/components/AppShell";
import { Button, Loading, Notice, PageTitle, Pill, TipBox } from "@/components/ui";
import { Check, Close } from "@/components/icons";
import {
  ApiError,
  listFeedback,
  requireSession,
  PERSPECTIVE_LABELS,
  reviewFeedback,
  type ApprovalStatus,
  type FeedbackRow,
} from "@/lib/api";

const TABS: { status: ApprovalStatus; label: string }[] = [
  { status: "pending", label: "Needs review" },
  { status: "approved", label: "Approved" },
  { status: "rejected", label: "Rejected" },
];

const SENTIMENT_TONE: Record<string, "green" | "neutral" | "red"> = {
  positive: "green",
  neutral: "neutral",
  negative: "red",
};

const VERDICT_LABEL: Record<string, string> = {
  useful: "Useful",
  partly_useful: "Partly useful",
  not_useful: "Not useful",
};

function target(row: FeedbackRow): string {
  const agent = row.perspective ? PERSPECTIVE_LABELS[row.perspective] : null;
  if (row.action_rank) return `Top action #${row.action_rank}`;
  if (agent && row.item_index !== null) return `${agent} — recommendation ${row.item_index + 1}`;
  if (agent) return `${agent} review, overall`;
  return "The analysis overall";
}

function confidenceBand(value: number | null): string {
  if (value === null) return "";
  if (value >= 0.75) return "high confidence";
  if (value >= 0.5) return "moderate confidence";
  return "low confidence";
}

export default function FeedbackReviewPage() {
  const router = useRouter();
  const [tab, setTab] = useState<ApprovalStatus>("pending");
  const [rows, setRows] = useState<FeedbackRow[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [acting, setActing] = useState<string | null>(null);

  const load = useCallback(async (status: ApprovalStatus) => {
    setRows(null);
    setError(null);
    try {
      setRows(await listFeedback(status));
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) router.replace("/welcome");
      else setError(err instanceof ApiError ? err.message : "Could not load feedback.");
    }
  }, [router]);

  useEffect(() => {
    requireSession(router);
  }, [router]);

  useEffect(() => {
    load(tab);
  }, [tab, load]);

  async function decide(row: FeedbackRow, decision: "approved" | "rejected") {
    setActing(row.id);
    setError(null);
    try {
      await reviewFeedback(row.id, decision);
      // It now belongs to another tab, so it leaves this one.
      setRows((current) => current?.filter((r) => r.id !== row.id) ?? null);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Could not save that decision.");
    } finally {
      setActing(null);
    }
  }

  return (
    <AppShell width="narrow">

      <PageTitle sub="Positive feedback is approved automatically. Everything else waits here for you.">
        Feedback review
      </PageTitle>

      <TipBox className="mt-5">
        Approving feedback about an agent makes it revise that review, and future reviews in this
        workspace take it into account. Rejected feedback changes nothing.
      </TipBox>

      <nav className="mt-6 inline-flex gap-1 rounded-full border border-line bg-white p-1 shadow-card" aria-label="Feedback status">
        {TABS.map(({ status, label }) => (
          <button
            key={status}
            onClick={() => setTab(status)}
            aria-pressed={tab === status}
            className={`rounded-full px-4 py-1.5 text-sm font-medium transition ${
              tab === status ? "bg-violet-800 text-white" : "text-ink-muted hover:text-ink"
            }`}
          >
            {label}
          </button>
        ))}
      </nav>

      {error && <Notice tone="error" className="mt-4">{error}</Notice>}
      {rows === null && !error && <Loading />}

      {rows?.length === 0 && (
        <div className="mt-4 overflow-hidden rounded-card border border-line bg-white/90 shadow-card">
          <div className="relative h-40">
            <Image src="/images/studio.webp" alt="" fill sizes="(min-width: 1024px) 48rem, 100vw" className="object-cover" />
            <div className="absolute inset-0 bg-gradient-to-t from-white via-white/30 to-transparent" />
          </div>
          <p className="px-6 pb-6 text-center text-sm text-ink-muted">
            {tab === "pending" ? "Nothing waiting for review. You're all caught up." : "Nothing here yet."}
          </p>
        </div>
      )}

      <ul className="mt-4 space-y-3">
        {rows?.map((row) => (
          <li key={row.id} className="rounded-card border border-line bg-white/90 p-5 shadow-card">
            <div className="flex flex-wrap items-center gap-2">
              {row.sentiment ? (
                <Pill tone={SENTIMENT_TONE[row.sentiment]}>
                  {row.sentiment}
                  {row.sentiment_confidence !== null && ` · ${confidenceBand(row.sentiment_confidence)}`}
                </Pill>
              ) : (
                <Pill tone="amber">not classified</Pill>
              )}
              {row.verdict && <Pill tone="violet">Rated: {VERDICT_LABEL[row.verdict]}</Pill>}
              <span className="text-xs text-ink-muted">{target(row)}</span>
            </div>

            {row.correction && <p className="mt-3 text-[0.95rem] leading-relaxed text-ink">{row.correction}</p>}

            {(row.item_text || row.action_text) && (
              <p className="mt-3 border-l-2 border-violet-200 pl-3 text-sm text-ink-muted">
                About: {row.item_text ?? row.action_text}
              </p>
            )}

            {row.sentiment_reason && (
              <p className="mt-2 text-xs text-ink-faint">Why: {row.sentiment_reason}</p>
            )}

            <div className="mt-4 flex flex-wrap items-center justify-between gap-3 border-t border-line pt-3">
              <span className="text-xs text-ink-faint">
                {row.submitted_by_name ?? "A member"} ·{" "}
                {new Date(row.created_at).toLocaleString("en-GB", { dateStyle: "medium", timeStyle: "short" })}
                {" · "}
                <Link href={`/analysis/${row.analysis_id}`} className="font-medium text-violet-700 hover:underline">
                  view analysis
                </Link>
              </span>
              <div className="flex gap-2">
                {row.approval_status !== "rejected" && (
                  <Button variant="secondary" size="sm" onClick={() => decide(row, "rejected")}
                          disabled={acting === row.id} icon={<Close size={14} />}>
                    Reject
                  </Button>
                )}
                {row.approval_status !== "approved" && (
                  <Button size="sm" onClick={() => decide(row, "approved")}
                          busy={acting === row.id} icon={<Check size={14} />}>
                    Approve
                  </Button>
                )}
              </div>
            </div>
          </li>
        ))}
      </ul>
    </AppShell>
  );
}
