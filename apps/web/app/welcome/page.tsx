"use client";

/**
 * The welcome screen from the client's design (Vmlab_design, first screen):
 * the wordmark, the promise, three pillars, a styled shelf, and one way in.
 *
 * Signed-in visitors never see it -- they go straight to a new review. It is
 * the landing for everyone else, which is why the app's signed-out redirects
 * point here rather than at the sign-in form.
 */

import { useEffect } from "react";
import Image from "next/image";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { getSupabase } from "@/lib/api";
import { ArrowRight, Cube, Grid, Sparkles } from "@/components/icons";
import { ButtonLink, Wordmark } from "@/components/ui";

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
    <main className="min-h-screen lg:grid lg:grid-cols-[minmax(0,1fr)_minmax(0,1.1fr)]">
      <div className="flex flex-col items-center px-4 pt-14 text-center sm:px-6 lg:justify-center lg:px-14 lg:py-12">
        <Wordmark className="text-6xl sm:text-7xl" />
        <span className="mt-6 h-0.5 w-12 rounded-full bg-violet-500" />
        <p className="mt-6 text-lg font-medium tracking-wide text-ink-soft sm:text-xl">
          Your Visual Merchandising AI Partner
        </p>

        <ul className="mt-10 grid w-full max-w-md grid-cols-3 divide-x divide-line">
          {PILLARS.map(({ icon: Icon, label }) => (
            <li key={label} className="flex flex-col items-center gap-3 px-2">
              <Icon size={30} className="text-ink-muted" strokeWidth={1.3} />
              <span className="text-sm leading-snug text-ink-muted">{label}</span>
            </li>
          ))}
        </ul>

        {/* phone: the styled shelf sits between the promise and the way in */}
        <div className="relative mt-10 h-72 w-[calc(100%+2rem)] overflow-hidden sm:h-96 lg:hidden">
          <Image src="/images/welcome.webp" alt="" fill priority sizes="100vw" className="object-cover object-bottom" />
          <div className="absolute inset-0 bg-gradient-to-b from-cream via-transparent to-cream" />
        </div>

        <div className="w-full max-w-md lg:mt-14">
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

        <p className="mb-10 mt-12 flex items-center gap-2 text-sm text-ink-faint">
          <Sparkles size={16} />
          Intelligent. Creative. Built for Visual Merchandisers.
        </p>
      </div>

      {/* desktop: the shelf, framed */}
      <div className="sticky top-0 hidden h-screen p-5 lg:block">
        <div className="relative h-full overflow-hidden rounded-[2rem] shadow-card">
          <Image src="/images/welcome.webp" alt="" fill priority sizes="55vw" className="object-cover" />
        </div>
      </div>
    </main>
  );
}
