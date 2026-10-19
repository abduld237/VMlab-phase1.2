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
import AuthFrame from "@/components/AuthFrame";
import { BackButton, Button, Card, Field, Notice, OrDivider, PageTitle, TipBox } from "@/components/ui";
import { Building, Lock, Mail, Shield, Sparkles, User } from "@/components/icons";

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
    <AuthFrame>
    <main>
      <BackButton href="/welcome" />

      <PageTitle
        className="mt-8"
        sub="Tell us a little about yourself. You will get your own workspace, with you as its administrator, so every recommendation can be personalised to your brand."
      >
        Create your creative profile
      </PageTitle>

      {sent ? (
        <Card className="mt-8">
          <TipBox>
            We have sent a confirmation link to <span className="font-semibold">{email}</span>.
            Open it on this device to finish creating your workspace.
          </TipBox>
        </Card>
      ) : (
        <form onSubmit={submit} className="mt-8 space-y-3">
          <Field label="Full name" icon={<User />} required value={name}
                 onChange={(e) => setName(e.target.value)} autoComplete="name" placeholder="Jane Smith" />
          <Field label="Email address" icon={<Mail />} type="email" required value={email}
                 onChange={(e) => setEmail(e.target.value)} autoComplete="email" placeholder="jane.smith@company.com" />
          <Field label="Company (optional)" icon={<Building />} value={company}
                 onChange={(e) => setCompany(e.target.value)} autoComplete="organization"
                 placeholder="Used to name your workspace" />
          <Field label="Password" icon={<Lock />} type="password" required minLength={MIN_PASSWORD}
                 value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="new-password"
                 placeholder={`At least ${MIN_PASSWORD} characters`} />

          <p className="flex items-start gap-3 px-2 pt-2 text-sm text-ink-muted">
            <Shield size={20} className="mt-0.5 shrink-0 text-ink-faint" />
            Your information is securely stored and only used to personalise your AI recommendations.
          </p>

          {error && <Notice tone="error">{error}</Notice>}
          {exists && (
            <Notice tone="warning">
              There is already an account for that email.{" "}
              <Link href="/login" className="font-semibold underline">Sign in</Link> or{" "}
              <Link href="/reset-password" className="font-semibold underline">reset your password</Link>.
            </Notice>
          )}

          <div className="pt-4">
            <Button type="submit" size="lg" block busy={busy} icon={<Sparkles size={20} />}>
              {busy ? "Creating your workspace…" : "Create My Workspace"}
            </Button>
          </div>
        </form>
      )}

      <OrDivider />
      <p className="text-center text-sm text-ink-muted">
        Already have an account?{" "}
        <Link href="/login" className="font-semibold text-violet-700 underline-offset-4 hover:underline">Sign in</Link>
      </p>
    </main>
    </AuthFrame>
  );
}
