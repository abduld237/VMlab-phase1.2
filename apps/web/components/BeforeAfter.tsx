"use client";

/**
 * The picture of the changes: the user's own photo with every point marked in it
 * (MarkedPhoto), if the server made that one. Otherwise the photo beside an AI edit of
 * it with the top three actions applied — the "Before / After" view from the client's
 * design, and the only one for analyses made before the marks existed.
 *
 * The edit is labelled illustrative everywhere it appears, because it is: an image
 * model drew what the changes *might* look like. It measured nothing, and it is
 * not a forecast. Added signs are blank on purpose; the model is told never to
 * invent prices or names.
 *
 * Either one is made after the review completes, so this component spends its
 * first seconds as a placeholder. A failure is reported quietly — the review
 * above it is unaffected and the user should not read it as a broken analysis.
 */

import { useState } from "react";
import type { Analysis } from "@/lib/api";
import { Card, SectionHeader } from "@/components/ui";
import { Info, Sparkles } from "@/components/icons";
import MarkedPhoto from "@/components/MarkedPhoto";

export default function BeforeAfter({
  analysis,
  gaveUp,
}: {
  analysis: Analysis;
  /** The page stopped waiting for the image. */
  gaveUp: boolean;
}) {
  const [split, setSplit] = useState(50);
  const { image_status, image_changes, photo_url, generated_image_url } = analysis;

  if (image_status === "none") return null;
  if (image_status === "complete" && photo_url && image_changes) {
    return <MarkedPhoto photo={photo_url} changes={image_changes} />;
  }
  const edited = image_status === "complete" && photo_url && generated_image_url;

  return (
    <Card>
      <SectionHeader
        icon={<Sparkles size={20} />}
        title={edited ? "Before and after" : "The changes in your photo"}
        sub={edited ? "Your display with the top three actions applied." : undefined}
      />

      {edited ? (
        <>
          <div className="relative mx-auto w-fit max-w-full select-none overflow-hidden rounded-2xl border border-line bg-cream-deep">
            {/* The original sits in normal flow and sets the frame's height. */}
            {/* eslint-disable-next-line @next/next/no-img-element */}
            {/* Height-capped so a portrait photo does not fill three screens; the
                frame takes the photo's own proportions, which the edit shares. */}
            <img src={photo_url} alt="Your display as photographed" className="block max-h-[40rem] w-auto max-w-full" />
            {/* The edit fills the same frame, revealed from the left. */}
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img
              src={generated_image_url}
              alt="AI-edited illustration of the display with the top three actions applied"
              className="absolute inset-0 h-full w-full object-cover"
              style={{ clipPath: `inset(0 ${100 - split}% 0 0)` }}
            />
            <div
              className="pointer-events-none absolute inset-y-0 w-0.5 -translate-x-1/2 bg-white/90"
              style={{ left: `${split}%` }}
              aria-hidden
            />
            {/* The handle follows the line but stays whole at either edge. */}
            <span
              aria-hidden
              className="pointer-events-none absolute top-1/2 flex h-10 w-10 -translate-x-1/2 -translate-y-1/2 items-center justify-center rounded-full border-2 border-white bg-violet-600 text-white shadow-glow"
              style={{ left: `clamp(22px, ${split}%, calc(100% - 22px))` }}
            >
              <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                <path d="m9 7-5 5 5 5M15 7l5 5-5 5" />
              </svg>
            </span>
            <span className="pointer-events-none absolute left-3 top-3 rounded-full bg-violet-800/85 px-3 py-1 text-xs font-semibold text-white backdrop-blur">
              AI-edited
            </span>
            <span className="pointer-events-none absolute right-3 top-3 rounded-full bg-black/55 px-3 py-1 text-xs font-semibold text-white backdrop-blur">
              Your photo
            </span>
            <input
              type="range"
              min={0}
              max={100}
              value={split}
              onChange={(event) => setSplit(Number(event.target.value))}
              aria-label="Drag to compare your photo with the AI-edited version"
              className="absolute inset-0 !h-full w-full cursor-ew-resize opacity-0"
            />
          </div>
          <p className="mt-3 flex items-start gap-2 text-xs leading-relaxed text-ink-muted">
            <Info size={15} className="mt-px shrink-0" />
            Illustrative — AI-edited from your photo to suggest how the top three actions might
            look. It is not a prediction, and added signs are left blank for your own prices and
            messages.
          </p>
        </>
      ) : image_status === "pending" && !gaveUp ? (
        <div className="flex flex-col items-center rounded-2xl border border-dashed border-violet-300 bg-violet-50/50 px-6 py-10 text-center">
          <span className="h-8 w-8 animate-spin rounded-full border-[3px] border-violet-500 border-r-transparent" />
          <p className="mt-4 text-sm font-semibold text-ink">Preparing the picture of the changes…</p>
          <p className="mt-1 text-xs text-ink-muted">
            Usually 15–30 seconds. Your review is ready below in the meantime.
          </p>
        </div>
      ) : (
        <p className="rounded-2xl border border-line bg-cream/60 p-4 text-sm text-ink-muted">
          {image_status === "pending"
            ? "The picture of the changes is taking longer than usual. Refresh the page in a minute to see it."
            : "The picture of the changes could not be made for this display. The review is unaffected."}
        </p>
      )}
    </Card>
  );
}
