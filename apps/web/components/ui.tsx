"use client";

/**
 * The shared building blocks of the client's design system.
 *
 * Every screen used to carry its own long class strings for the same handful
 * of things -- a primary button, a text field, an error box -- and they had
 * already drifted apart. These components are the one place each of those is
 * defined, so a page reads as what it contains, not how each part is painted.
 */

import Link from "next/link";
import { usePathname } from "next/navigation";
import { forwardRef, useEffect, useState, type ButtonHTMLAttributes, type InputHTMLAttributes, type ReactNode, type TextareaHTMLAttributes } from "react";
import AccountMenu from "@/components/AccountMenu";
import { getMe, type Me } from "@/lib/api";
import { ArrowLeft, Check, Eye, EyeOff, History, Inbox, Info, Sparkles, Store, Camera } from "@/components/icons";

export function cx(...parts: (string | false | null | undefined)[]): string {
  return parts.filter(Boolean).join(" ");
}

// ------------------------------------------------------------------ brand ---

/** The wordmark: "VMlab" with the violet full stop from the design's logo. */
export function Logo({ size = "md", href = "/" }: { size?: "md" | "lg" | "xl"; href?: string | null }) {
  const text = { md: "text-xl", lg: "text-3xl", xl: "text-6xl sm:text-7xl" }[size];
  const mark = (
    <span className={cx("font-sans font-bold tracking-tight text-ink", text)}>
      VMlab<span className="text-violet-600">.</span>
    </span>
  );
  return href ? (
    <Link href={href} aria-label="VMlab home" className="rounded-md">
      {mark}
    </Link>
  ) : (
    mark
  );
}

/**
 * A page title in the display serif, closed by a violet full stop -- the most
 * recognisable detail of the design. Pass the words without the stop.
 */
export function PageTitle({ children, sub, className }: { children: ReactNode; sub?: ReactNode; className?: string }) {
  return (
    <div className={className}>
      <h1 className="font-display text-[2rem] font-semibold leading-[1.1] tracking-tight text-ink text-balance sm:text-[2.6rem]">
        {children}
        <span className="text-violet-600">.</span>
      </h1>
      {sub && <p className="mt-3 max-w-prose text-[0.95rem] leading-relaxed text-ink-muted">{sub}</p>}
    </div>
  );
}

// ---------------------------------------------------------------- buttons ---

type ButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: "primary" | "secondary" | "ghost" | "danger";
  size?: "sm" | "md" | "lg";
  busy?: boolean;
  icon?: ReactNode;
  block?: boolean;
};

const BUTTON_BASE =
  "inline-flex items-center justify-center gap-2 font-semibold transition " +
  "disabled:cursor-not-allowed disabled:opacity-50";

const BUTTON_VARIANT = {
  primary: "bg-brand-gradient text-white shadow-glow hover:brightness-110 active:brightness-95",
  secondary: "border border-line-strong bg-white text-ink hover:border-violet-300 hover:text-violet-700",
  ghost: "text-violet-700 hover:bg-violet-50",
  danger: "border border-red-200 bg-white text-red-700 hover:bg-red-50",
};

const BUTTON_SIZE = {
  sm: "rounded-full px-3.5 py-1.5 text-xs",
  md: "rounded-xl px-5 py-2.5 text-sm",
  lg: "rounded-2xl px-6 py-4 text-base",
};

export function Button({
  variant = "primary",
  size = "md",
  busy,
  icon,
  block,
  className,
  children,
  disabled,
  ...props
}: ButtonProps) {
  return (
    <button
      {...props}
      disabled={disabled || busy}
      className={cx(BUTTON_BASE, BUTTON_VARIANT[variant], BUTTON_SIZE[size], block && "w-full", className)}
    >
      {busy && <span className="h-4 w-4 animate-spin rounded-full border-2 border-current border-r-transparent" />}
      {children}
      {!busy && icon}
    </button>
  );
}

/** A link styled as a button, for navigation that should look like an action. */
export function ButtonLink({
  href,
  variant = "primary",
  size = "md",
  block,
  icon,
  children,
}: {
  href: string;
  variant?: ButtonProps["variant"];
  size?: ButtonProps["size"];
  block?: boolean;
  icon?: ReactNode;
  children: ReactNode;
}) {
  return (
    <Link
      href={href}
      className={cx(BUTTON_BASE, BUTTON_VARIANT[variant ?? "primary"], BUTTON_SIZE[size ?? "md"], block && "w-full")}
    >
      {children}
      {icon}
    </Link>
  );
}

export function BackButton({ href = "/" }: { href?: string }) {
  return (
    <Link
      href={href}
      aria-label="Back"
      className="inline-flex h-11 w-11 items-center justify-center rounded-full bg-white text-ink shadow-card
                 transition hover:text-violet-700"
    >
      <ArrowLeft size={20} />
    </Link>
  );
}

// ------------------------------------------------------------- containers ---

export function Card({
  children,
  className,
  as: Tag = "section",
}: {
  children: ReactNode;
  className?: string;
  as?: "section" | "article" | "div" | "li";
}) {
  return (
    <Tag className={cx("rounded-card border border-line bg-white/90 p-5 shadow-card sm:p-6", className)}>
      {children}
    </Tag>
  );
}

/** The numbered violet badge and title that open each card in the design. */
export function SectionHeader({
  number,
  title,
  sub,
  aside,
  icon,
}: {
  number?: number;
  title: ReactNode;
  sub?: ReactNode;
  aside?: ReactNode;
  icon?: ReactNode;
}) {
  return (
    <div className="mb-4 flex items-start gap-3">
      {number !== undefined && (
        <span className="mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-violet-600 text-xs font-bold text-white">
          {number}
        </span>
      )}
      {icon && <span className="mt-0.5 shrink-0 text-violet-600">{icon}</span>}
      <div className="min-w-0 flex-1">
        <h2 className="text-base font-semibold text-ink">{title}</h2>
        {sub && <p className="mt-0.5 text-sm text-ink-muted">{sub}</p>}
      </div>
      {aside && <div className="shrink-0">{aside}</div>}
    </div>
  );
}

/** The lavender note with a sparkle, used for the AI's helpful asides. */
export function TipBox({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <div className={cx("flex items-start gap-3 rounded-2xl bg-lavender px-4 py-3.5 text-sm leading-relaxed text-ink-soft", className)}>
      <span className="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-white/70 text-violet-600">
        <Sparkles size={18} />
      </span>
      <div className="pt-1">{children}</div>
    </div>
  );
}

const NOTICE_STYLE = {
  error: "border-red-200 bg-red-50 text-red-800",
  success: "border-emerald-200 bg-emerald-50 text-emerald-900",
  warning: "border-amber-200 bg-amber-50 text-amber-900",
  info: "border-violet-200 bg-violet-50 text-ink-soft",
};

export function Notice({
  tone,
  title,
  children,
  className,
}: {
  tone: keyof typeof NOTICE_STYLE;
  title?: ReactNode;
  children?: ReactNode;
  className?: string;
}) {
  return (
    <div role={tone === "error" ? "alert" : "status"} className={cx("rounded-2xl border px-4 py-3 text-sm", NOTICE_STYLE[tone], className)}>
      {title && <p className="font-semibold">{title}</p>}
      {children && <div className={title ? "mt-1" : undefined}>{children}</div>}
    </div>
  );
}

/** The small reassurance line at the foot of the design's screens. */
export function FootNote({ icon, children }: { icon?: ReactNode; children: ReactNode }) {
  return (
    <p className="mt-6 flex items-center justify-center gap-2 text-center text-xs text-ink-faint">
      {icon}
      <span>{children}</span>
    </p>
  );
}

// ----------------------------------------------------------------- fields ---

const FIELD_SHELL =
  "group flex items-start gap-3 rounded-field border border-line bg-white px-4 py-3 shadow-[0_1px_2px_rgba(27,30,60,0.03)] " +
  "transition focus-within:border-violet-400 focus-within:ring-4 focus-within:ring-violet-100";

type FieldProps = InputHTMLAttributes<HTMLInputElement> & {
  label: ReactNode;
  icon?: ReactNode;
  hint?: ReactNode;
  trailing?: ReactNode;
};

/** A labelled input in the design's style: icon left, label above the value. */
export const Field = forwardRef<HTMLInputElement, FieldProps>(function Field(
  { label, icon, hint, trailing, className, type, ...props },
  ref,
) {
  const [reveal, setReveal] = useState(false);
  const isPassword = type === "password";
  return (
    <div className={className}>
      <label className={FIELD_SHELL}>
        {icon && <span className="mt-2.5 shrink-0 text-ink-muted group-focus-within:text-violet-600">{icon}</span>}
        <span className="min-w-0 flex-1">
          <span className="block text-xs font-medium text-ink-soft">{label}</span>
          <input
            ref={ref}
            type={isPassword && reveal ? "text" : type}
            {...props}
            className="mt-0.5 block w-full bg-transparent text-[0.95rem] text-ink placeholder:text-ink-faint focus:outline-none"
          />
        </span>
        {isPassword && (
          <button
            type="button"
            onClick={() => setReveal((value) => !value)}
            aria-label={reveal ? "Hide password" : "Show password"}
            className="mt-2 shrink-0 rounded-md text-ink-muted hover:text-violet-700"
          >
            {reveal ? <EyeOff size={20} /> : <Eye size={20} />}
          </button>
        )}
        {trailing}
      </label>
      {hint && <p className="mt-1.5 px-1 text-xs text-ink-faint">{hint}</p>}
    </div>
  );
});

type TextAreaProps = TextareaHTMLAttributes<HTMLTextAreaElement> & {
  label?: ReactNode;
  icon?: ReactNode;
  hint?: ReactNode;
};

export const TextArea = forwardRef<HTMLTextAreaElement, TextAreaProps>(function TextArea(
  { label, icon, hint, className, ...props },
  ref,
) {
  return (
    <div className={className}>
      <label className={FIELD_SHELL}>
        {icon && <span className="mt-0.5 shrink-0 text-ink-muted group-focus-within:text-violet-600">{icon}</span>}
        <span className="min-w-0 flex-1">
          {label && <span className="block text-xs font-medium text-ink-soft">{label}</span>}
          <textarea
            ref={ref}
            {...props}
            className={cx(
              "block w-full resize-y bg-transparent text-[0.95rem] leading-relaxed text-ink placeholder:text-ink-faint focus:outline-none",
              label ? "mt-1" : undefined,
            )}
          />
        </span>
      </label>
      {hint && <p className="mt-1.5 px-1 text-xs text-ink-faint">{hint}</p>}
    </div>
  );
});

// ------------------------------------------------------------------ chips ---

/** A selectable pill: outlined at rest, filled indigo with a check when on. */
export function Chip({
  selected,
  onClick,
  children,
  disabled,
  size = "md",
}: {
  selected?: boolean;
  onClick?: () => void;
  children: ReactNode;
  disabled?: boolean;
  size?: "sm" | "md";
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      aria-pressed={selected}
      className={cx(
        "inline-flex items-center gap-1.5 rounded-full border font-medium transition disabled:opacity-50",
        size === "sm" ? "px-3 py-1 text-xs" : "px-3.5 py-1.5 text-sm",
        selected
          ? "border-violet-700 bg-violet-800 text-white shadow-[0_4px_12px_-4px_rgba(61,44,158,0.5)]"
          : "border-line-strong bg-white text-ink-soft hover:border-violet-300 hover:text-violet-700",
      )}
    >
      {children}
      {selected && <Check size={14} strokeWidth={2.2} />}
    </button>
  );
}

/** A static label pill, for statuses and tags. */
export function Pill({ children, tone = "neutral", className }: { children: ReactNode; tone?: "neutral" | "violet" | "green" | "amber" | "red"; className?: string }) {
  const style = {
    neutral: "bg-cream-deep text-ink-soft",
    violet: "bg-lavender text-violet-800",
    green: "bg-emerald-50 text-emerald-800",
    amber: "bg-amber-50 text-amber-800",
    red: "bg-red-50 text-red-700",
  }[tone];
  return (
    <span className={cx("inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-xs font-medium", style, className)}>
      {children}
    </span>
  );
}

/** An "or" rule between two ways of doing the same thing. */
export function OrDivider() {
  return (
    <div className="my-5 flex items-center gap-3 text-xs text-ink-faint">
      <span className="h-px flex-1 bg-line" />
      <span className="rounded-full border border-line bg-white px-3 py-1">or</span>
      <span className="h-px flex-1 bg-line" />
    </div>
  );
}

// ---------------------------------------------------------------- top bar ---

const NAV = [
  { href: "/", label: "New review", icon: Camera },
  { href: "/history", label: "Past reviews", icon: History },
  { href: "/brand", label: "Brand", icon: Store },
];

/**
 * The header shared by every signed-in page: wordmark, the main destinations,
 * and the account menu. It used to be rebuilt by hand on six pages, each with a
 * slightly different set of links.
 */
export function TopBar({ me: given }: { me?: Me | null }) {
  const pathname = usePathname();
  const [fetched, setFetched] = useState<Me | null>(null);
  useEffect(() => {
    if (given === undefined) getMe().then(setFetched).catch(() => setFetched(null));
  }, [given]);
  const me = given === undefined ? fetched : given;
  const items = me?.role === "admin" ? [...NAV, { href: "/feedback", label: "Feedback", icon: Inbox }] : NAV;
  return (
    <header className="sticky top-0 z-20 -mx-4 mb-6 border-b border-line/70 bg-cream/85 px-4 backdrop-blur sm:-mx-6 sm:px-6">
      <div className="flex h-16 items-center justify-between gap-4">
        <Logo />
        <AccountMenu me={me} />
      </div>
      <nav aria-label="Main" className="-mx-1 flex gap-1 overflow-x-auto pb-3">
        {items.map(({ href, label, icon: Icon }) => {
          const active = href === "/" ? pathname === "/" : pathname?.startsWith(href);
          return (
            <Link
              key={href}
              href={href}
              aria-current={active ? "page" : undefined}
              className={cx(
                "inline-flex shrink-0 items-center gap-1.5 rounded-full px-3.5 py-1.5 text-sm font-medium transition",
                active ? "bg-white text-violet-800 shadow-card" : "text-ink-muted hover:bg-white/70 hover:text-ink",
              )}
            >
              <Icon size={16} />
              {label}
            </Link>
          );
        })}
      </nav>
    </header>
  );
}

export function Loading({ label = "Loading…" }: { label?: string }) {
  return (
    <p className="flex items-center gap-2 py-8 text-sm text-ink-muted">
      <span className="h-4 w-4 animate-spin rounded-full border-2 border-violet-500 border-r-transparent" />
      {label}
    </p>
  );
}

export { Info };
