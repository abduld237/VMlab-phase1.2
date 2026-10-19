"use client";

/**
 * The welcome screen from the client's design (Vmlab_design, first screen):
 * the wordmark, the promise, three pillars, and one way in.
 *
 * Signed-in visitors never see it -- they go straight to a new review. It is
 * the landing for everyone else, which is why the app's signed-out redirects
 * point here rather than at the sign-in form.
 */

import { useEffect } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { getSupabase } from "@/lib/api";
import { ArrowRight, Cube, Grid, Sparkles } from "@/components/icons";
import { ButtonLink, Logo } from "@/components/ui";

const PILLARS = [
  { icon: Sparkles, label: "AI-Powered Insights" },
  { icon: Grid, label: "Creative Intelligence" },
  { icon: Cube, label: "Merchandising Excellence" },
];

export default function WelcomePage() {
  const router = useRouter();

  useEffect(() => {
    getSupabase().auth.getSession().then(({ data }) => {
      if (data.session) router.replace("/");
    });
  }, [router]);

  return (
    <main className="flex min-h-[calc(100svh-4rem)] flex-col items-center justify-center py-12 text-center">
      {/* A soft architectural wash in place of photography until licensed imagery exists. */}
      <div aria-hidden className="pointer-events-none fixed inset-0 -z-10 overflow-hidden">
        <div className="absolute -bottom-40 left-1/2 h-[34rem] w-[34rem] -translate-x-1/2 rounded-full bg-violet-200/30 blur-3xl" />
        <div className="absolute -bottom-24 left-[12%] h-72 w-72 rounded-full bg-[#E8D9C8]/60 blur-3xl" />
        <div className="absolute -bottom-24 right-[10%] h-64 w-64 rounded-full bg-[#EADFD3]/70 blur-3xl" />
      </div>

      <Logo size="xl" href={null} />
      <span className="mt-6 h-0.5 w-12 rounded-full bg-violet-500" />
      <p className="mt-6 text-lg font-medium tracking-wide text-ink-soft sm:text-xl">
        Your Visual Merchandising AI Partner
      </p>

      <ul className="mt-12 grid w-full max-w-md grid-cols-3 divide-x divide-line">
        {PILLARS.map(({ icon: Icon, label }) => (
          <li key={label} className="flex flex-col items-center gap-3 px-2">
            <Icon size={30} className="text-ink-muted" strokeWidth={1.3} />
            <span className="text-sm leading-snug text-ink-muted">{label}</span>
          </li>
        ))}
      </ul>

      <div className="mt-16 w-full max-w-md">
        <ButtonLink href="/signup" size="lg" block icon={<ArrowRight size={20} />}>
          Begin Your Creative Journey
        </ButtonLink>
        <p className="mt-6 text-sm text-ink-muted">
          Already have an account?{" "}
          <Link href="/login" className="font-semibold text-violet-700 underline-offset-4 hover:underline">
            Sign in
          </Link>
        </p>
      </div>

      <p className="mt-14 flex items-center gap-2 text-sm text-ink-faint">
        <Sparkles size={16} />
        Intelligent. Creative. Built for Visual Merchandisers.
      </p>
    </main>
  );
}
