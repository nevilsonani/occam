"use client";

/**
 * The application shell: navigation rail, mobile nav, and the signed-in footer.
 *
 * Navigation items declare the scope they need and are hidden without it.
 * That is a courtesy to avoid dead ends — the server re-checks every scope, so
 * a hidden link is never the control.
 *
 * The rail is a second neutral layer, deliberately cooler and darker than the
 * content canvas. Two surfaces at the same value read as one plane with a line
 * drawn on it; this way the canvas reads as the thing you work in and the rail
 * as the thing you navigate with.
 *
 * Below `lg` the rail becomes a slide-over behind a top bar. A 240px fixed
 * column on a 390px screen leaves 150px for the actual work, which is not a
 * narrow layout — it is an unusable one.
 */

import { useEffect, useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";

import { Icon } from "./ui";
import { useSession } from "./session";

interface NavItem {
  href: string;
  label: string;
  icon:
    | "overview"
    | "incident"
    | "investigation"
    | "telemetry"
    | "topology"
    | "evaluation"
    | "settings";
  scope?: string;
}

const SECTIONS: { title: string; items: NavItem[] }[] = [
  {
    title: "Investigate",
    items: [
      { href: "/", label: "Overview", icon: "overview" },
      { href: "/incidents", label: "Incidents", icon: "incident", scope: "incidents:read" },
      {
        href: "/investigations",
        label: "Investigations",
        icon: "investigation",
        scope: "investigations:read",
      },
    ],
  },
  {
    title: "Telemetry",
    items: [
      { href: "/telemetry", label: "Logs & ingest", icon: "telemetry", scope: "telemetry:read" },
      { href: "/topology", label: "Topology", icon: "topology", scope: "telemetry:read" },
    ],
  },
  {
    title: "Quality",
    items: [
      { href: "/evaluation", label: "Evaluation", icon: "evaluation", scope: "evaluation:read" },
    ],
  },
  {
    title: "Workspace",
    items: [{ href: "/settings", label: "Settings", icon: "settings" }],
  },
];

function Wordmark() {
  return (
    <span className="flex items-center gap-2.5">
      <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-brand text-xs font-bold text-white shadow-[inset_0_1px_0_0_rgb(255_255_255_/_0.2)]">
        O
      </span>
      <span className="flex flex-col leading-none">
        <span className="text-sm font-semibold tracking-[-0.011em]">Occam</span>
        <span className="mt-1 text-2xs text-white/40">Root-cause analysis</span>
      </span>
    </span>
  );
}

function NavTree({ onNavigate }: { onNavigate?: () => void }) {
  const pathname = usePathname();
  const { can } = useSession();

  const isActive = (href: string) =>
    href === "/" ? pathname === "/" : pathname.startsWith(href);

  return (
    <nav className="px-3 pb-4">
      {SECTIONS.map((section) => {
        const visible = section.items.filter((item) => !item.scope || can(item.scope));
        if (visible.length === 0) return null;
        return (
          <div key={section.title} className="mb-5">
            <p className="px-2.5 pb-1.5 text-2xs font-semibold uppercase tracking-[0.08em] text-white/30">
              {section.title}
            </p>
            <ul className="space-y-px">
              {visible.map((item) => {
                const active = isActive(item.href);
                return (
                  <li key={item.href}>
                    <Link
                      href={item.href}
                      onClick={onNavigate}
                      aria-current={active ? "page" : undefined}
                      className={`group relative flex items-center gap-2.5 rounded-lg py-1.5 pl-3.5 pr-2.5 text-sm transition-colors duration-150 ${
                        active
                          ? "bg-rail-raised font-medium text-white"
                          : "text-white/60 hover:bg-white/[0.04] hover:text-white/90"
                      }`}
                    >
                      {/* Inside the row's own padding, so it reads as a marker
                          on the item rather than a line clipped by the window. */}
                      <span
                        aria-hidden
                        className={`absolute left-1 top-1/2 h-3.5 w-[3px] -translate-y-1/2 rounded-full bg-brand-soft transition-opacity duration-150 ${
                          active ? "opacity-100" : "opacity-0"
                        }`}
                      />
                      <Icon
                        name={item.icon}
                        className={`h-4 w-4 transition-colors ${
                          active ? "text-brand-soft" : "text-white/35 group-hover:text-white/60"
                        }`}
                      />
                      {item.label}
                    </Link>
                  </li>
                );
              })}
            </ul>
          </div>
        );
      })}
    </nav>
  );
}

function SignedInFooter() {
  const { user, signOut } = useSession();
  if (!user) return null;

  return (
    <div className="shrink-0 border-t border-rail-line px-4 py-3.5">
      <div className="flex items-center gap-2.5">
        <span
          aria-hidden
          className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-rail-raised text-2xs font-semibold uppercase text-white/70 ring-1 ring-inset ring-white/10"
        >
          {(user.name || user.email).slice(0, 2)}
        </span>
        <div className="min-w-0 flex-1">
          <p className="truncate text-xs font-medium text-white/90">
            {user.name || user.email}
          </p>
          <p className="truncate text-2xs text-white/40">{user.role}</p>
        </div>
      </div>
      <button
        onClick={signOut}
        className="mt-2.5 flex w-full items-center justify-center gap-1.5 rounded-lg border border-rail-line px-2 py-1.5 text-2xs font-medium text-white/55 transition-colors hover:border-white/20 hover:bg-white/[0.04] hover:text-white/90"
      >
        Sign out
      </button>
    </div>
  );
}

/** The persistent rail. Desktop only. */
export function Sidebar() {
  return (
    <aside className="on-rail hidden w-60 shrink-0 flex-col justify-between border-r border-rail-line bg-rail text-white lg:flex">
      <div className="min-h-0 flex-1 overflow-y-auto">
        <div className="px-4 py-5">
          <Link
            href="/"
            className="flex rounded-lg px-1.5 py-1 transition-colors hover:bg-white/5"
          >
            <Wordmark />
          </Link>
        </div>
        <NavTree />
      </div>
      <SignedInFooter />
    </aside>
  );
}

/**
 * The small-viewport equivalent: a top bar, and the same tree in a slide-over.
 *
 * The panel is fixed to the viewport rather than positioned inside the layout,
 * so no scroll container can clip it.
 */
export function MobileNav() {
  const pathname = usePathname();

  // Openness is *derived* from the route it was opened on, rather than reset by
  // an effect. A panel that stays open over the page it just navigated to is
  // one the operator has to dismiss twice, and this closes it on browser
  // back/forward too without a second render pass.
  const [openedOn, setOpenedOn] = useState<string | null>(null);
  const open = openedOn === pathname;
  const setOpen = (next: boolean) => setOpenedOn(next ? pathname : null);

  useEffect(() => {
    if (!open) return;
    // `setOpenedOn` rather than the `setOpen` wrapper: the wrapper closes over
    // `pathname` and is rebuilt every render, so depending on it would tear
    // this listener down and rebuild it continuously.
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpenedOn(null);
    };
    document.addEventListener("keydown", onKey);
    document.body.style.overflow = "hidden";
    return () => {
      document.removeEventListener("keydown", onKey);
      document.body.style.overflow = "";
    };
  }, [open]);

  return (
    <>
      <header className="on-rail sticky top-0 z-30 flex h-14 shrink-0 items-center justify-between border-b border-rail-line bg-rail px-4 text-white lg:hidden">
        <Link href="/" className="flex">
          <Wordmark />
        </Link>
        <button
          onClick={() => setOpen(true)}
          aria-label="Open navigation"
          aria-expanded={open}
          className="flex h-9 w-9 items-center justify-center rounded-lg border border-rail-line text-white/70 transition-colors hover:bg-white/5 hover:text-white"
        >
          <Icon name="menu" className="h-4 w-4" />
        </button>
      </header>

      {open && (
        <div className="fixed inset-0 z-40 lg:hidden">
          <button
            aria-label="Close navigation"
            onClick={() => setOpen(false)}
            className="absolute inset-0 bg-ink/50 backdrop-blur-[2px]"
          />
          <div className="on-rail absolute inset-y-0 left-0 flex w-72 max-w-[85%] animate-rise-in flex-col justify-between border-r border-rail-line bg-rail text-white shadow-float">
            <div className="min-h-0 flex-1 overflow-y-auto">
              <div className="flex items-center justify-between px-4 py-4">
                <Wordmark />
                <button
                  onClick={() => setOpen(false)}
                  aria-label="Close navigation"
                  className="flex h-8 w-8 items-center justify-center rounded-lg text-white/60 transition-colors hover:bg-white/5 hover:text-white"
                >
                  <Icon name="cross" className="h-4 w-4" />
                </button>
              </div>
              <NavTree onNavigate={() => setOpen(false)} />
            </div>
            <SignedInFooter />
          </div>
        </div>
      )}
    </>
  );
}
