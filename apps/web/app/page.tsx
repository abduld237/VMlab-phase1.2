"use client";

/**
 * Screens 2 and 3: capture or upload, add optional context, set the priority
 * mix, submit.
 *
 * The mix is per-analysis and deliberately not a saved workspace setting: the
 * right weighting for a clearance end-cap is not the right weighting for a
 * flagship window, and the client's own design puts the sliders on the capture
 * screen for exactly that reason. The browser remembers the last one used as a
 * convenience, which is a different thing from it being configuration.
 *
 * There are two file inputs, not one, and the reason is worth keeping.
 *
 * `capture="environment"` makes a phone open the rear camera immediately, which
 * is right for a merchandiser standing in front of the display. But it is not a
 * hint -- it removes the photo library entirely, so anyone reviewing a shot
 * taken earlier has no way in. A single input cannot serve both: with the
 * attribute the gallery is unreachable, without it the camera costs an extra
 * tap. So each path gets its own input, and the buttons say which is which.
 *
 * The camera button is hidden on pointer-fine devices. `capture` is ignored on
 * a desktop browser, so both buttons would open the same file dialog there and
 * one of them would be lying about it.
 *
 * `accept` is deliberately `image/*` rather than a list naming HEIC. iOS
 * transcodes HEIC to JPEG on upload *unless* the accept attribute asks for
 * HEIC, and the API decodes with Pillow, which has no HEIF support -- so naming
 * it means every iPhone photo arrives in a format the server then rejects as
 * "not a readable image". Asking for less gets us more. The real gate is
 * server-side anyway: validate_and_normalise re-encodes whatever arrives.
 */

import { useEffect, useRef, useState, type ChangeEvent } from "react";
import { useRouter } from "next/navigation";
import PriorityMix from "@/components/PriorityMix";
import {
  ApiError,
  BALANCED_PRIORITIES,
  createAnalysis,
  getMe,
  uploadImage,
  requireSession,
  type Me,
  type Priorities,
} from "@/lib/api";
import { Button, Card, Field, FootNote, Notice, PageTitle, SectionHeader, TipBox, TopBar } from "@/components/ui";
import { ArrowRight, Camera, Clock, ImageIcon, Lock, Store, Tag, Target, Upload } from "@/components/icons";

export default function CapturePage() {
  const router = useRouter();
  const [file, setFile] = useState<File | null>(null);
  const [preview, setPreview] = useState<string | null>(null);
  const [displayType, setDisplayType] = useState("");
  const [campaignObjective, setCampaignObjective] = useState("");
  const [heroProduct, setHeroProduct] = useState("");
  const [priorities, setPriorities] = useState<Priorities>(BALANCED_PRIORITIES);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Today's allowance, so a capped workspace learns it is nearly out before it
  // photographs a display, not after.
  const [me, setMe] = useState<Me | null>(null);
  const [warnings, setWarnings] = useState<string[]>([]);
  const libraryRef = useRef<HTMLInputElement>(null);
  const cameraRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    getMe().then(setMe).catch(() => setMe(null));
    requireSession(router);
  }, [router]);

  // Object URLs leak if they are not revoked; on a phone, repeatedly retaking a
  // photo would otherwise pin every previous frame in memory.
  useEffect(() => {
    if (!file) {
      setPreview(null);
      return;
    }
    const url = URL.createObjectURL(file);
    setPreview(url);
    return () => URL.revokeObjectURL(url);
  }, [file]);

  /**
   * Clearing the input's value matters. Without it, choosing the same file
   * twice in a row fires no change event at all -- the browser compares against
   * the current value and stays silent -- so a user who retakes a photo, does
   * not like it, and picks the original again sees the button do nothing.
   */
  function pick(event: ChangeEvent<HTMLInputElement>) {
    const chosen = event.target.files?.[0];
    event.target.value = "";
    if (chosen) setFile(chosen);
  }

  async function submit() {
    if (!file) return;
    setBusy(true);
    setError(null);
    setWarnings([]);

    try {
      const result = await uploadImage(file, {
        displayType: displayType || undefined,
        campaignObjective: campaignObjective || undefined,
        heroProduct: heroProduct || undefined,
      });
      if (result.quality_flags.length > 0) setWarnings(result.quality_flags);

      // Starting the analysis returns as soon as the row exists; the graph runs
      // on the server and the analysis page polls it. Routing on the analysis
      // id rather than the upload id is what makes that page addressable -- the
      // user can close the tab and come back to the same run.
      const analysis = await createAnalysis(result.upload_id, priorities);
      router.push(`/analysis/${analysis.id}`);
    } catch (err) {
      setError(
        err instanceof ApiError ? err.message : "Something went wrong. Please try again.",
      );
    } finally {
      setBusy(false);
    }
  }

  const left = me && me.daily_analysis_limit !== null
    ? Math.max(0, me.daily_analysis_limit - me.used_today)
    : null;

  return (
    <main>
      <TopBar me={me} />

      <PageTitle sub="Photograph the display straight on, at eye level, filling most of the frame. VMlab's three specialists review it in under a minute.">
        Analyse any display
      </PageTitle>

      <TipBox className="mt-5">
        <span className="inline-flex items-center gap-1.5 font-medium text-ink">
          <Clock size={16} /> Less than 60 seconds
        </span>
        <span className="block">Creative, shopper-psychology and commercial feedback, plus an AI-edited picture of the top changes.</span>
      </TipBox>

      <input ref={libraryRef} type="file" accept="image/*" className="sr-only" onChange={pick} />
      <input ref={cameraRef} type="file" accept="image/*" capture="environment" className="sr-only" onChange={pick} />

      <Card className="mt-6">
        <SectionHeader number={1} title="Your display" sub="A photo from this device, or take one now." />
        {preview ? (
          <div className="space-y-3">
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img
              src={preview}
              alt="The display you photographed"
              className="w-full rounded-2xl border border-line object-cover"
            />
            <div className="flex gap-2">
              <Button variant="secondary" size="sm" onClick={() => libraryRef.current?.click()} icon={<ImageIcon size={16} />}>
                Choose a different photo
              </Button>
              <Button
                variant="secondary"
                size="sm"
                onClick={() => cameraRef.current?.click()}
                className="hidden [@media(pointer:coarse)]:inline-flex"
                icon={<Camera size={16} />}
              >
                Retake
              </Button>
            </div>
          </div>
        ) : (
          // Reversed on a phone so the camera sits on top: the common case there
          // is a merchandiser standing in front of the display. On desktop the
          // camera button is not rendered at all, so order is moot.
          <div className="flex flex-col gap-3 [@media(pointer:coarse)]:flex-col-reverse">
            <button
              onClick={() => libraryRef.current?.click()}
              className="flex h-56 w-full flex-col items-center justify-center gap-2 rounded-2xl border-2 border-dashed
                         border-violet-300 bg-violet-50/50 text-ink-soft transition hover:border-violet-500 hover:bg-violet-50"
            >
              <span className="flex h-12 w-12 items-center justify-center rounded-full bg-white text-violet-600 shadow-card">
                <Upload size={24} />
              </span>
              <span className="font-semibold text-ink">Choose a photo</span>
              <span className="text-xs text-ink-muted">JPEG, PNG or WebP · from this device</span>
            </button>
            <Button
              variant="secondary"
              size="lg"
              block
              onClick={() => cameraRef.current?.click()}
              className="hidden [@media(pointer:coarse)]:flex"
              icon={<Camera size={20} />}
            >
              Take a photo now
            </Button>
          </div>
        )}
      </Card>

      <Card className="mt-4">
        <SectionHeader number={2} title="Context" sub="Optional, but it sharpens the advice." />
        <div className="space-y-3">
          <Field label="Display type" icon={<Store />} value={displayType} placeholder="Window, end-cap, table…"
                 onChange={(event) => setDisplayType(event.target.value)} />
          <Field label="Campaign or objective" icon={<Target />} value={campaignObjective}
                 placeholder="Summer sale, new arrivals…" onChange={(event) => setCampaignObjective(event.target.value)} />
          <Field label="Hero product" icon={<Tag />} value={heroProduct} placeholder="The product this should sell"
                 onChange={(event) => setHeroProduct(event.target.value)} />
        </div>
      </Card>

      <Card className="mt-4">
        <PriorityMix value={priorities} onChange={setPriorities} disabled={busy} />
      </Card>

      {warnings.length > 0 && (
        <Notice tone="warning" title="This photo may limit the analysis" className="mt-4">
          <ul className="list-inside list-disc">
            {warnings.map((warning) => (
              <li key={warning}>{warning}</li>
            ))}
          </ul>
        </Notice>
      )}

      {error && <Notice tone="error" className="mt-4">{error}</Notice>}

      <div className="mt-6">
        <Button onClick={submit} disabled={!file} busy={busy} size="lg" block icon={<ArrowRight size={20} />}>
          {busy ? "Starting analysis…" : "Start AI Review"}
        </Button>
      </div>
      {left !== null && me && (
        <p className="mt-3 text-center text-xs text-ink-muted">
          {left} of {me.daily_analysis_limit} analyses left today
        </p>
      )}
      <FootNote icon={<Lock size={14} />}>Your photos stay private to your workspace.</FootNote>
    </main>
  );
}
