"use client";

/**
 * The traffic-light object diagnostic, from the client's proposal of
 * 9 December 2026 (chapter 01).
 *
 * The original photo stays unchanged. Every visible product, fixture part, prop
 * and sign gets its own numbered frame, coloured by how well the AI recognised
 * and understood it — not by merchandising quality:
 *   green  identified and its role understood
 *   amber  detected, but identity or role is ambiguous
 *   red    detected but not understood; more information needed
 *
 * The shares are the AI's own rating of the objects it boxed. They are not
 * proof of accuracy: an expert validates the frames and adds missed objects
 * before they count as recognition scores. The copy below says so.
 */

import { useMemo, useState } from "react";
import type { Analysis, InventoryObject } from "@/lib/api";
import { Card, SectionHeader } from "@/components/ui";
import { Grid, Info } from "@/components/icons";

type Status = InventoryObject["status"];

const COLOURS: Record<Status, { line: string; fill: string; chip: string; label: string; meaning: string }> = {
  green: {
    line: "#16a34a",
    fill: "rgba(22,163,74,0.18)",
    chip: "bg-green-600",
    label: "Green",
    meaning: "Identified, and its role in the display understood.",
  },
  amber: {
    line: "#f59e0b",
    fill: "rgba(245,158,11,0.20)",
    chip: "bg-amber-500",
    label: "Amber",
    meaning: "Detected, but its identity or role is ambiguous.",
  },
  red: {
    line: "#dc2626",
    fill: "rgba(220,38,38,0.20)",
    chip: "bg-red-600",
    label: "Red",
    meaning: "Detected but not understood; more information needed.",
  },
};

const STATUSES: Status[] = ["green", "amber", "red"];

export default function TrafficLight({ analysis, gaveUp }: { analysis: Analysis; gaveUp: boolean }) {
  const [shown, setShown] = useState<Record<Status, boolean>>({ green: true, amber: true, red: true });
  const [active, setActive] = useState<number | null>(null);
  const { inventory_status: status, inventory, photo_url } = analysis;

  const objects = useMemo(
    () => (inventory?.objects ?? []).filter((o) => shown[o.status]),
    [inventory, shown],
  );

  if (!status || status === "none") return null;

  return (
    <Card>
      <SectionHeader
        icon={<Grid size={20} />}
        title="Traffic-light diagnostic"
        sub="What the AI can see in your photo, object by object — before any recommendation is judged."
      />

      {status === "complete" && inventory && photo_url ? (
        <>
          <PercentBar inventory={inventory} />

          <div className="mt-4 flex flex-wrap gap-2">
            {STATUSES.map((s) => (
              <button
                key={s}
                type="button"
                onClick={() => setShown((prev) => ({ ...prev, [s]: !prev[s] }))}
                className={`flex items-center gap-2 rounded-full border px-3 py-1 text-xs font-semibold transition ${
                  shown[s] ? "border-line bg-white text-ink" : "border-dashed border-line bg-cream/60 text-ink-faint"
                }`}
                aria-pressed={shown[s]}
              >
                <span className={`h-2.5 w-2.5 rounded-full ${COLOURS[s].chip}`} />
                {COLOURS[s].label} · {inventory.summary.counts[s]}
              </button>
            ))}
          </div>

          <div className="mt-4 grid gap-5 lg:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
            <div className="relative mx-auto w-fit max-w-full select-none overflow-hidden rounded-2xl border border-line bg-cream-deep">
              {/* eslint-disable-next-line @next/next/no-img-element */}
              <img src={photo_url} alt="Your display with each detected object framed" className="block max-h-[40rem] w-auto max-w-full" />
              {objects.map((o) => {
                const [y0, x0, y1, x1] = o.box_2d;
                const c = COLOURS[o.status];
                const on = active === o.id;
                return (
                  <div
                    key={o.id}
                    onMouseEnter={() => setActive(o.id)}
                    onMouseLeave={() => setActive(null)}
                    className="absolute"
                    style={{
                      top: `${y0 / 10}%`,
                      left: `${x0 / 10}%`,
                      width: `${(x1 - x0) / 10}%`,
                      height: `${(y1 - y0) / 10}%`,
                      border: `${on ? 3 : 2}px solid ${c.line}`,
                      background: on ? c.fill : "transparent",
                      zIndex: on ? 20 : 10,
                    }}
                    title={`${o.id}. ${o.label}`}
                  >
                    <span
                      className="absolute left-0 top-0 px-1 text-[10px] font-bold leading-4 text-white"
                      style={{ background: c.line }}
                    >
                      {o.id}
                    </span>
                  </div>
                );
              })}
            </div>

            <ol className="max-h-[40rem] space-y-1.5 overflow-y-auto pr-1 text-sm">
              {objects.map((o) => (
                <li
                  key={o.id}
                  onMouseEnter={() => setActive(o.id)}
                  onMouseLeave={() => setActive(null)}
                  className={`flex gap-2 rounded-xl border px-3 py-2 transition ${
                    active === o.id ? "border-violet-300 bg-violet-50" : "border-line bg-white"
                  }`}
                >
                  <span
                    className="mt-0.5 flex h-5 min-w-5 shrink-0 items-center justify-center rounded px-1 text-[11px] font-bold text-white"
                    style={{ background: COLOURS[o.status].line }}
                  >
                    {o.id}
                  </span>
                  <div className="min-w-0">
                    <p className="font-semibold text-ink">{o.label}</p>
                    <p className="text-xs text-ink-muted">
                      {o.object_class} · {o.role}
                    </p>
                    {o.uncertainty && <p className="mt-1 text-xs text-amber-800">{o.uncertainty}</p>}
                  </div>
                </li>
              ))}
            </ol>
          </div>

          <dl className="mt-4 grid gap-2 sm:grid-cols-3">
            {STATUSES.map((s) => (
              <div key={s} className="flex items-start gap-2 text-xs text-ink-muted">
                <span className={`mt-0.5 h-2.5 w-2.5 shrink-0 rounded-full ${COLOURS[s].chip}`} />
                <span>
                  <b className="text-ink">{COLOURS[s].label}:</b> {COLOURS[s].meaning}
                </span>
              </div>
            ))}
          </dl>

          <p className="mt-3 flex items-start gap-2 text-xs leading-relaxed text-ink-muted">
            <Info size={15} className="mt-px shrink-0" />
            Colours show how well the AI recognised and understood each object, not merchandising
            quality. They are the AI&apos;s own rating of the {inventory.summary.total} objects it
            framed; an expert validates the frames and adds anything it missed before they count as
            accuracy scores.
          </p>
        </>
      ) : status === "pending" && !gaveUp ? (
        <div className="flex flex-col items-center rounded-2xl border border-dashed border-violet-300 bg-violet-50/50 px-6 py-10 text-center">
          <span className="h-8 w-8 animate-spin rounded-full border-[3px] border-violet-500 border-r-transparent" />
          <p className="mt-4 text-sm font-semibold text-ink">Framing every object in your photo…</p>
          <p className="mt-1 text-xs text-ink-muted">Usually 30–90 seconds; busy displays take longer.</p>
        </div>
      ) : (
        <p className="rounded-2xl border border-line bg-cream/60 p-4 text-sm text-ink-muted">
          {status === "pending"
            ? "The diagnostic is taking longer than usual. Refresh the page in a minute to see it."
            : "The traffic-light diagnostic could not be made for this photo. The review is unaffected."}
        </p>
      )}
    </Card>
  );
}

function PercentBar({ inventory }: { inventory: NonNullable<Analysis["inventory"]> }) {
  const { percent, counts, total } = inventory.summary;
  return (
    <div>
      <div className="flex h-4 w-full overflow-hidden rounded-full border border-line bg-cream">
        {STATUSES.map((s) =>
          percent[s] > 0 ? (
            <div key={s} className={COLOURS[s].chip} style={{ width: `${percent[s]}%` }} title={`${COLOURS[s].label} ${percent[s]}%`} />
          ) : null,
        )}
      </div>
      <p className="mt-2 text-sm text-ink">
        <b>{total}</b> objects framed —{" "}
        {STATUSES.map((s, i) => (
          <span key={s}>
            {i > 0 && " · "}
            <span className="font-semibold">{COLOURS[s].label} {percent[s]}%</span> ({counts[s]})
          </span>
        ))}
      </p>
    </div>
  );
}
