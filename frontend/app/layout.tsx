import type { Metadata } from "next";

import { SessionProvider } from "@/components/session";
import "./globals.css";

export const metadata: Metadata = {
  title: "Occam — root-cause analysis",
  description:
    "Evidence-grounded incident root-cause analysis. Every claim carries a re-executable query.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>
        <SessionProvider>{children}</SessionProvider>
      </body>
    </html>
  );
}
