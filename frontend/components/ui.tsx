"use client";

/**
 * The console's primitives.
 *
 * Small and unabstracted on purpose. A component library would be more code
 * than the eight screens that use it, and the thing that actually matters for
 * readability here is that a *tone* means the same thing everywhere — a green
 * pill is always "this supports the conclusion", never "this is enabled".
 */

import type { ReactNode } from "react";

import type { Tone } from "@/lib/format";
import type { ApiError } from "@/lib/api";

const TONE_CLASSES: Record<Tone, string> = {
  neutral: "bg-paper-line/70 text-ink-soft",
  brand: "bg-brand-wash text-brand-deep",
  supports: "bg-supports-wash text-supports",
  refutes: "bg-refutes-wash text-refutes",
  caution: "bg-caution-wash text-caution",
};

export function Pill({
  children,
  tone = "neutral",
  title,
}: {
  children: ReactNode;
  tone?: Tone;
  title?: string;
}) {
  return (
    <span
      title={title}
      className={`inline-flex items-center rounded-full px-2.5 py-0.5 text-[11px] font-medium ${TONE_CLASSES[tone]}`}
    >
      {children}
    </span>
  );
}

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
      className={`rounded-xl border border-paper-line bg-white shadow-[0_1px_2px_rgba(17,22,29,0.04)] ${className}`}
    >
      {(title || action) && (
        <header className="flex items-start justify-between gap-4 border-b border-paper-line px-5 py-3.5">
          <div>
            {title && <h2 className="text-sm font-semibold text-ink">{title}</h2>}
            {hint && <p className="mt-0.5 text-xs text-ink-muted">{hint}</p>}
          </div>
          {action}
        </header>
      )}
      {children}
    </section>
  );
}

export function Button({
  children,
  onClick,
  type = "button",
  variant = "primary",
  disabled = false,
  busy = false,
  className = "",
}: {
  children: ReactNode;
  onClick?: () => void;
  type?: "button" | "submit";
  variant?: "primary" | "secondary" | "ghost" | "danger";
  disabled?: boolean;
  busy?: boolean;
  className?: string;
}) {
  const variants = {
    primary: "bg-brand text-white hover:bg-brand-deep disabled:bg-brand/40",
    secondary:
      "border border-paper-line bg-white text-ink hover:bg-paper disabled:text-ink-muted",
    ghost: "text-brand hover:bg-brand-wash disabled:text-ink-muted",
    danger: "border border-refutes/30 bg-white text-refutes hover:bg-refutes-wash",
  };
  return (
    <button
      type={type}
      onClick={onClick}
      // `busy` disables too: a second click on an in-flight action is the
      // easiest way to open two incidents by accident.
      disabled={disabled || busy}
      className={`inline-flex items-center justify-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium transition disabled:cursor-not-allowed ${variants[variant]} ${className}`}
    >
      {busy && (
        <span className="h-3 w-3 animate-spin rounded-full border-[1.5px] border-current border-t-transparent" />
      )}
      {children}
    </button>
  );
}

export const inputClass =
  "w-full rounded-lg border border-paper-line bg-white px-3 py-2 text-sm text-ink " +
  "placeholder:text-ink-muted focus:border-brand focus:outline-none focus:ring-2 focus:ring-brand/15";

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
      <span className="mb-1 block text-xs font-medium text-ink-soft">{label}</span>
      {children}
      {hint && <span className="mt-1 block text-[11px] text-ink-muted">{hint}</span>}
    </label>
  );
}

export function Loading({ label = "Loading" }: { label?: string }) {
  return (
    <div className="flex items-center gap-2 px-5 py-10 text-xs text-ink-muted">
      <span className="h-3 w-3 animate-spin rounded-full border-[1.5px] border-ink-muted border-t-transparent" />
      {label}…
    </div>
  );
}

export function Empty({ title, hint }: { title: string; hint?: string }) {
  return (
    <div className="px-5 py-10 text-center">
      <p className="text-sm font-medium text-ink-soft">{title}</p>
      {hint && <p className="mx-auto mt-1 max-w-md text-xs text-ink-muted">{hint}</p>}
    </div>
  );
}

/**
 * The one way an error is shown.
 *
 * The correlation id is always rendered: it is the only thing that connects
 * what the operator saw to what the server logged, and asking someone to
 * reproduce a failure they already hit is a poor use of their afternoon.
 */
export function ErrorNote({
  error,
  onRetry,
}: {
  error: ApiError;
  onRetry?: () => void;
}) {
  return (
    <div className="m-5 rounded-lg border border-refutes/25 bg-refutes-wash px-4 py-3">
      <p className="text-sm font-medium text-refutes">{error.message}</p>
      <p className="mt-1 font-mono text-[11px] text-refutes/80">
        {error.code}
        {error.correlationId ? ` · ${error.correlationId}` : ""}
      </p>
      {onRetry && (
        <button
          onClick={onRetry}
          className="mt-2 text-xs font-medium text-refutes underline underline-offset-2"
        >
          Try again
        </button>
      )}
    </div>
  );
}

export function Table({ head, children }: { head: string[]; children: ReactNode }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full border-collapse text-sm">
        <thead>
          <tr className="border-b border-paper-line text-left">
            {head.map((label, index) => (
              <th
                key={`${label}-${index}`}
                className="whitespace-nowrap px-5 py-2.5 text-[11px] font-semibold uppercase tracking-wide text-ink-muted"
              >
                {label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="divide-y divide-paper-line">{children}</tbody>
      </table>
    </div>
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

export function Stat({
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
    <div className="rounded-xl border border-paper-line bg-white px-5 py-4">
      <p className="text-[11px] font-semibold uppercase tracking-wide text-ink-muted">
        {label}
      </p>
      <p className={`mt-1.5 font-mono text-2xl ${accent[tone]}`}>{value}</p>
      {hint && <p className="mt-0.5 text-xs text-ink-muted">{hint}</p>}
    </div>
  );
}

/** A labelled 0–1 bar. Used for confidence and for evaluation metrics. */
export function Meter({ value, tone = "brand" }: { value: number; tone?: Tone }) {
  const fill: Record<Tone, string> = {
    neutral: "bg-ink-muted",
    brand: "bg-brand",
    supports: "bg-supports",
    refutes: "bg-refutes",
    caution: "bg-caution",
  };
  const clamped = Math.max(0, Math.min(1, value));
  return (
    <div className="h-1.5 w-full overflow-hidden rounded-full bg-paper-line">
      <div
        className={`h-full rounded-full ${fill[tone]}`}
        style={{ width: `${clamped * 100}%` }}
      />
    </div>
  );
}

export function PageHeader({
  title,
  hint,
  action,
}: {
  title: string;
  hint?: string;
  action?: ReactNode;
}) {
  return (
    <div className="flex flex-wrap items-end justify-between gap-4">
      <div>
        <h1 className="text-xl font-semibold tracking-tight text-ink">{title}</h1>
        {hint && <p className="mt-1 max-w-2xl text-sm text-ink-muted">{hint}</p>}
      </div>
      {action}
    </div>
  );
}
