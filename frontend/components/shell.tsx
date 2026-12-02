"use client";

/**
 * The application shell: sidebar, navigation, and the signed-in footer.
 *
 * Navigation items declare the scope they need and are hidden without it.
 * That is a courtesy to avoid dead ends — the server re-checks every scope, so
 * a hidden link is never the control.
 */

import Link from "next/link";
import { usePathname } from "next/navigation";

import { useSession } from "./session";

interface NavItem {
  href: string;
  label: string;
  scope?: string;
}

const SECTIONS: { title: string; items: NavItem[] }[] = [
  {
    title: "Investigate",
    items: [
      { href: "/", label: "Overview" },
      { href: "/incidents", label: "Incidents", scope: "incidents:read" },
      { href: "/investigations", label: "Investigations", scope: "investigations:read" },
    ],
  },
  {
    title: "Telemetry",
    items: [
      { href: "/telemetry", label: "Logs & ingest", scope: "telemetry:read" },
      { href: "/topology", label: "Topology", scope: "telemetry:read" },
    ],
  },
  {
    title: "Quality",
    items: [{ href: "/evaluation", label: "Evaluation", scope: "evaluation:read" }],
  },
  {
    title: "Workspace",
    items: [{ href: "/settings", label: "Settings" }],
  },
];

export function Sidebar() {
  const pathname = usePathname();
  const { user, can, signOut } = useSession();

  const isActive = (href: string) =>
    href === "/" ? pathname === "/" : pathname.startsWith(href);

  return (
    <aside className="flex w-60 shrink-0 flex-col justify-between bg-ink text-white">
      <div>
        <div className="px-5 py-5">
          <Link href="/" className="flex items-center gap-2.5">
            <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-brand text-sm font-bold">
              O
            </span>
            <span className="text-sm font-semibold tracking-tight">Occam</span>
          </Link>
          <p className="mt-1 text-[11px] text-white/45">Root-cause analysis</p>
        </div>

        <nav className="px-3">
          {SECTIONS.map((section) => {
            const visible = section.items.filter((item) => !item.scope || can(item.scope));
            if (visible.length === 0) return null;
            return (
              <div key={section.title} className="mb-5">
                <p className="px-2 pb-1.5 text-[10px] font-semibold uppercase tracking-wider text-white/35">
                  {section.title}
                </p>
                <ul className="space-y-0.5">
                  {visible.map((item) => (
                    <li key={item.href}>
                      <Link
                        href={item.href}
                        className={`block rounded-lg px-2.5 py-1.5 text-[13px] transition ${
                          isActive(item.href)
                            ? "bg-white/10 font-medium text-white"
                            : "text-white/65 hover:bg-white/5 hover:text-white"
                        }`}
                      >
                        {item.label}
                      </Link>
                    </li>
                  ))}
                </ul>
              </div>
            );
          })}
        </nav>
      </div>

      {user && (
        <div className="border-t border-white/10 px-5 py-4">
          <p className="truncate text-xs font-medium text-white">{user.name || user.email}</p>
          <p className="truncate text-[11px] text-white/45">{user.email}</p>
          <p className="mt-0.5 text-[11px] text-white/45">
            {user.role} · {user.scopes.length} scopes
          </p>
          <button
            onClick={signOut}
            className="mt-2 text-[11px] text-white/55 underline underline-offset-2 hover:text-white"
          >
            Sign out
          </button>
        </div>
      )}
    </aside>
  );
}
