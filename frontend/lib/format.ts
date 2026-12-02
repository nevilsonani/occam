/**
 * Display formatting.
 *
 * Everything here is presentation-only. No value is reshaped on the way in —
 * the server's field names and units are the contract, and a client that
 * quietly converts one is a client that eventually disagrees with the API
 * about what a number means.
 */

/** A fraction in [0, 1] as a percentage. Confidence, accuracy, error rates. */
export function percent(value: number, digits = 0): string {
  if (!Number.isFinite(value)) return "—";
  return `${(value * 100).toFixed(digits)}%`;
}

export function dateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const moment = new Date(iso);
  if (Number.isNaN(moment.getTime())) return "—";
  return moment.toLocaleString(undefined, {
    day: "2-digit",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function timeOnly(iso: string | null | undefined): string {
  if (!iso) return "—";
  const moment = new Date(iso);
  if (Number.isNaN(moment.getTime())) return "—";
  return moment.toLocaleTimeString(undefined, {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

/** A window as a human-readable span, with its duration. */
export function windowRange(start: string, end: string): string {
  const from = new Date(start);
  const to = new Date(end);
  if (Number.isNaN(from.getTime()) || Number.isNaN(to.getTime())) return "—";
  const minutes = Math.round((to.getTime() - from.getTime()) / 60000);
  return `${dateTime(start)} → ${timeOnly(end)} (${minutes} min)`;
}

export function duration(ms: number): string {
  if (!Number.isFinite(ms)) return "—";
  if (ms < 1000) return `${Math.round(ms)}ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)}s`;
  return `${Math.round(ms / 60_000)}m`;
}

/** `bad_deploy` → `Bad deploy`. Enum values are snake_case on the wire. */
export function humanise(value: string | null | undefined): string {
  if (!value) return "—";
  const spaced = value.replace(/_/g, " ");
  return spaced.charAt(0).toUpperCase() + spaced.slice(1);
}

export function shortId(value: string | null | undefined, keep = 12): string {
  if (!value) return "—";
  return value.length <= keep ? value : `${value.slice(0, keep)}…`;
}

/**
 * Render a tool call the way the API's `citation` field does, for the places
 * that only have the raw arguments.
 */
export function renderCall(tool: string, args: Record<string, unknown>): string {
  const rendered = Object.entries(args)
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([key, value]) => `${key}=${JSON.stringify(value)}`)
    .join(", ");
  return `${tool}(${rendered})`;
}

export type Tone = "neutral" | "brand" | "supports" | "refutes" | "caution";

/** Verdicts carry meaning, so the colour is chosen from the value, not ad hoc. */
export function verdictTone(verdict: string | null): Tone {
  switch (verdict) {
    case "explained":
      return "supports";
    case "inconclusive":
      return "caution";
    case "no_signal":
      return "neutral";
    case "aborted":
      return "refutes";
    default:
      return "neutral";
  }
}

export function polarityTone(polarity: string): Tone {
  if (polarity === "supports") return "supports";
  if (polarity === "refutes") return "refutes";
  return "neutral";
}

export function statusTone(status: string): Tone {
  switch (status) {
    case "supported":
      return "supports";
    case "refuted":
      return "refutes";
    case "inconclusive":
      return "caution";
    case "resolved":
      return "supports";
    case "open":
      return "caution";
    default:
      return "neutral";
  }
}

/**
 * Confidence as a tone. The thresholds match the server's reporting floor
 * (0.35) and its "supported" threshold (0.6), so the colour on screen agrees
 * with the decision the backend actually made.
 */
export function confidenceTone(confidence: number): Tone {
  if (confidence >= 0.6) return "supports";
  if (confidence >= 0.35) return "caution";
  return "neutral";
}

export const SEVERITY_ORDER = ["TRACE", "DEBUG", "INFO", "WARN", "ERROR", "FATAL"] as const;

export function severityTone(severity: string): Tone {
  if (severity === "ERROR" || severity === "FATAL") return "refutes";
  if (severity === "WARN") return "caution";
  return "neutral";
}
