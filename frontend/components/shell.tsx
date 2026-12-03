"use client";

/**
 * The application shell: sidebar, navigation, and the signed-in footer.
 *
 * Navigation items declare the scope they need and are hidden without it.
 * That is a courtesy to avoid dead ends — the server re-checks every scope, so
 * a hidden link is never the control.
 *
 * The rail is a second neutral layer, deliberately cooler and darker than the
 * content canvas. Two surfaces at the same value read as one plane with a
 * line drawn on it; this way the canvas reads as the thing you work in and
 * the rail as the thing you navigate with.
 */

import Link from "next/link";
import { usePathname } from "next/navigation";

import { Icon } from "./ui";
import { useSession } from "./session";

interface NavItem {
  href: string;
  label: string;
  icon: "overview" | "incident" | "investigation" | "telemetry" | "topology" | "evaluation" | "settings";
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

export function Sidebar() {
  const pathname = usePathname();
  const { user, can, signOut } = useSession();

  const isActive = (href: string) =>
    href === "/" ? pathname === "/" : pathname.startsWith(href);

  return (
    <aside className="on-rail flex w-60 shrink-0 flex-col justify-between border-r border-rail-line bg-rail text-white">
      <div className="min-h-0 flex-1 overflow-y-auto">
        <div className="px-4 py-5">
          <Link
            href="/"
            className="group flex items-center gap-2.5 rounded-lg px-1.5 py-1 transition-colors hover:bg-white/5"
          >
            <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-brand text-xs font-bold text-white shadow-[inset_0_1px_0_0_rgb(255_255_255_/_0.2)]">
              O
            </span>
            <span className="flex flex-col leading-none">
              <span className="text-sm font-semibold tracking-[-0.011em]">Occam</span>
              <span className="mt-1 text-2xs text-white/40">Root-cause analysis</span>
            </span>
          </Link>
        </div>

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
                          aria-current={active ? "page" : undefined}
                          className={`group relative flex items-center gap-2.5 rounded-lg px-2.5 py-1.5 text-sm transition-colors duration-150 ${
                            active
                              ? "bg-rail-raised font-medium text-white"
                              : "text-white/60 hover:bg-white/[0.04] hover:text-white/90"
                          }`}
                        >
                          {/* The active marker is a bar on the rail itself, so
                              the current screen is findable without reading. */}
                          <span
                            aria-hidden
                            className={`absolute -left-3 top-1/2 h-4 w-0.5 -translate-y-1/2 rounded-r-full bg-brand-soft transition-opacity duration-150 ${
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
      </div>

      {user && (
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
      )}
    </aside>
  );
}
