"use client";

/**
 * The console's primitives.
 *
 * Small and unabstracted on purpose. A component library would be more code
 * than the nine screens that use it, and the thing that actually matters for
 * readability here is that a *tone* means the same thing everywhere — a green
 * pill is always "this supports the conclusion", never "this is enabled".
 *
 * Two conventions worth stating because every component below obeys them:
 *
 * - **Elevation is declared once.** A card gets a border. An overlay gets a
 *   shadow. Never both on the same surface.
 * - **Every interactive thing ships all of its states.** Default, hover, focus,
 *   active, disabled and busy. Half a state machine is how a UI starts feeling
 *   unfinished even when nothing is visibly wrong.
 */

import { useState, type ReactNode } from "react";

import type { Tone } from "@/lib/format";
import type { ApiError } from "@/lib/api";

/* ---------------------------------------------------------------- icons --
 * Drawn, not borrowed from the glyph table. One stroke weight, one grid, one
 * joint style — an arrow that is really the character "→" always sits on a
 * different baseline from the text it labels and scales on the wrong axis.
 */

type IconName =
  | "overview"
  | "incident"
  | "investigation"
  | "telemetry"
  | "topology"
  | "evaluation"
  | "settings"
  | "arrow-left"
  | "arrow-right"
  | "check"
  | "cross"
  | "minus"
  | "plus"
  | "copy"
  | "refresh"
  | "external"
  | "probe"
  | "menu";

const PATHS: Record<IconName, ReactNode> = {
  overview: (
    <>
      <path d="M3 9.5 10 4l7 5.5" />
      <path d="M5 9v7h10V9" />
    </>
  ),
  incident: (
    <>
      <path d="M10 3.5 2.8 16h14.4L10 3.5Z" />
      <path d="M10 8v3.5" />
      <path d="M10 13.8h.01" />
    </>
  ),
  investigation: (
    <>
      <circle cx="9" cy="9" r="5" />
      <path d="m12.8 12.8 3.4 3.4" />
    </>
  ),
  telemetry: (
    <>
      <path d="M2.5 12h3l2-5.5 2.5 9 2-6.5 1.5 3h4" />
    </>
  ),
  topology: (
    <>
      <circle cx="10" cy="4.5" r="2" />
      <circle cx="4.5" cy="15.5" r="2" />
      <circle cx="15.5" cy="15.5" r="2" />
      <path d="M8.6 6.2 5.9 13.7M11.4 6.2l2.7 7.5M6.5 15.5h7" />
    </>
  ),
  evaluation: (
    <>
      <path d="M4 16V8.5M8 16V4.5M12 16v-5M16 16v-9" />
    </>
  ),
  settings: (
    <>
      <circle cx="10" cy="10" r="2.5" />
      <path d="M10 2.5v2M10 15.5v2M17.5 10h-2M4.5 10h-2M15.3 4.7l-1.4 1.4M6.1 13.9l-1.4 1.4M15.3 15.3l-1.4-1.4M6.1 6.1 4.7 4.7" />
    </>
  ),
  "arrow-left": (
    <>
      <path d="M16 10H4" />
      <path d="m9 5-5 5 5 5" />
    </>
  ),
  "arrow-right": (
    <>
      <path d="M4 10h12" />
      <path d="m11 5 5 5-5 5" />
    </>
  ),
  check: <path d="m4 10.5 4 4 8-9" />,
  cross: <path d="M5 5l10 10M15 5 5 15" />,
  minus: <path d="M5 10h10" />,
  plus: <path d="M10 5v10M5 10h10" />,
  copy: (
    <>
      <rect x="7.5" y="7.5" width="9" height="9" rx="2" />
      <path d="M12.5 4.5h-7a2 2 0 0 0-2 2v7" />
    </>
  ),
  refresh: (
    <>
      <path d="M16.5 10a6.5 6.5 0 1 1-2-4.7" />
      <path d="M16.5 3v4h-4" />
    </>
  ),
  external: (
    <>
      <path d="M11 4h5v5" />
      <path d="M15.5 4.5 9 11" />
      <path d="M15 12v3.5a1.5 1.5 0 0 1-1.5 1.5h-9A1.5 1.5 0 0 1 3 15.5v-9A1.5 1.5 0 0 1 4.5 5H8" />
    </>
  ),
  // A crosshair, for the attempt to disprove. A magnifying glass means
  // "look closer"; this one means "aim at it and see if it holds".
  probe: (
    <>
      <circle cx="10" cy="10" r="4.25" />
      <path d="M10 2.5v2.25M10 15.25v2.25M17.5 10h-2.25M4.75 10H2.5" />
    </>
  ),
  menu: (
    <>
      <path d="M3.5 6h13M3.5 10h13M3.5 14h13" />
    </>
  ),
};

export function Icon({
  name,
  className = "h-4 w-4",
}: {
  name: IconName;
  className?: string;
}) {
  return (
    <svg
      viewBox="0 0 20 20"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.6}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      className={`shrink-0 ${className}`}
    >
      {PATHS[name]}
    </svg>
  );
}

/* ---------------------------------------------------------------- pills -- */

const TONE_CLASSES: Record<Tone, string> = {
  neutral: "bg-paper-sunken text-ink-soft ring-ink/10",
  brand: "bg-brand-wash text-brand-deep ring-brand/20",
  supports: "bg-supports-wash text-supports ring-supports/20",
  refutes: "bg-refutes-wash text-refutes ring-refutes/20",
  caution: "bg-caution-wash text-caution ring-caution/20",
};

export function Pill({
  children,
  tone = "neutral",
  title,
  icon,
}: {
  children: ReactNode;
  tone?: Tone;
  title?: string;
  icon?: IconName;
}) {
  return (
    <span
      title={title}
      className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-2xs font-medium ring-1 ring-inset ${TONE_CLASSES[tone]}`}
    >
      {icon && <Icon name={icon} className="h-3 w-3" />}
      {children}
    </span>
  );
}

/* ---------------------------------------------------------------- cards -- */

export function Card({
  title,
  hint,
  action,
  children,
  className = "",
}: {
  title?: string;
  hint?: string;
  action?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section
      className={`overflow-hidden rounded-card border border-paper-line bg-paper-raised ${className}`}
    >
      {(title || action) && (
        <header className="flex items-start justify-between gap-4 border-b border-paper-line-soft px-5 py-3.5">
          <div className="min-w-0">
            {title && (
              <h2 className="text-sm font-semibold tracking-[-0.008em] text-ink">{title}</h2>
            )}
            {hint && <p className="mt-1 max-w-measure text-xs text-ink-muted">{hint}</p>}
          </div>
          {action && <div className="shrink-0">{action}</div>}
        </header>
      )}
      {children}
    </section>
  );
}

/* -------------------------------------------------------------- buttons -- */

export function Button({
  children,
  onClick,
  type = "button",
  variant = "primary",
  size = "md",
  disabled = false,
  busy = false,
  icon,
  className = "",
}: {
  children: ReactNode;
  onClick?: () => void;
  type?: "button" | "submit";
  variant?: "primary" | "secondary" | "ghost" | "danger";
  size?: "sm" | "md";
  disabled?: boolean;
  busy?: boolean;
  icon?: IconName;
  className?: string;
}) {
  const variants = {
    primary:
      "bg-brand text-white shadow-[inset_0_1px_0_0_rgb(255_255_255_/_0.14)] hover:bg-brand-deep active:bg-brand-deep disabled:bg-brand/35 disabled:shadow-none",
    secondary:
      "border border-paper-line bg-paper-raised text-ink-soft hover:border-ink-faint/50 hover:bg-paper hover:text-ink active:bg-paper-sunken disabled:border-paper-line disabled:bg-paper disabled:text-ink-faint",
    ghost:
      "text-brand-deep hover:bg-brand-wash active:bg-brand-wash/70 disabled:text-ink-faint",
    danger:
      "border border-refutes/25 bg-paper-raised text-refutes hover:border-refutes/40 hover:bg-refutes-wash active:bg-refutes-wash disabled:border-paper-line disabled:text-ink-faint",
  };
  const sizes = {
    sm: "h-7 gap-1 px-2.5 text-2xs",
    md: "h-8 gap-1.5 px-3 text-xs",
  };
  return (
    <button
      type={type}
      onClick={onClick}
      // `busy` disables too: a second click on an in-flight action is the
      // easiest way to open two incidents by accident.
      disabled={disabled || busy}
      aria-busy={busy || undefined}
      className={`inline-flex shrink-0 items-center justify-center whitespace-nowrap rounded-lg font-medium transition-colors duration-150 disabled:cursor-not-allowed ${sizes[size]} ${variants[variant]} ${className}`}
    >
      {busy ? (
        <span className="h-3 w-3 animate-spin rounded-full border-[1.5px] border-current border-t-transparent" />
      ) : (
        icon && <Icon name={icon} className="h-3.5 w-3.5" />
      )}
      {children}
    </button>
  );
}

/* ---------------------------------------------------------------- forms -- */

export const inputClass =
  "w-full rounded-lg border border-paper-line bg-paper-raised px-3 py-2 text-sm text-ink transition-colors " +
  "placeholder:text-ink-faint hover:border-ink-faint/50 " +
  "focus:border-brand focus:outline-none focus:ring-[3px] focus:ring-brand/15 " +
  "disabled:cursor-not-allowed disabled:bg-paper disabled:text-ink-faint";

/**
 * For the textareas that hold JSON rather than prose.
 *
 * A sunken surface instead of a raised one, because this is a well you type
 * into rather than a field you fill, and `resize-y` so dragging it taller
 * cannot break the column it lives in.
 */
export const codeAreaClass =
  "w-full resize-y rounded-lg border border-paper-line bg-paper-sunken px-3.5 py-3 font-mono text-xs leading-[1.7] text-ink transition-colors " +
  "placeholder:text-ink-faint hover:border-ink-faint/40 " +
  "focus:border-brand focus:bg-paper-raised focus:outline-none focus:ring-[3px] focus:ring-brand/15 " +
  "disabled:cursor-not-allowed disabled:text-ink-faint";

export function Field({
  label,
  hint,
  children,
}: {
  label: string;
  hint?: string;
  children: ReactNode;
}) {
  return (
    <label className="block">
      <span className="mb-1.5 block text-xs font-medium text-ink-soft">{label}</span>
      {children}
      {hint && <span className="mt-1.5 block text-2xs text-ink-muted">{hint}</span>}
    </label>
  );
}

/* --------------------------------------------------------------- states -- */

/**
 * Loading shows the *shape* of what is arriving. A spinner in the middle of a
 * panel tells the operator nothing except that they should keep waiting;
 * placeholder rows tell them a table is coming and roughly how big it is.
 */
export function Skeleton({
  rows = 3,
  className = "",
}: {
  rows?: number;
  className?: string;
}) {
  return (
    <div className={`space-y-3 px-5 py-4 ${className}`} role="status" aria-label="Loading">
      {Array.from({ length: rows }).map((_, index) => (
        <div key={index} className="flex items-center gap-4">
          <div className="skeleton h-3 flex-1" style={{ maxWidth: `${70 - index * 8}%` }} />
          <div className="skeleton h-3 w-16" />
        </div>
      ))}
    </div>
  );
}

export function Loading({ label = "Loading" }: { label?: string }) {
  return (
    <div className="flex items-center gap-2 px-5 py-10 text-xs text-ink-muted">
      <span className="h-3 w-3 animate-spin rounded-full border-[1.5px] border-ink-faint border-t-transparent" />
      {label}…
    </div>
  );
}

/**
 * An empty state teaches the screen. "No data" is a dead end; naming the
 * action and what it needs is the difference between an operator who tries
 * something and one who closes the tab.
 */
export function Empty({
  title,
  hint,
  action,
}: {
  title: string;
  hint?: string;
  action?: ReactNode;
}) {
  return (
    <div className="flex flex-col items-center px-5 py-12 text-center">
      <div
        aria-hidden
        className="mb-3.5 flex h-9 w-9 items-center justify-center rounded-full bg-paper-sunken text-ink-faint ring-1 ring-inset ring-paper-line"
      >
        <Icon name="investigation" className="h-4 w-4" />
      </div>
      <p className="text-sm font-medium text-ink-soft">{title}</p>
      {hint && <p className="mt-1.5 max-w-measure text-xs leading-relaxed text-ink-muted">{hint}</p>}
      {action && <div className="mt-4">{action}</div>}
    </div>
  );
}

/**
 * The one way an error is shown.
 *
 * Two classes of failure, presented differently, because they ask different
 * things of the reader:
 *
 * - **The server answered and refused.** There is a correlation id, and it is
 *   always rendered: it is the only thing connecting what the operator saw to
 *   what the server logged, and asking someone to reproduce a failure they
 *   already hit is a poor use of their afternoon.
 * - **Nothing answered at all.** There is no correlation id — the request never
 *   reached a server to be logged — so quoting an error code helps nobody. What
 *   helps is saying that the service may still be coming up, and offering the
 *   retry, because this one is usually over in seconds.
 */
export function ErrorNote({
  error,
  onRetry,
  onDismiss,
}: {
  error: ApiError;
  /** For a view that can simply be fetched again. */
  onRetry?: () => void;
  /**
   * For a failed *action*. The recovery is to press the real button again, so
   * this only clears the panel — re-firing a POST on the operator's behalf is
   * how one click becomes two incidents.
   */
  onDismiss?: () => void;
}) {
  const unreachable = error.code === "network_error";

  return (
    <div
      className={`m-5 rounded-lg border px-4 py-3.5 ${
        unreachable
          ? "border-caution/25 bg-caution-wash"
          : "border-refutes/25 bg-refutes-wash"
      }`}
    >
      <div className="flex items-start gap-2.5">
        <Icon
          name={unreachable ? "refresh" : "incident"}
          className={`mt-px h-4 w-4 ${unreachable ? "text-caution" : "text-refutes"}`}
        />
        <div className="min-w-0 flex-1">
          <p
            className={`text-sm font-medium ${unreachable ? "text-caution" : "text-refutes"}`}
          >
            {error.message}
          </p>

          {unreachable ? (
            <p className="mt-1 max-w-measure text-xs leading-relaxed text-caution/80">
              Nothing answered at that address. This is usually a service that is
              still starting up — try again in a moment.
            </p>
          ) : (
            <p className="mt-1 break-anywhere font-mono text-2xs text-refutes/75">
              {error.code}
              {error.correlationId ? ` · ${error.correlationId}` : ""}
            </p>
          )}

          {(onRetry || onDismiss) && (
            <button
              onClick={onRetry ?? onDismiss}
              className={`-ml-2 mt-2 inline-flex items-center gap-1.5 rounded-md px-2 py-1 text-xs font-medium transition-colors ${
                unreachable
                  ? "text-caution hover:bg-caution/10"
                  : "text-refutes hover:bg-refutes/10"
              }`}
            >
              <Icon name={onRetry ? "refresh" : "cross"} className="h-3.5 w-3.5" />
              {onRetry ? "Try again" : "Dismiss"}
            </button>
          )}
        </div>
      </div>
    </div>
  );
}

/* --------------------------------------------------------------- tables -- */

export function Table({ head, children }: { head: string[]; children: ReactNode }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full border-collapse text-sm">
        <thead>
          <tr className="border-b border-paper-line text-left">
            {head.map((label, index) => (
              <th
                key={`${label}-${index}`}
                scope="col"
                className="whitespace-nowrap bg-paper-raised px-5 py-2.5 text-2xs font-semibold uppercase tracking-[0.06em] text-ink-faint"
              >
                {label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="divide-y divide-paper-line-soft">{children}</tbody>
      </table>
    </div>
  );
}

/** A row that reacts to the pointer, so a clickable row looks clickable. */
export function Tr({ children }: { children: ReactNode }) {
  return (
    <tr className="group transition-colors duration-150 hover:bg-paper/70">{children}</tr>
  );
}

export function Td({
  children,
  mono = false,
  className = "",
  colSpan,
}: {
  children: ReactNode;
  mono?: boolean;
  className?: string;
  colSpan?: number;
}) {
  return (
    <td
      colSpan={colSpan}
      className={`px-5 py-3 align-top ${mono ? "font-mono text-xs" : ""} ${className}`}
    >
      {children}
    </td>
  );
}

/* ------------------------------------------------------------- measures -- */

/**
 * A figure with its label beside it, not a big number in a box.
 *
 * The four-identical-cards-with-a-giant-number layout is the single most
 * recognisable dashboard template there is, and it wastes its best position on
 * a value that often needs no emphasis at all — "0 tokens" is not a headline.
 * These read as a row of readings on one instrument instead.
 */
export function Readout({
  label,
  value,
  hint,
  tone = "neutral",
}: {
  label: string;
  value: string;
  hint?: string;
  tone?: Tone;
}) {
  const accent: Record<Tone, string> = {
    neutral: "text-ink",
    brand: "text-brand-deep",
    supports: "text-supports",
    refutes: "text-refutes",
    caution: "text-caution",
  };
  return (
    <div className="px-5 py-3.5">
      <dt className="text-2xs font-medium uppercase tracking-[0.06em] text-ink-faint">
        {label}
      </dt>
      <dd className={`tnum mt-1 text-xl font-semibold tracking-[-0.02em] ${accent[tone]}`}>
        {value}
      </dd>
      {hint && <p className="mt-0.5 text-2xs text-ink-muted">{hint}</p>}
    </div>
  );
}

/** A row of readouts sharing one surface and one set of dividers. */
export function ReadoutRow({ children }: { children: ReactNode }) {
  return (
    <dl className="grid grid-cols-2 divide-paper-line-soft overflow-hidden rounded-card border border-paper-line bg-paper-raised sm:grid-cols-4 sm:divide-x [&>*:nth-child(-n+2)]:border-b [&>*:nth-child(-n+2)]:border-paper-line-soft sm:[&>*]:border-b-0">
      {children}
    </dl>
  );
}

/**
 * A labelled 0–1 bar.
 *
 * The value sits on the same baseline as the track rather than floating
 * centred above it, because a number that is not aligned to the thing it
 * measures reads as an unfinished widget.
 */
export function Meter({
  value,
  tone = "brand",
  label,
  caption,
}: {
  value: number;
  tone?: Tone;
  label?: string;
  caption?: string;
}) {
  const fill: Record<Tone, string> = {
    neutral: "bg-ink-faint",
    brand: "bg-brand",
    supports: "bg-supports",
    refutes: "bg-refutes",
    caution: "bg-caution",
  };
  const text: Record<Tone, string> = {
    neutral: "text-ink-soft",
    brand: "text-brand-deep",
    supports: "text-supports",
    refutes: "text-refutes",
    caution: "text-caution",
  };
  const clamped = Math.max(0, Math.min(1, value));
  return (
    <div>
      {(label || caption) && (
        <div className="mb-1.5 flex items-baseline justify-between gap-3">
          {label && (
            <span className={`tnum text-sm font-semibold tracking-[-0.01em] ${text[tone]}`}>
              {label}
            </span>
          )}
          {caption && <span className="text-2xs text-ink-muted">{caption}</span>}
        </div>
      )}
      <div
        className="h-1.5 w-full overflow-hidden rounded-full bg-paper-sunken ring-1 ring-inset ring-ink/[0.04]"
        role="meter"
        aria-valuenow={Math.round(clamped * 100)}
        aria-valuemin={0}
        aria-valuemax={100}
      >
        <div
          className={`h-full rounded-full transition-[width] duration-500 ease-out ${fill[tone]}`}
          style={{ width: `${clamped * 100}%` }}
        />
      </div>
    </div>
  );
}

/* --------------------------------------------------------- identifiers -- */

/**
 * An id is for copying, not reading.
 *
 * Every id in this product is a 26-character ULID. Printed in full it buries
 * the label next to it; printed truncated with no way to get the whole thing
 * it is useless when someone needs to paste it into a support thread.
 */
export function CopyId({ value, label }: { value: string; label?: string }) {
  const [copied, setCopied] = useState(false);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1400);
    } catch {
      /* Clipboard refused — the title attribute still carries the full id. */
    }
  };

  return (
    <button
      onClick={copy}
      title={value}
      aria-label={`Copy ${label ?? "identifier"} ${value}`}
      className="group inline-flex max-w-full items-center gap-1.5 rounded-md border border-transparent px-1.5 py-0.5 font-mono text-xs text-ink-muted transition-colors hover:border-paper-line hover:bg-paper-raised hover:text-ink-soft"
    >
      <span className="truncate">{value}</span>
      <Icon
        name={copied ? "check" : "copy"}
        className={`h-3 w-3 transition-colors ${
          copied ? "text-supports" : "text-ink-faint group-hover:text-ink-muted"
        }`}
      />
    </button>
  );
}

/* --------------------------------------------------------------- header -- */

export function PageHeader({
  title,
  hint,
  action,
  back,
  meta,
}: {
  title: string;
  hint?: string;
  action?: ReactNode;
  back?: ReactNode;
  meta?: ReactNode;
}) {
  return (
    <div className="animate-rise-in">
      {back && <div className="mb-3">{back}</div>}
      <div className="flex flex-wrap items-start justify-between gap-x-6 gap-y-3">
        <div className="min-w-0">
          <h1 className="text-2xl font-semibold tracking-[-0.021em] text-ink">{title}</h1>
          {hint && <p className="mt-1.5 max-w-measure text-base text-ink-muted">{hint}</p>}
          {meta && <div className="mt-2.5 flex flex-wrap items-center gap-2">{meta}</div>}
        </div>
        {action && <div className="shrink-0">{action}</div>}
      </div>
    </div>
  );
}

/** The standard way back up a hierarchy. */
export function BackLink({ children }: { children: ReactNode }) {
  return (
    <span className="inline-flex items-center gap-1.5 text-xs font-medium text-ink-muted transition-colors hover:text-brand-deep">
      <Icon name="arrow-left" className="h-3.5 w-3.5" />
      {children}
    </span>
  );
}
