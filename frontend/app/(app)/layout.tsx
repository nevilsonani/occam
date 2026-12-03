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
import { MobileNav, Sidebar } from "@/components/shell";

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
    // The rail is fixed and the canvas scrolls under it. A sidebar that
    // scrolls away is the thing operators lose their place in.
    <div className="flex h-screen overflow-hidden">
      <Sidebar />
      <div className="flex min-w-0 flex-1 flex-col">
        <MobileNav />
        <main className="flex-1 overflow-y-auto overflow-x-hidden">
          <div className="mx-auto max-w-6xl px-5 py-7 sm:px-6 lg:px-10 lg:py-10">
            {children}
          </div>
        </main>
      </div>
    </div>
  );
}
