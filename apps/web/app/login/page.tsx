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
import AuthFrame from "@/components/AuthFrame";
import { BackButton, Button, Field, Notice, OrDivider, PageTitle, TipBox, Wordmark } from "@/components/ui";
import { ArrowRight, Lock, Mail } from "@/components/icons";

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
    <AuthFrame>
    <main>
      <BackButton href="/welcome" />

      <Wordmark className="mt-8 text-5xl" />

      <PageTitle className="mt-6" sub="Sign in to your workspace to review a display or pick up where you left off.">
        Welcome back
      </PageTitle>

      {sent ? (
        <TipBox className="mt-8">
          Check <span className="font-semibold">{email}</span> for a sign-in link.
        </TipBox>
      ) : (
        <form onSubmit={signIn} className="mt-8 space-y-3">
          <Field label="Email address" icon={<Mail />} type="email" required value={email}
                 onChange={(e) => setEmail(e.target.value)} autoComplete="email" placeholder="you@company.com" />

          {!useLink && (
            <>
              <Field label="Password" icon={<Lock />} type="password" required value={password}
                     onChange={(e) => setPassword(e.target.value)} autoComplete="current-password" />
              <div className="flex justify-end px-1">
                <Link href="/reset-password" className="text-xs font-medium text-violet-700 hover:underline">
                  Forgot password?
                </Link>
              </div>
            </>
          )}

          {error && <Notice tone="error">{error}</Notice>}

          <div className="pt-3">
            <Button type="submit" size="lg" block busy={busy} icon={<ArrowRight size={20} />}>
              {busy ? "Signing in…" : useLink ? "Email me a sign-in link" : "Sign in"}
            </Button>
          </div>

          <button type="button" onClick={() => { setUseLink(!useLink); setError(null); }}
                  className="w-full pt-2 text-sm font-medium text-ink-muted hover:text-violet-700">
            {useLink ? "Sign in with a password instead" : "Email me a sign-in link instead"}
          </button>
        </form>
      )}

      <OrDivider />
      <p className="text-center text-sm text-ink-muted">
        New to VMlab?{" "}
        <Link href="/signup" className="font-semibold text-violet-700 underline-offset-4 hover:underline">
          Create your workspace
        </Link>
      </p>
    </main>
    </AuthFrame>
  );
}
