"use client";

/**
 * The user's photo beside an AI edit of it with the top three actions applied —
 * the "Before / After" view from the client's design.
 *
 * It is labelled illustrative everywhere it appears, because it is: an image
 * model drew what the changes *might* look like. It measured nothing, and it is
 * not a forecast. Added signs are blank on purpose; the model is told never to
 * invent prices or names.
 *
 * The picture is made after the review completes, so this component spends its
 * first seconds as a placeholder. A failure is reported quietly — the review
 * above it is unaffected and the user should not read it as a broken analysis.
 */

import { useState } from "react";
import type { Analysis } from "@/lib/api";

export default function BeforeAfter({
  analysis,
  gaveUp,
}: {
  analysis: Analysis;
  /** The page stopped waiting for the image. */
  gaveUp: boolean;
}) {
  const [split, setSplit] = useState(50);
  const { image_status, photo_url, generated_image_url } = analysis;

  if (image_status === "none") return null;

  return (
    <section>
      <h2 className="text-lg font-semibold text-slate-900">Before and after</h2>

      {image_status === "complete" && photo_url && generated_image_url ? (
        <>
          <div className="relative mt-3 select-none overflow-hidden rounded-lg border border-slate-200 bg-slate-100">
            {/* The original sits in normal flow and sets the frame's height. */}
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img src={photo_url} alt="Your display as photographed" className="block w-full" />
            {/* The edit fills the same frame, revealed from the left. */}
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img
              src={generated_image_url}
              alt="AI-edited illustration of the display with the top three actions applied"
              className="absolute inset-0 h-full w-full object-cover"
              style={{ clipPath: `inset(0 ${100 - split}% 0 0)` }}
            />
            <div
              className="pointer-events-none absolute inset-y-0 w-0.5 bg-white shadow"
              style={{ left: `${split}%` }}
              aria-hidden
            />
            <span className="pointer-events-none absolute left-2 top-2 rounded bg-black/60 px-2 py-0.5 text-xs font-medium text-white">
              AI-edited
            </span>
            <span className="pointer-events-none absolute right-2 top-2 rounded bg-black/60 px-2 py-0.5 text-xs font-medium text-white">
              Your photo
            </span>
            <input
              type="range"
              min={0}
              max={100}
              value={split}
              onChange={(event) => setSplit(Number(event.target.value))}
              aria-label="Drag to compare your photo with the AI-edited version"
              className="absolute inset-0 h-full w-full cursor-ew-resize opacity-0"
            />
          </div>
          <p className="mt-2 text-xs text-slate-500">
            Illustrative — AI-edited from your photo to suggest how the top three actions
            might look. It is not a prediction, and added signs are left blank for your own
            prices and messages.
          </p>
        </>
      ) : image_status === "pending" && !gaveUp ? (
        <div className="mt-3 rounded-lg border border-dashed border-slate-300 bg-white p-6 text-center">
          <p className="text-sm font-medium text-slate-700">
            Preparing an AI-edited version of your display…
          </p>
          <p className="mt-1 text-xs text-slate-500">
            Usually 15–30 seconds. Your review is ready below in the meantime.
          </p>
        </div>
      ) : (
        <p className="mt-3 rounded-lg border border-slate-200 bg-white p-4 text-sm text-slate-600">
          {image_status === "pending"
            ? "The AI-edited picture is taking longer than usual. Refresh the page in a minute to see it."
            : "The AI-edited picture could not be made for this display. The review is unaffected."}
        </p>
      )}
    </section>
  );
}
