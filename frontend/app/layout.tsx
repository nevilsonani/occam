import type { Metadata } from "next";
import { Inter, JetBrains_Mono } from "next/font/google";

import { SessionProvider } from "@/components/session";
import "./globals.css";

/**
 * Two families, each with a job.
 *
 * Inter carries every piece of language in the product. JetBrains Mono carries
 * only things that are *data*: identifiers, service names, log templates,
 * digests, counts in tables. Monospace as a costume for "this is technical"
 * is how a console starts looking like a terminal emulator instead of a tool,
 * so the rule is narrow on purpose.
 *
 * Both are self-hosted at build time. A console that ships a strict CSP should
 * not then reach out to a font CDN on first paint.
 */
const sans = Inter({
  subsets: ["latin"],
  display: "swap",
  variable: "--font-sans",
});

const mono = JetBrains_Mono({
  subsets: ["latin"],
  display: "swap",
  weight: ["400", "500"],
  variable: "--font-mono",
});

export const metadata: Metadata = {
  title: "Occam — Root Cause Analysis",
  description:
    "Evidence-grounded incident root-cause analysis. Every claim carries a re-executable query.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className={`${sans.variable} ${mono.variable}`}>
      <body>
        <SessionProvider>{children}</SessionProvider>
      </body>
    </html>
  );
}
