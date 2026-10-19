"use client";

/**
 * Analysis history (FR-13).
 *
 * Scoped to the workspace rather than the individual: a merchandiser and their
 * manager reviewing the same store should see the same history. The API derives
 * the workspace from the token, so this page sends nothing that could widen it.
 */

import { useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { ApiError, listAnalyses, requireSession, type Analysis } from "@/lib/api";
import Image from "next/image";
import AppShell from "@/components/AppShell";
import { ButtonLink, Loading, Notice, PageTitle, Pill } from "@/components/ui";
import { ArrowRight, Camera, Clock } from "@/components/icons";

function when(iso: string): string {
  const date = new Date(iso);
  const minutes = Math.round((Date.now() - date.getTime()) / 60000);
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  if (minutes < 24 * 60) return `${Math.round(minutes / 60)} h ago`;
  return date.toLocaleDateString(undefined, { day: "numeric", month: "short" });
}

const STATUS: Record<string, { label: string; tone: "green" | "red" | "violet" }> = {
  complete: { label: "Complete", tone: "green" },
  failed: { label: "Failed", tone: "red" },
};

export default function HistoryPage() {
  const router = useRouter();
  const [analyses, setAnalyses] = useState<Analysis[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;

    async function load() {
      if (!(await requireSession(router))) return;
      try {
        const rows = await listAnalyses();
        if (!cancelled) setAnalyses(rows);
      } catch (err) {
        if (!cancelled) {
          setError(err instanceof ApiError ? err.message : "Could not load your history.");
        }
      }
    }

    load();
    return () => {
      cancelled = true;
    };
  }, [router]);

  return (
    <AppShell>

      <PageTitle sub="Everything analysed in this workspace, newest first.">Past reviews</PageTitle>

      {error && <Notice tone="error" className="mt-6">{error}</Notice>}
      {!analyses && !error && <Loading />}

      {analyses?.length === 0 && (
        <div className="mt-8 overflow-hidden rounded-card border border-line bg-white/90 shadow-card md:grid md:grid-cols-2">
          <div className="relative h-56 md:h-full">
            <Image src="/images/boutique.webp" alt="" fill sizes="(min-width: 768px) 40vw, 100vw" className="object-cover" />
          </div>
          <div className="flex flex-col items-start justify-center p-8">
            <span className="flex h-11 w-11 items-center justify-center rounded-full bg-lavender text-violet-700">
              <Camera size={22} />
            </span>
            <p className="mt-4 font-display text-2xl font-normal text-ink">No reviews yet<span className="text-violet-600">.</span></p>
            <p className="mt-2 text-sm text-ink-muted">Your first display review takes under a minute.</p>
            <div className="mt-6">
              <ButtonLink href="/" icon={<ArrowRight size={18} />}>Analyse your first display</ButtonLink>
            </div>
          </div>
        </div>
      )}

      <ul className="mt-6 grid gap-3 md:grid-cols-2">
        {analyses?.map((analysis) => {
          const status = STATUS[analysis.status] ?? { label: "In progress", tone: "violet" as const };
          return (
            <li key={analysis.id}>
              <Link
                href={`/analysis/${analysis.id}`}
                className="group flex h-full items-start gap-4 rounded-card border border-line bg-white/90 p-4 shadow-card transition
                           hover:border-violet-300 hover:shadow-lg sm:p-5"
              >
                <span className="mt-0.5 flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-lavender text-violet-700">
                  <Camera size={20} />
                </span>
                <div className="min-w-0 flex-1">
                  <div className="flex items-center justify-between gap-3">
                    <span className="inline-flex items-center gap-1.5 text-xs text-ink-muted">
                      <Clock size={14} /> {when(analysis.created_at)}
                    </span>
                    <Pill tone={status.tone}>{status.label}</Pill>
                  </div>
                  <p className="mt-2 line-clamp-2 text-sm leading-relaxed text-ink">
                    {analysis.overall_summary ??
                      (analysis.status === "failed"
                        ? "This review did not complete."
                        : "Still analysing…")}
                  </p>
                </div>
                <ArrowRight size={18} className="mt-3 shrink-0 text-ink-faint transition group-hover:translate-x-0.5 group-hover:text-violet-600" />
              </Link>
            </li>
          );
        })}
      </ul>
    </AppShell>
  );
}
