"use client";

/**
 * Forgotten password, in two halves on one page.
 *
 * Arriving normally: ask for an email and send a reset link pointing back here.
 * Arriving from that link: Supabase signs the person in with a short-lived
 * recovery session and fires PASSWORD_RECOVERY, at which point the page shows
 * the set-a-new-password form instead.
 *
 * The confirmation after requesting a link is deliberately the same whether or
 * not the address has an account, so this page cannot be used to find out who
 * is registered. `/reset-password` must be listed in Supabase's Redirect URLs or
 * the link bounces to the site root.
 */

import { useEffect, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { getSupabase } from "@/lib/api";

const INPUT =
  "mt-1 w-full rounded-md border border-slate-300 px-3 py-2 text-base " +
  "focus:border-slate-500 focus:outline-none focus:ring-1 focus:ring-slate-500";

const MIN_PASSWORD = 8;

export default function ResetPasswordPage() {
  const router = useRouter();
  const [recovering, setRecovering] = useState(false);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [sent, setSent] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    // The recovery link carries type=recovery in the URL fragment; the event is
    // the authoritative signal, the fragment covers a listener attached late.
    if (typeof window !== "undefined" && window.location.hash.includes("type=recovery")) {
      setRecovering(true);
    }
    const { data } = getSupabase().auth.onAuthStateChange((event) => {
      if (event === "PASSWORD_RECOVERY") setRecovering(true);
    });
    return () => data.subscription.unsubscribe();
  }, []);

  async function requestLink(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    const { error } = await getSupabase().auth.resetPasswordForEmail(email, {
      redirectTo: `${window.location.origin}/reset-password`,
    });
    setBusy(false);
    // Rate limiting is the one error worth showing; anything about the address
    // itself would reveal whether it has an account.
    if (error && /rate|too many/i.test(error.message)) setError(error.message);
    else setSent(true);
  }

  async function setNewPassword(event: React.FormEvent) {
    event.preventDefault();
    if (password.length < MIN_PASSWORD) {
      setError(`Use at least ${MIN_PASSWORD} characters for your password.`);
      return;
    }
    setBusy(true);
    setError(null);
    const { error } = await getSupabase().auth.updateUser({ password });
    setBusy(false);
    if (error) setError(error.message);
    else router.replace("/");
  }

  return (
    <main className="flex min-h-screen flex-col justify-center py-12">
      <h1 className="text-2xl font-semibold text-slate-900">
        {recovering ? "Choose a new password" : "Reset your password"}
      </h1>

      {recovering ? (
        <form onSubmit={setNewPassword} className="mt-8 space-y-4">
          <label className="block">
            <span className="text-sm font-medium text-slate-700">New password</span>
            <input type="password" required minLength={MIN_PASSWORD} value={password}
                   onChange={(e) => setPassword(e.target.value)}
                   autoComplete="new-password" className={INPUT} />
          </label>
          {error && (
            <p className="rounded-lg border border-red-300 bg-red-50 p-3 text-sm text-red-800">{error}</p>
          )}
          <button type="submit" disabled={busy}
                  className="w-full rounded-lg bg-slate-900 py-3 font-medium text-white
                             disabled:bg-slate-300 hover:bg-slate-800">
            {busy ? "Saving…" : "Save new password"}
          </button>
        </form>
      ) : sent ? (
        <div className="mt-8 rounded-lg border border-slate-200 bg-white p-4 text-sm text-slate-700">
          If there is an account for <span className="font-medium">{email}</span>, a reset link
          is on its way. Open it on this device.
        </div>
      ) : (
        <form onSubmit={requestLink} className="mt-8 space-y-4">
          <label className="block">
            <span className="text-sm font-medium text-slate-700">Work email</span>
            <input type="email" required value={email} onChange={(e) => setEmail(e.target.value)}
                   autoComplete="email" className={INPUT} />
          </label>
          {error && (
            <p className="rounded-lg border border-red-300 bg-red-50 p-3 text-sm text-red-800">{error}</p>
          )}
          <button type="submit" disabled={busy}
                  className="w-full rounded-lg bg-slate-900 py-3 font-medium text-white
                             disabled:bg-slate-300 hover:bg-slate-800">
            {busy ? "Sending…" : "Send reset link"}
          </button>
        </form>
      )}

      <p className="mt-6 text-sm text-slate-600">
        <Link href="/login" className="font-medium underline">Back to sign in</Link>
      </p>
    </main>
  );
}
