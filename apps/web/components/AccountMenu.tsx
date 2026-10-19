"use client";

/**
 * The right-hand side of the top bar: who is signed in, which workspace they
 * are in, and sign out.
 *
 * The role only decides what is *shown* (the top bar's Feedback link). Every
 * admin action is enforced again by row-level security, so a user who reached
 * the review page by typing its URL would find the approve buttons doing nothing.
 */

import { useRouter } from "next/navigation";
import { getSupabase, type Me } from "@/lib/api";
import { Logout } from "@/components/icons";

export default function AccountMenu({ me }: { me: Me | null }) {
  const router = useRouter();

  async function signOut() {
    await getSupabase().auth.signOut();
    router.replace("/login");
  }

  const initial = (me?.display_name || me?.email || "?").trim().charAt(0).toUpperCase();

  return (
    <div className="flex min-w-0 items-center gap-3">
      {me && (
        <div className="hidden min-w-0 text-right sm:block">
          <p className="truncate text-sm font-semibold text-ink">{me.display_name || me.email}</p>
          <p className="truncate text-xs text-ink-muted">{me.workspace}</p>
        </div>
      )}
      <span
        aria-hidden
        className="flex h-9 w-9 shrink-0 items-center justify-center rounded-full bg-lavender text-sm font-bold text-violet-800"
      >
        {initial}
      </span>
      <button
        onClick={signOut}
        className="inline-flex items-center gap-1.5 rounded-full border border-line bg-white px-3 py-1.5 text-xs font-medium text-ink-soft transition hover:border-violet-300 hover:text-violet-700"
      >
        <Logout size={15} />
        Sign out
      </button>
      {me && <span className="sr-only">Workspace: {me.workspace}</span>}
    </div>
  );
}
