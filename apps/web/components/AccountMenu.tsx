"use client";

/**
 * The right-hand side of every page header: the workspace name, the admin-only
 * feedback review link, and sign out.
 *
 * The role only decides what is *shown*. Every admin action is enforced again by
 * row-level security, so a user who reached the review page by typing its URL
 * would find the approve buttons doing nothing.
 */

import { useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { getMe, getSupabase, type Me } from "@/lib/api";

export default function AccountMenu() {
  const router = useRouter();
  const [me, setMe] = useState<Me | null>(null);

  useEffect(() => {
    getMe().then(setMe).catch(() => setMe(null));
  }, []);

  async function signOut() {
    await getSupabase().auth.signOut();
    router.replace("/login");
  }

  return (
    <div className="flex flex-col items-end gap-1 text-right">
      {me && <span className="text-xs text-slate-500">{me.workspace}</span>}
      <div className="flex gap-3">
        {me?.role === "admin" && (
          <Link href="/feedback" className="text-sm font-medium underline">
            Feedback
          </Link>
        )}
        <button onClick={signOut} className="text-sm font-medium text-slate-600 underline">
          Sign out
        </button>
      </div>
    </div>
  );
}
