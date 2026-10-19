"use client";

/**
 * The frame around every signed-in page, from the client's deck.
 *
 * On a desktop it is the deck's left sidebar: the VMLAB mark, the main
 * destinations, and who is signed in at the foot. On a phone -- where the
 * merchandiser actually stands in front of the display -- it collapses to a
 * compact bar with the same destinations as a scrolling strip.
 *
 * Only destinations that exist are listed. The deck's sidebar also shows Trend
 * Intelligence, Inspiration Library and others; linking to pages that are not
 * built would be a promise the product cannot keep yet.
 *
 * The signed-in user is looked up once here and handed to the page through the
 * render prop, so the capture page's allowance line and the sidebar agree.
 */

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useState, type ReactNode } from "react";
import { getMe, getSupabase, type Me } from "@/lib/api";
import { Camera, History, Inbox, Logout, Store } from "@/components/icons";
import { Logo, SidebarLogo, cx } from "@/components/ui";

const NAV = [
  { href: "/", label: "Display Review", icon: Camera },
  { href: "/history", label: "Past Reviews", icon: History },
  { href: "/brand", label: "Brand", icon: Store },
];
const ADMIN_NAV = [{ href: "/feedback", label: "Feedback", icon: Inbox }];

function initialOf(me: Me | null): string {
  return (me?.display_name || me?.email || "?").trim().charAt(0).toUpperCase();
}

function Avatar({ me, size = "md" }: { me: Me | null; size?: "sm" | "md" }) {
  return (
    <span
      aria-hidden
      className={cx(
        "flex shrink-0 items-center justify-center rounded-full bg-gradient-to-br from-violet-100 to-lavender font-bold text-violet-800 ring-2 ring-white",
        size === "md" ? "h-10 w-10 text-sm" : "h-8 w-8 text-xs",
      )}
    >
      {initialOf(me)}
    </span>
  );
}

function SignOutButton({ compact }: { compact?: boolean }) {
  const router = useRouter();
  async function signOut() {
    await getSupabase().auth.signOut();
    router.replace("/login");
  }
  return (
    <button
      onClick={signOut}
      className={cx(
        "inline-flex items-center gap-1.5 rounded-full border border-line bg-white font-medium text-ink-soft transition hover:border-violet-300 hover:text-violet-700",
        compact ? "px-3 py-1.5 text-xs" : "w-full justify-center px-3 py-2 text-sm",
      )}
    >
      <Logout size={15} />
      Sign out
    </button>
  );
}

export default function AppShell({
  children,
  me: given,
  width = "wide",
}: {
  children: ReactNode;
  /** Pass when the page already loaded the user; otherwise the shell fetches it. */
  me?: Me | null;
  width?: "wide" | "narrow";
}) {
  const pathname = usePathname();
  const [fetched, setFetched] = useState<Me | null>(null);
  useEffect(() => {
    if (given === undefined) getMe().then(setFetched).catch(() => setFetched(null));
  }, [given]);
  const me = given === undefined ? fetched : given;
  const items = me?.role === "admin" ? [...NAV, ...ADMIN_NAV] : NAV;
  const isActive = (href: string) => (href === "/" ? pathname === "/" : !!pathname?.startsWith(href));
  const left = me && me.daily_analysis_limit !== null ? Math.max(0, me.daily_analysis_limit - me.used_today) : null;

  return (
    <div className="min-h-screen">
      {/* ---- desktop sidebar ---- */}
      <aside className="fixed inset-y-0 left-0 z-30 hidden w-64 flex-col border-r border-line bg-cream-deep/70 px-4 py-6 backdrop-blur lg:flex">
        <SidebarLogo />
        <nav aria-label="Main" className="mt-10 flex flex-col gap-1">
          {items.map(({ href, label, icon: Icon }) => (
            <Link
              key={href}
              href={href}
              aria-current={isActive(href) ? "page" : undefined}
              className={cx(
                "flex items-center gap-3 rounded-xl px-3.5 py-2.5 text-sm font-medium transition",
                isActive(href)
                  ? "bg-white text-violet-800 shadow-card"
                  : "text-ink-muted hover:bg-white/60 hover:text-ink",
              )}
            >
              <Icon size={18} className={isActive(href) ? "text-violet-600" : undefined} />
              {label}
            </Link>
          ))}
        </nav>

        <div className="mt-auto space-y-4">
          {left !== null && me && (
            <div className="rounded-2xl bg-white/70 px-3.5 py-3 text-xs text-ink-muted">
              <p className="font-semibold text-ink">{left} of {me.daily_analysis_limit} reviews left</p>
              <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-line">
                <div
                  className="h-full rounded-full bg-brand-gradient"
                  style={{ width: `${me.daily_analysis_limit ? (left / me.daily_analysis_limit) * 100 : 0}%` }}
                />
              </div>
              <p className="mt-1.5">Resets at midnight UTC</p>
            </div>
          )}
          <div className="flex items-center gap-3 px-1">
            <Avatar me={me} />
            <div className="min-w-0">
              <p className="truncate text-sm font-semibold text-ink">{me?.display_name || me?.email || " "}</p>
              <p className="truncate text-xs text-ink-muted">{me?.workspace}</p>
            </div>
          </div>
          <SignOutButton />
        </div>
      </aside>

      {/* ---- phone / tablet bar ---- */}
      <header className="sticky top-0 z-20 border-b border-line/70 bg-cream/90 px-4 backdrop-blur sm:px-6 lg:hidden">
        <div className="flex h-16 items-center justify-between gap-3">
          <Logo />
          <div className="flex min-w-0 items-center gap-2">
            <span className="hidden min-w-0 text-right sm:block">
              <span className="block truncate text-xs font-semibold text-ink">{me?.display_name || me?.email}</span>
              <span className="block truncate text-[0.7rem] text-ink-muted">{me?.workspace}</span>
            </span>
            <Avatar me={me} size="sm" />
            <SignOutButton compact />
          </div>
        </div>
        <nav aria-label="Main" className="-mx-1 flex gap-1 overflow-x-auto pb-3">
          {items.map(({ href, label, icon: Icon }) => (
            <Link
              key={href}
              href={href}
              aria-current={isActive(href) ? "page" : undefined}
              className={cx(
                "inline-flex shrink-0 items-center gap-1.5 rounded-full px-3.5 py-1.5 text-sm font-medium transition",
                isActive(href) ? "bg-white text-violet-800 shadow-card" : "text-ink-muted hover:bg-white/70 hover:text-ink",
              )}
            >
              <Icon size={16} />
              {label}
            </Link>
          ))}
        </nav>
      </header>

      <main className="lg:pl-64">
        <div
          className={cx(
            "mx-auto w-full px-4 pb-16 pt-6 sm:px-6 lg:px-10 lg:pt-10",
            width === "wide" ? "max-w-6xl" : "max-w-3xl",
          )}
        >
          {me && <span className="sr-only">Workspace: {me.workspace}</span>}
          {children}
        </div>
      </main>
    </div>
  );
}
