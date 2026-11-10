"use client";

/**
 * The progress screen while a review runs: the five stages, each with a live
 * line on what it is doing, and the three specialists working side by side.
 *
 * Everything shown comes from the server's record of the run (`progress` on the
 * analysis, see vmlab/progress.py) -- nothing here is timed or guessed, so a
 * step that runs long simply stays "working" with its clock counting.
 */

import { useEffect, useState } from "react";
import { PERSPECTIVE_LABELS, type Analysis, type Perspective, type ProgressStep } from "@/lib/api";
import { Card, SectionHeader, cx } from "@/components/ui";
import { Check, Close, Sparkles } from "@/components/icons";

const STAGES: { key: Analysis["status"]; label: string; steps: string[] }[] = [
  { key: "validating", label: "Checking the image", steps: [] },
  { key: "extracting", label: "Reading the display", steps: ["evidence"] },
  { key: "retrieving", label: "Retrieving merchandising guidance", steps: ["retrieve", "plan"] },
  { key: "reasoning", label: "Consulting the three specialists", steps: [] },
  { key: "synthesising", label: "Prioritising the actions", steps: ["reconcile", "synthesise"] },
];

const AGENTS: Perspective[] = ["creative_vm", "retail_psychology", "commercial"];

const DOT: Record<Perspective, string> = {
  creative_vm: "bg-creative",
  retail_psychology: "bg-psychology",
  commercial: "bg-commercial",
};

/**
 * Seconds since the last poll, so a working clock ticks between polls. Restarts
 * whenever `poll` changes -- each poll is a new analysis object.
 */
function useTick(poll: unknown) {
  const [since, setSince] = useState(0);
  useEffect(() => {
    setSince(0);
    const started = Date.now();
    const timer = setInterval(() => setSince((Date.now() - started) / 1000), 250);
    return () => clearInterval(timer);
  }, [poll]);
  return since;
}

function Spinner({ className }: { className?: string }) {
  return (
    <span
      aria-hidden
      className={cx("inline-block h-4 w-4 animate-spin rounded-full border-2 border-violet-500 border-r-transparent", className)}
    />
  );
}

function Seconds({ step, extra }: { step: ProgressStep; extra: number }) {
  const value = step.state === "working" ? (step.seconds ?? 0) + extra : step.seconds;
  if (value == null) return null;
  return <span className="tabular-nums text-xs text-ink-faint">{value.toFixed(0)}s</span>;
}

export default function LiveProgress({ analysis }: { analysis: Analysis }) {
  const progress: Partial<Record<string, ProgressStep>> = analysis.progress ?? {};
  // The server's seconds are fresh on every poll; this only fills the two
  // seconds between polls.
  const tick = useTick(analysis);
  const currentIndex = STAGES.findIndex((stage) => stage.key === analysis.status);
  const agentsDone = AGENTS.filter((p) => progress[p]?.state === "done").length;

  function stageDetail(index: number): string | null {
    const stage = STAGES[index];
    if (stage.key === "reasoning") {
      const started = AGENTS.some((p) => progress[p]);
      return started ? `${agentsDone} of 3 finished` : null;
    }
    const lines = stage.steps.map((s) => progress[s]?.detail).filter(Boolean) as string[];
    return lines.length ? lines.join(" · ") : null;
  }

  return (
    <div className="grid grid-cols-1 gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.1fr)]">
      <Card>
        <ol className="relative space-y-5" aria-live="polite">
          {STAGES.map((stage, index) => {
            const done = currentIndex > index;
            const active = currentIndex === index;
            const detail = stageDetail(index);
            return (
              <li key={stage.key} className="relative flex gap-4 text-sm">
                {index < STAGES.length - 1 && (
                  <span
                    aria-hidden
                    className={`absolute left-[15px] top-8 h-[calc(100%-0.75rem)] w-0.5 ${done ? "bg-violet-500" : "bg-line"}`}
                  />
                )}
                <span
                  className={`relative flex h-8 w-8 shrink-0 items-center justify-center rounded-full text-xs font-bold transition ${
                    done
                      ? "bg-violet-600 text-white"
                      : active
                        ? "border-2 border-violet-600 bg-white text-violet-700 ring-4 ring-violet-100"
                        : "border border-line-strong bg-white text-ink-faint"
                  }`}
                >
                  {done ? <Check size={16} strokeWidth={2.4} /> : index + 1}
                </span>
                <span className="min-w-0 flex-1 pt-1.5">
                  <span className="flex items-center gap-2">
                    <span className={active ? "font-semibold text-ink" : done ? "text-ink-soft" : "text-ink-faint"}>
                      {stage.label}
                    </span>
                    {active && <Spinner className="ml-auto" />}
                  </span>
                  {detail && (done || active) && (
                    <span className="mt-0.5 block text-xs leading-relaxed text-ink-muted">{detail}</span>
                  )}
                </span>
              </li>
            );
          })}
        </ol>
      </Card>

      <Card>
        <SectionHeader icon={<Sparkles size={20} />} title="The specialists" />
        <p className="-mt-1 mb-4 text-sm text-ink-muted">
          Each one looks at your photo with its own share of the merchandising guidance, at the same time.
        </p>
        <ul className="space-y-3">
          {AGENTS.map((perspective) => {
            const step: ProgressStep | undefined = progress[perspective];
            const state = step?.state ?? "waiting";
            return (
              <li
                key={perspective}
                className={cx(
                  "rounded-2xl border px-4 py-3 transition",
                  state === "working" ? "border-violet-200 bg-lavender/60" : "border-line bg-white",
                )}
              >
                <div className="flex items-center gap-2.5">
                  <span className={`h-2.5 w-2.5 shrink-0 rounded-full ${DOT[perspective]}`} />
                  <span className="min-w-0 flex-1 truncate text-sm font-semibold text-ink">
                    {PERSPECTIVE_LABELS[perspective]}
                  </span>
                  {step && <Seconds step={step} extra={tick} />}
                  {state === "working" && <Spinner />}
                  {state === "done" && (
                    <span className="flex h-5 w-5 items-center justify-center rounded-full bg-emerald-600 text-white">
                      <Check size={12} strokeWidth={2.8} />
                    </span>
                  )}
                  {state === "failed" && (
                    <span className="flex h-5 w-5 items-center justify-center rounded-full bg-red-600 text-white">
                      <Close size={12} strokeWidth={2.8} />
                    </span>
                  )}
                </div>
                <p
                  className={cx(
                    "mt-1 pl-5 text-xs leading-relaxed",
                    state === "failed" ? "text-red-700" : "text-ink-muted",
                  )}
                >
                  {state === "waiting"
                    ? "Waiting to start"
                    : (step?.detail ?? (state === "working" ? "Working…" : ""))}
                </p>
              </li>
            );
          })}
        </ul>
      </Card>
    </div>
  );
}
