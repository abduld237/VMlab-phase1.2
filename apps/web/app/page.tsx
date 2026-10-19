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
import Image from "next/image";
import AppShell from "@/components/AppShell";
import { Button, Card, Field, Notice, PageTitle, SectionHeader } from "@/components/ui";
import { Camera, Check, Clock, ImageIcon, Info, Lock, Sparkles, Store, Tag, Target, Upload } from "@/components/icons";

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
    <AppShell me={me}>
      <PageTitle sub="Capture one clear photograph of your display and VMlab's three specialists will review it against your brand profile, shopper psychology and commercial goals.">
        Let&rsquo;s review your display
      </PageTitle>

      <input ref={libraryRef} type="file" accept="image/*" className="sr-only" onChange={pick} />
      <input ref={cameraRef} type="file" accept="image/*" capture="environment" className="sr-only" onChange={pick} />

      <div className="mt-8 grid gap-6 lg:grid-cols-[minmax(0,1.35fr)_minmax(0,1fr)]">
        {/* ---- left: the dark capture panel ---- */}
        <section className="flex flex-col overflow-hidden rounded-card bg-ink text-white shadow-card">
          <div className="relative min-h-[18rem] w-full flex-1 sm:min-h-[22rem]">
            {preview ? (
              // eslint-disable-next-line @next/next/no-img-element
              <img src={preview} alt="The display you photographed" className="absolute inset-0 h-full w-full object-contain" />
            ) : (
              <>
                <Image src="/images/boutique.webp" alt="" fill priority sizes="(min-width: 1024px) 40rem, 100vw" className="object-cover opacity-45" />
                <div className="absolute inset-0 bg-gradient-to-t from-ink via-ink/40 to-ink/10" />
                <button
                  onClick={() => libraryRef.current?.click()}
                  className="absolute inset-0 flex flex-col items-center justify-center gap-3 text-center"
                >
                  <span className="flex h-16 w-16 items-center justify-center rounded-full border-4 border-white/80 bg-white/10 backdrop-blur transition hover:bg-white/20">
                    <Upload size={28} />
                  </span>
                  <span className="text-lg font-semibold">Choose a photo of your display</span>
                  <span className="text-xs text-white/70">JPEG, PNG or WebP · straight on, at eye level</span>
                </button>
              </>
            )}
            {preview && (
              <span className="absolute left-4 top-4 inline-flex items-center gap-1.5 rounded-full bg-emerald-500/90 px-3 py-1 text-xs font-semibold">
                <Check size={14} strokeWidth={2.4} /> Photo ready
              </span>
            )}
          </div>

          {/* the deck's capture toolbar, limited to what a browser can really do */}
          <div className="flex flex-wrap items-center justify-center gap-2 border-t border-white/10 px-4 py-4">
            <button
              onClick={() => cameraRef.current?.click()}
              className="hidden flex-col items-center gap-1 rounded-xl px-4 py-2 text-xs font-medium text-white/85 transition hover:bg-white/10 [@media(pointer:coarse)]:flex"
            >
              <Camera size={22} /> Take photo
            </button>
            <button
              onClick={() => libraryRef.current?.click()}
              className="flex flex-col items-center gap-1 rounded-xl px-4 py-2 text-xs font-medium text-white/85 transition hover:bg-white/10"
            >
              <ImageIcon size={22} /> {preview ? "Choose another image" : "Upload from gallery"}
            </button>
          </div>
        </section>

        {/* ---- right: what happens, details, mix ---- */}
        <div className="space-y-4">
          <Card>
            <SectionHeader icon={<Sparkles size={20} />} title="What I'll analyse" />
            <ul className="space-y-2.5 text-sm text-ink-soft">
              {[
                "Your brand profile and guidelines",
                "Creative & visual merchandising",
                "Retail psychology & customer behaviour",
                "Commercial performance",
                "An AI-edited picture of the top changes",
              ].map((line) => (
                <li key={line} className="flex items-center gap-2.5">
                  <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-lavender text-violet-700">
                    <Check size={12} strokeWidth={2.6} />
                  </span>
                  {line}
                </li>
              ))}
            </ul>
            <p className="mt-4 flex items-center gap-1.5 border-t border-line pt-3 text-xs text-ink-muted">
              <Clock size={14} /> Usually less than 60 seconds
            </p>
          </Card>

          <Card>
            <SectionHeader number={1} title="Display details" sub="Optional, but it sharpens the advice." />
            <div className="space-y-3">
              <Field label="Display type" icon={<Store />} value={displayType} placeholder="Window, end-cap, table…"
                     onChange={(event) => setDisplayType(event.target.value)} />
              <Field label="Campaign or objective" icon={<Target />} value={campaignObjective}
                     placeholder="Summer sale, new arrivals…" onChange={(event) => setCampaignObjective(event.target.value)} />
              <Field label="Hero product" icon={<Tag />} value={heroProduct} placeholder="The product this should sell"
                     onChange={(event) => setHeroProduct(event.target.value)} />
            </div>
          </Card>
        </div>
      </div>

      <Card className="mt-6">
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
        <Button onClick={submit} disabled={!file} busy={busy} size="lg" block icon={<Sparkles size={20} />}>
          {busy ? "Starting analysis…" : "Start AI Display Review"}
        </Button>
        {left !== null && me && (
          <p className="mt-3 text-center text-xs text-ink-muted lg:hidden">
            {left} of {me.daily_analysis_limit} analyses left today
          </p>
        )}
      </div>

      {/* the deck's "Better images = better recommendations" band */}
      <section className="mt-8 rounded-card border border-amber-200/70 bg-[#FBF4EA] p-5">
        <p className="flex items-center gap-2 text-sm font-semibold text-ink">
          <Info size={18} className="text-amber-700" /> Better images = better recommendations
        </p>
        <ul className="mt-3 grid gap-x-6 gap-y-2 text-sm text-ink-soft sm:grid-cols-2 lg:grid-cols-3">
          {[
            "Stand directly in front of the display",
            "Include the complete display",
            "Avoid customers blocking products",
            "Make sure the lighting is good",
            "Keep the camera level",
            "Step back rather than zooming",
          ].map((tip) => (
            <li key={tip} className="flex items-center gap-2">
              <Check size={14} className="shrink-0 text-amber-700" strokeWidth={2.4} /> {tip}
            </li>
          ))}
        </ul>
        <p className="mt-4 flex items-center gap-1.5 text-xs text-ink-muted">
          <Lock size={13} /> Your photos stay private to your workspace.
        </p>
      </section>
    </AppShell>
  );
}
