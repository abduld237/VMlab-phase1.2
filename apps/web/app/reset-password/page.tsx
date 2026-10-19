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
import AuthFrame from "@/components/AuthFrame";
import { BackButton, Button, Field, Notice, PageTitle, TipBox } from "@/components/ui";
import { Lock, Mail } from "@/components/icons";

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
    <AuthFrame>
    <main>
      <BackButton href="/login" />

      <PageTitle
        className="mt-8"
        sub={recovering ? "Pick something you have not used here before." : "We will email you a link to choose a new one."}
      >
        {recovering ? "Choose a new password" : "Reset your password"}
      </PageTitle>

      {recovering ? (
        <form onSubmit={setNewPassword} className="mt-8 space-y-3">
          <Field label="New password" icon={<Lock />} type="password" required minLength={MIN_PASSWORD}
                 value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="new-password"
                 placeholder={`At least ${MIN_PASSWORD} characters`} />
          {error && <Notice tone="error">{error}</Notice>}
          <div className="pt-3">
            <Button type="submit" size="lg" block busy={busy}>
              {busy ? "Saving…" : "Save new password"}
            </Button>
          </div>
        </form>
      ) : sent ? (
        <TipBox className="mt-8">
          If there is an account for <span className="font-semibold">{email}</span>, a reset link is on
          its way. Open it on this device.
        </TipBox>
      ) : (
        <form onSubmit={requestLink} className="mt-8 space-y-3">
          <Field label="Email address" icon={<Mail />} type="email" required value={email}
                 onChange={(e) => setEmail(e.target.value)} autoComplete="email" placeholder="you@company.com" />
          {error && <Notice tone="error">{error}</Notice>}
          <div className="pt-3">
            <Button type="submit" size="lg" block busy={busy}>
              {busy ? "Sending…" : "Send reset link"}
            </Button>
          </div>
        </form>
      )}

      <p className="mt-8 text-center text-sm">
        <Link href="/login" className="font-semibold text-violet-700 underline-offset-4 hover:underline">
          Back to sign in
        </Link>
      </p>
    </main>
    </AuthFrame>
  );
}
