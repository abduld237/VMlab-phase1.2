"use client";

/**
 * Screen 2A: the workspace brand profile (FR-17).
 *
 * What is entered here is fed to the specialists as context, so a display is
 * judged against this retailer's own voice and categories rather than a generic
 * notion of good merchandising.
 *
 * Administrator-only, but enforced by the database rather than by hiding the
 * form: a standard user can open the page and will get a clear 403 on save. A
 * disabled input is a courtesy, not a control.
 */

import { useEffect, useState, type KeyboardEvent } from "react";
import { useRouter } from "next/navigation";
import { ApiError, getBrand, requireSession, updateBrand, type Brand } from "@/lib/api";
import Image from "next/image";
import AppShell from "@/components/AppShell";
import { Button, Card, Field, FootNote, Loading, Notice, PageTitle, SectionHeader, TextArea, TipBox } from "@/components/ui";
import { Check, Close, Lock, Palette, Pencil, Store, Type } from "@/components/icons";

const EMPTY: Brand = {
  brand_name: "",
  tone_of_voice: "",
  guidelines: "",
  colours: [],
  fonts: [],
  categories: [],
};

/** Pasting "navy, cream, brass" should still give three entries. */
function toList(value: string): string[] {
  return value
    .split(",")
    .map((part) => part.trim())
    .filter(Boolean);
}

/** True when the browser can paint this as a colour, so it earns a swatch. */
function isColour(value: string): boolean {
  return typeof CSS !== "undefined" && CSS.supports("color", value.replace(/\s+/g, ""));
}

/**
 * A short list entered as chips: type and press Enter (or a comma) to add,
 * × to remove. Stores the same string[] the comma field did.
 */
function ChipInput({
  label,
  icon,
  values,
  placeholder,
  onChange,
  swatches,
}: {
  label: string;
  icon: React.ReactNode;
  values: string[];
  placeholder: string;
  onChange: (next: string[]) => void;
  swatches?: boolean;
}) {
  const [draft, setDraft] = useState("");

  function commit() {
    const added = toList(draft).filter((v) => !values.some((x) => x.toLowerCase() === v.toLowerCase()));
    if (added.length) onChange([...values, ...added]);
    setDraft("");
  }

  function onKey(event: KeyboardEvent<HTMLInputElement>) {
    if (event.key === "Enter" || event.key === ",") {
      event.preventDefault();
      commit();
    } else if (event.key === "Backspace" && !draft && values.length) {
      onChange(values.slice(0, -1));
    }
  }

  return (
    <div>
      <p className="mb-2 flex items-center gap-2 text-sm font-medium text-ink">
        <span className="text-violet-600">{icon}</span>
        {label}
      </p>
      <div className="flex flex-wrap items-center gap-2 rounded-field border border-line bg-white p-2.5 focus-within:border-violet-400 focus-within:ring-4 focus-within:ring-violet-100">
        {values.map((value) => (
          <span
            key={value}
            className="inline-flex items-center gap-1.5 rounded-full border border-violet-200 bg-violet-50 py-1 pl-2.5 pr-1.5 text-sm font-medium text-violet-900"
          >
            {swatches && isColour(value) && (
              <span
                className="h-3.5 w-3.5 rounded-full border border-black/10"
                style={{ background: value.replace(/\s+/g, "") }}
              />
            )}
            {value}
            <button
              type="button"
              onClick={() => onChange(values.filter((v) => v !== value))}
              aria-label={`Remove ${value}`}
              className="rounded-full p-0.5 text-violet-700 hover:bg-violet-100"
            >
              <Close size={13} />
            </button>
          </span>
        ))}
        <input
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={onKey}
          onBlur={commit}
          placeholder={values.length ? "Add another…" : placeholder}
          aria-label={label}
          className="min-w-[8rem] flex-1 bg-transparent px-1.5 py-1 text-[0.95rem] text-ink placeholder:text-ink-faint focus:outline-none"
        />
      </div>
      <p className="mt-1.5 px-1 text-xs text-ink-faint">Press Enter to add each one.</p>
    </div>
  );
}

export default function BrandPage() {
  const router = useRouter();
  const [brand, setBrand] = useState<Brand>(EMPTY);
  const [loaded, setLoaded] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);

  useEffect(() => {
    let cancelled = false;

    async function load() {
      if (!(await requireSession(router))) return;
      try {
        const existing = await getBrand();
        if (!cancelled) {
          setBrand({ ...EMPTY, ...existing });
          setLoaded(true);
        }
      } catch (err) {
        if (!cancelled) {
          setError(err instanceof ApiError ? err.message : "Could not load the brand profile.");
          setLoaded(true);
        }
      }
    }

    load();
    return () => {
      cancelled = true;
    };
  }, [router]);

  async function save() {
    setBusy(true);
    setError(null);
    setSaved(false);
    try {
      await updateBrand(brand);
      setSaved(true);
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : "Could not save the brand profile. Please try again.",
      );
    } finally {
      setBusy(false);
    }
  }

  function set<K extends keyof Brand>(key: K, value: Brand[K]) {
    setBrand((current) => ({ ...current, [key]: value }));
    setSaved(false);
  }

  return (
    <AppShell>
      <div className="grid items-center gap-6 lg:grid-cols-[1fr_minmax(0,22rem)]">
        <div>
          <PageTitle sub="The more VMlab understands your brand, the better every recommendation becomes. This is used as context in every review.">
            Let&rsquo;s get to know your brand
          </PageTitle>
          <TipBox className="mt-5">
            VMlab remembers your brand identity, so every display review judges against how this brand
            actually talks and what it sells.
          </TipBox>
        </div>
        <div className="relative hidden aspect-[4/3] overflow-hidden rounded-card shadow-card lg:block">
          <Image src="/images/brand.webp" alt="" fill priority sizes="22rem" className="object-cover" />
        </div>
      </div>

      {!loaded ? (
        <Loading />
      ) : (
        <div className="mt-6 grid gap-4 lg:grid-cols-2 lg:items-start">
          <div className="space-y-4">
          <Card>
            <SectionHeader number={1} title="Brand identity" sub="Who you are, in your own words." />
            <div className="space-y-3">
              <Field label="Brand name" icon={<Pencil />} value={brand.brand_name ?? ""}
                     onChange={(event) => set("brand_name", event.target.value)} placeholder="Your brand" />
              <TextArea label="Tone of voice" rows={3} value={brand.tone_of_voice ?? ""}
                        placeholder="Warm and practical; never pushy."
                        onChange={(event) => set("tone_of_voice", event.target.value)} />
            </div>
          </Card>

          <Card>
            <SectionHeader number={3} title="Merchandising guidelines" sub="House rules a reviewer should judge against." />
            <TextArea rows={6} value={brand.guidelines ?? ""}
                      placeholder="Fixture standards, signage conventions, anything a new merchandiser would need told."
                      onChange={(event) => set("guidelines", event.target.value)} />
          </Card>
          </div>

          <Card>
            <SectionHeader number={2} title="Look and range" sub="What a shopper should recognise as yours." />
            <div className="space-y-5">
              <ChipInput label="Brand colours" icon={<Palette size={18} />} values={brand.colours}
                         placeholder="navy, cream, brass" swatches onChange={(next) => set("colours", next)} />
              <ChipInput label="Typefaces" icon={<Type size={18} />} values={brand.fonts}
                         placeholder="Gill Sans, Caslon" onChange={(next) => set("fonts", next)} />
              <ChipInput label="Categories sold" icon={<Store size={18} />} values={brand.categories}
                         placeholder="womenswear, homeware, gifting" onChange={(next) => set("categories", next)} />
            </div>
          </Card>

          <div className="space-y-4 lg:col-span-2">
          {error && <Notice tone="error">{error}</Notice>}
          {saved && (
            <Notice tone="success">
              <span className="inline-flex items-center gap-1.5"><Check size={16} /> Saved. Future reviews will use this.</span>
            </Notice>
          )}

          <Button onClick={save} busy={busy} size="lg" block>
            {busy ? "Saving…" : "Save brand profile"}
          </Button>
          <FootNote icon={<Lock size={14} />}>You can update your brand details anytime.</FootNote>
          </div>
        </div>
      )}
    </AppShell>
  );
}
