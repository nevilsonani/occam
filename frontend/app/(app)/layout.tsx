"use client";

/**
 * The authenticated shell.
 *
 * Redirects to login when there is no session. This is a routing convenience,
 * not a security control — every endpoint behind it enforces its own scopes,
 * and a client-side check protects nothing on its own.
 */

import { useEffect } from "react";
import { useRouter } from "next/navigation";

import { useSession } from "@/components/session";
import { Sidebar } from "@/components/shell";

export default function AppLayout({ children }: { children: React.ReactNode }) {
  const { user, loading } = useSession();
  const router = useRouter();

  useEffect(() => {
    if (!loading && !user) router.replace("/login");
  }, [loading, user, router]);

  if (loading || !user) {
    return (
      <div className="flex min-h-screen items-center justify-center">
        <span className="h-4 w-4 animate-spin rounded-full border-2 border-ink-muted border-t-transparent" />
      </div>
    );
  }

  return (
    <div className="flex min-h-screen">
      <Sidebar />
      <main className="flex-1 overflow-x-hidden">
        <div className="mx-auto max-w-6xl px-8 py-8">{children}</div>
      </main>
    </div>
  );
}
