import type { Metadata, Viewport } from "next";
import { Fraunces, Plus_Jakarta_Sans } from "next/font/google";
import "./globals.css";

// Self-hosted by next/font at build time: no request to Google from the
// browser, and no layout shift while a web font arrives.
const display = Fraunces({
  subsets: ["latin"],
  weight: ["500", "600"],
  variable: "--font-display",
  display: "swap",
});
const sans = Plus_Jakarta_Sans({
  subsets: ["latin"],
  weight: ["400", "500", "600", "700"],
  variable: "--font-sans",
  display: "swap",
});

export const metadata: Metadata = {
  title: "VMlab — Display Analysis",
  description: "Your visual merchandising AI partner",
};

// Mobile-first is a PRD requirement, not a preference: the user is standing in
// front of a display with a phone, not at a desk.
export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  maximumScale: 1,
  themeColor: "#F7F3EE",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en-GB" className={`${display.variable} ${sans.variable}`}>
      <body>
        <div className="mx-auto min-h-screen w-full max-w-3xl px-4 pb-16 sm:px-6">{children}</div>
      </body>
    </html>
  );
}
