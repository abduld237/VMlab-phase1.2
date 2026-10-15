"use client";

/**
 * Create an account — and with it, a workspace.
 *
 * Signing up is what provisions a workspace: the `self_signup` flag in the user
 * metadata tells the database trigger (migration 0008) to create a new tenant
 * with this person as its admin. Without the flag nothing is provisioned, which
 * is how users created any other way stay out of it. The name and company only
 * label things; nothing sent from here can choose a tenant or a role.
 *
 * With email confirmation on, Supabase returns no session and the person must
 * click the link first. With it off — local development — a session comes back
 * at once and they go straight in. Both are handled.
 */

import { useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { getSupabase } from "@/lib/api";

const INPUT =
  "mt-1 w-full rounded-md border border-slate-300 px-3 py-2 text-base " +
  "focus:border-slate-500 focus:outline-none focus:ring-1 focus:ring-slate-500";

const MIN_PASSWORD = 8;

export default function SignUpPage() {
  const router = useRouter();
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [company, setCompany] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [sent, setSent] = useState(false);
  const [exists, setExists] = useState(false);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setError(null);
    setExists(false);
    if (password.length < MIN_PASSWORD) {
      setError(`Use at least ${MIN_PASSWORD} characters for your password.`);
      return;
    }
    setBusy(true);

    const { data, error } = await getSupabase().auth.signUp({
      email,
      password,
      options: {
        data: { self_signup: true, name: name.trim(), company: company.trim() },
        emailRedirectTo: typeof window !== "undefined" ? window.location.origin : undefined,
      },
    });
    setBusy(false);

    if (error) {
      if (/already registered|already exists/i.test(error.message)) setExists(true);
      else setError(error.message);
      return;
    }
    // Supabase answers a sign-up for an address that is already registered with
    // a user that has no identities, rather than an error, so it cannot be used
    // to probe which emails have accounts. Treat it as "already exists".
    if (data.user && data.user.identities && data.user.identities.length === 0) {
      setExists(true);
      return;
    }
    if (data.session) router.replace("/");
    else setSent(true);
  }

  return (
    <main className="flex min-h-screen flex-col justify-center py-12">
      <h1 className="text-2xl font-semibold text-slate-900">Create your VMlab account</h1>
      <p className="mt-1 text-sm text-slate-600">
        You will get your own workspace, with you as its administrator.
      </p>

      {sent ? (
        <div className="mt-8 rounded-lg border border-slate-200 bg-white p-4 text-sm text-slate-700">
          We have sent a confirmation link to <span className="font-medium">{email}</span>.
          Open it on this device to finish creating your account.
        </div>
      ) : (
        <form onSubmit={submit} className="mt-8 space-y-4">
          <label className="block">
            <span className="text-sm font-medium text-slate-700">Your name</span>
            <input required value={name} onChange={(e) => setName(e.target.value)}
                   autoComplete="name" className={INPUT} />
          </label>
          <label className="block">
            <span className="text-sm font-medium text-slate-700">Work email</span>
            <input type="email" required value={email} onChange={(e) => setEmail(e.target.value)}
                   autoComplete="email" className={INPUT} />
          </label>
          <label className="block">
            <span className="text-sm font-medium text-slate-700">Password</span>
            <input type="password" required minLength={MIN_PASSWORD} value={password}
                   onChange={(e) => setPassword(e.target.value)}
                   autoComplete="new-password" className={INPUT} />
            <span className="mt-1 block text-xs text-slate-500">
              At least {MIN_PASSWORD} characters.
            </span>
          </label>
          <label className="block">
            <span className="text-sm font-medium text-slate-700">
              Company <span className="font-normal text-slate-500">(optional)</span>
            </span>
            <input value={company} onChange={(e) => setCompany(e.target.value)}
                   autoComplete="organization" className={INPUT}
                   placeholder="Used to name your workspace" />
          </label>

          {error && (
            <p className="rounded-lg border border-red-300 bg-red-50 p-3 text-sm text-red-800">
              {error}
            </p>
          )}
          {exists && (
            <p className="rounded-lg border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900">
              There is already an account for that email.{" "}
              <Link href="/login" className="font-medium underline">Sign in</Link> or{" "}
              <Link href="/reset-password" className="font-medium underline">reset your password</Link>.
            </p>
          )}

          <button type="submit" disabled={busy}
                  className="w-full rounded-lg bg-slate-900 py-3 font-medium text-white
                             disabled:bg-slate-300 hover:bg-slate-800">
            {busy ? "Creating your account…" : "Create account"}
          </button>
        </form>
      )}

      <p className="mt-6 text-sm text-slate-600">
        Already have an account?{" "}
        <Link href="/login" className="font-medium underline">Sign in</Link>
      </p>
    </main>
  );
}
