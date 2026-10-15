"use client";

/**
 * Sign in.
 *
 * Email and password is the main path; a one-time email link is offered as the
 * alternative for anyone who would rather not keep a password.
 *
 * The link option passes `shouldCreateUser: false`. Supabase's default is true,
 * which made this login box quietly create a new auth user for any unknown
 * address — an account with no workspace, whose owner then met "not assigned to
 * a workspace" at the first analysis. Accounts are now created only on the
 * sign-up page, where a workspace is created alongside them.
 */

import { useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { getSupabase } from "@/lib/api";

const INPUT =
  "mt-1 w-full rounded-md border border-slate-300 px-3 py-2 text-base " +
  "focus:border-slate-500 focus:outline-none focus:ring-1 focus:ring-slate-500";

/** Supabase's messages are written for developers; these are written for people. */
function explain(message: string): string {
  if (/invalid login credentials/i.test(message)) return "That email and password do not match.";
  if (/email not confirmed/i.test(message))
    return "Please confirm your email first — open the link we sent when you signed up.";
  if (/signups not allowed|user not found/i.test(message))
    return "There is no account for that email. Create one below.";
  return message;
}

export default function LoginPage() {
  const router = useRouter();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [useLink, setUseLink] = useState(false);
  const [sent, setSent] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function signIn(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);

    if (useLink) {
      const { error } = await getSupabase().auth.signInWithOtp({
        email,
        options: {
          shouldCreateUser: false,
          emailRedirectTo: typeof window !== "undefined" ? window.location.origin : undefined,
        },
      });
      if (error) setError(explain(error.message));
      else setSent(true);
    } else {
      const { error } = await getSupabase().auth.signInWithPassword({ email, password });
      if (error) setError(explain(error.message));
      else router.replace("/");
    }
    setBusy(false);
  }

  return (
    <main className="flex min-h-screen flex-col justify-center py-12">
      <h1 className="text-2xl font-semibold text-slate-900">VMlab</h1>
      <p className="mt-1 text-sm text-slate-600">Sign in to your workspace.</p>

      {sent ? (
        <div className="mt-8 rounded-lg border border-slate-200 bg-white p-4 text-sm text-slate-700">
          Check <span className="font-medium">{email}</span> for a sign-in link.
        </div>
      ) : (
        <form onSubmit={signIn} className="mt-8 space-y-4">
          <label className="block">
            <span className="text-sm font-medium text-slate-700">Work email</span>
            <input type="email" required value={email} onChange={(e) => setEmail(e.target.value)}
                   autoComplete="email" className={INPUT} />
          </label>

          {!useLink && (
            <label className="block">
              <span className="flex items-baseline justify-between">
                <span className="text-sm font-medium text-slate-700">Password</span>
                <Link href="/reset-password" className="text-xs text-slate-600 underline">
                  Forgot password?
                </Link>
              </span>
              <input type="password" required value={password}
                     onChange={(e) => setPassword(e.target.value)}
                     autoComplete="current-password" className={INPUT} />
            </label>
          )}

          {error && (
            <p className="rounded-lg border border-red-300 bg-red-50 p-3 text-sm text-red-800">
              {error}
            </p>
          )}

          <button type="submit" disabled={busy}
                  className="w-full rounded-lg bg-slate-900 py-3 font-medium text-white
                             disabled:bg-slate-300 hover:bg-slate-800">
            {busy ? "Signing in…" : useLink ? "Email me a sign-in link" : "Sign in"}
          </button>

          <button type="button" onClick={() => { setUseLink(!useLink); setError(null); }}
                  className="w-full text-sm text-slate-600 underline">
            {useLink ? "Sign in with a password instead" : "Email me a sign-in link instead"}
          </button>
        </form>
      )}

      <p className="mt-6 text-sm text-slate-600">
        New to VMlab?{" "}
        <Link href="/signup" className="font-medium underline">Create an account</Link>
      </p>
    </main>
  );
}
