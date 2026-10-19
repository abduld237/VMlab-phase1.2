/**
 * The frame for sign-up, sign-in and password reset, after the client's
 * "Create your creative profile" screen: a lifestyle photograph across the top
 * on a phone, and beside the form on a desktop.
 *
 * The photograph is generated for VMlab (scripts/generate_ui_images.py), so
 * there is nothing to license.
 */

import Image from "next/image";
import type { ReactNode } from "react";

export default function AuthFrame({ children, image = "/images/auth.webp" }: { children: ReactNode; image?: string }) {
  return (
    <div className="min-h-screen lg:grid lg:grid-cols-[minmax(0,1fr)_minmax(0,1.05fr)]">
      {/* phone: photograph header that fades into the page */}
      <div className="relative h-56 overflow-hidden sm:h-72 lg:hidden">
        <Image src={image} alt="" fill priority sizes="100vw" className="object-cover" />
        <div className="absolute inset-0 bg-gradient-to-b from-transparent via-cream/10 to-cream" />
      </div>

      <div className="-mt-16 px-4 pb-16 sm:px-6 lg:mt-0 lg:flex lg:items-center lg:px-14 lg:py-12">
        <div className="relative mx-auto w-full max-w-md">{children}</div>
      </div>

      {/* desktop: the same photograph, framed, beside the form */}
      <div className="sticky top-0 hidden h-screen p-5 lg:block">
        <div className="relative h-full overflow-hidden rounded-[2rem] shadow-card">
          <Image src={image} alt="" fill priority sizes="50vw" className="object-cover" />
          <div className="absolute inset-0 bg-gradient-to-t from-ink/35 via-transparent to-transparent" />
          <p className="absolute bottom-8 left-8 right-8 font-display text-3xl font-normal leading-tight text-white text-balance">
            Your visual merchandising AI partner<span className="text-violet-300">.</span>
          </p>
        </div>
      </div>
    </div>
  );
}
