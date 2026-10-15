"use client";

/**
 * Feedback review — workspace admins only.
 *
 * Positive feedback is approved automatically; everything else lands here as
 * pending. Nothing is ever discarded: negative feedback is the most useful
 * signal the product gets, so the admin's job is to read it, not to hide it.
 *
 * Approving does not yet change how the AI behaves. It marks the feedback as
 * vetted, ready for the learning loop that will consume it (roadmap F20.5).
 *
 * A non-admin who opens this page sees only their own feedback and buttons that
 * do nothing — the database enforces both, so the page needs no guard of its own.
 */

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import AccountMenu from "@/components/AccountMenu";
import {
  ApiError,
  getSupabase,
  listFeedback,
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

const SENTIMENT_STYLE: Record<string, string> = {
  positive: "bg-emerald-50 text-emerald-800 border-emerald-200",
  neutral: "bg-slate-50 text-slate-700 border-slate-200",
  negative: "bg-rose-50 text-rose-800 border-rose-200",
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
      if (err instanceof ApiError && err.status === 401) router.replace("/login");
      else setError(err instanceof ApiError ? err.message : "Could not load feedback.");
    }
  }, [router]);

  useEffect(() => {
    getSupabase().auth.getSession().then(({ data }) => {
      if (!data.session) router.replace("/login");
    });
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
    <main className="py-8">
      <header className="mb-6 flex items-start justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold text-slate-900">Feedback review</h1>
          <p className="mt-1 text-sm text-slate-600">
            Positive feedback is approved automatically. Everything else waits here for you.
          </p>
        </div>
        <div className="flex shrink-0 flex-col items-end gap-2">
          <Link href="/" className="text-sm font-medium underline">
            New review
          </Link>
          <AccountMenu />
        </div>
      </header>

      <nav className="mb-4 flex gap-2" aria-label="Feedback status">
        {TABS.map(({ status, label }) => (
          <button
            key={status}
            onClick={() => setTab(status)}
            aria-pressed={tab === status}
            className={`rounded-full border px-3 py-1 text-sm font-medium ${
              tab === status
                ? "border-slate-900 bg-slate-900 text-white"
                : "border-slate-300 text-slate-700 hover:border-slate-500"
            }`}
          >
            {label}
          </button>
        ))}
      </nav>

      {error && (
        <p className="mb-4 rounded-lg border border-red-300 bg-red-50 p-3 text-sm text-red-800">
          {error}
        </p>
      )}

      {rows === null && !error && <p className="text-sm text-slate-500">Loading…</p>}

      {rows?.length === 0 && (
        <p className="rounded-lg border border-slate-200 bg-white p-6 text-center text-sm text-slate-500">
          {tab === "pending" ? "Nothing waiting for review." : "Nothing here yet."}
        </p>
      )}

      <ul className="space-y-3">
        {rows?.map((row) => (
          <li key={row.id} className="rounded-lg border border-slate-200 bg-white p-4">
            <div className="flex flex-wrap items-center gap-2 text-xs">
              {row.sentiment ? (
                <span className={`rounded-full border px-2 py-0.5 font-medium ${SENTIMENT_STYLE[row.sentiment]}`}>
                  {row.sentiment}
                  {row.sentiment_confidence !== null && ` · ${confidenceBand(row.sentiment_confidence)}`}
                </span>
              ) : (
                <span className="rounded-full border border-amber-200 bg-amber-50 px-2 py-0.5 font-medium text-amber-800">
                  not classified
                </span>
              )}
              {row.verdict && (
                <span className="rounded-full bg-slate-100 px-2 py-0.5 text-slate-700">
                  Rated: {VERDICT_LABEL[row.verdict]}
                </span>
              )}
              <span className="text-slate-500">{target(row)}</span>
            </div>

            {row.correction && <p className="mt-2 text-slate-900">{row.correction}</p>}

            {(row.item_text || row.action_text) && (
              <p className="mt-2 border-l-2 border-slate-200 pl-3 text-sm text-slate-500">
                About: {row.item_text ?? row.action_text}
              </p>
            )}

            {row.sentiment_reason && (
              <p className="mt-2 text-xs text-slate-500">Why: {row.sentiment_reason}</p>
            )}

            <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
              <span className="text-xs text-slate-400">
                {row.submitted_by_name ?? "A member"} ·{" "}
                {new Date(row.created_at).toLocaleString("en-GB", { dateStyle: "medium", timeStyle: "short" })}
                {" · "}
                <Link href={`/analysis/${row.analysis_id}`} className="underline">
                  view analysis
                </Link>
              </span>
              <div className="flex gap-2">
                {row.approval_status !== "approved" && (
                  <button
                    onClick={() => decide(row, "approved")}
                    disabled={acting === row.id}
                    className="rounded-md bg-slate-900 px-3 py-1.5 text-xs font-medium text-white
                               disabled:bg-slate-300 hover:bg-slate-800"
                  >
                    Approve
                  </button>
                )}
                {row.approval_status !== "rejected" && (
                  <button
                    onClick={() => decide(row, "rejected")}
                    disabled={acting === row.id}
                    className="rounded-md border border-slate-300 px-3 py-1.5 text-xs font-medium
                               text-slate-700 disabled:opacity-50 hover:border-slate-500"
                  >
                    Reject
                  </button>
                )}
              </div>
            </div>
          </li>
        ))}
      </ul>
    </main>
  );
}
