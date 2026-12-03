"use client";

/**
 * Telemetry: search what has been ingested, and ingest more.
 *
 * The search panel is also how an operator sanity-checks an investigation —
 * when a finding cites "a novel error pattern", this is where you go to read
 * the actual lines behind it.
 */

import { useState } from "react";

import { useSession } from "@/components/session";
import {
  Button,
  Card,
  Empty,
  ErrorNote,
  Field,
  Skeleton,
  PageHeader,
  Pill,
  Table,
  Td,
  codeAreaClass,
  inputClass,
} from "@/components/ui";
import { api } from "@/lib/api";
import { SEVERITY_ORDER, dateTime, severityTone, shortId } from "@/lib/format";
import type { IngestResponse, LogSearchResponse } from "@/lib/types";
import { useAction, useResource } from "@/lib/use-resource";

function toLocalInput(date: Date): string {
  const offset = date.getTimezoneOffset() * 60_000;
  return new Date(date.getTime() - offset).toISOString().slice(0, 16);
}

export default function TelemetryPage() {
  const { can } = useSession();
  const now = new Date();

  const [start, setStart] = useState(toLocalInput(new Date(now.getTime() - 60 * 60_000)));
  const [end, setEnd] = useState(toLocalInput(now));
  const [service, setService] = useState("");
  const [query, setQuery] = useState("");
  const [severity, setSeverity] = useState("");
  const [applied, setApplied] = useState(0);

  const results = useResource<LogSearchResponse>(
    (signal) =>
      api.get<LogSearchResponse>(
        "/api/v1/telemetry/search",
        {
          window_start: new Date(start).toISOString(),
          window_end: new Date(end).toISOString(),
          service: service || undefined,
          query: query || undefined,
          min_severity: severity || undefined,
          limit: 50,
        },
        signal,
      ),
    // Keyed on an explicit counter so typing does not fire a query per
    // keystroke -- the search runs when the operator says so.
    [applied],
  );

  const hits = results.data?.events ?? [];

  return (
    <div className="space-y-6">
      <PageHeader
        title="Telemetry"
        hint="Search ingested log lines, and push more in. Lines are mined into templates on the way in."
      />

      <Card title="Search">
        <form
          onSubmit={(event) => {
            event.preventDefault();
            setApplied((value) => value + 1);
          }}
          className="grid gap-3 px-5 py-4 sm:grid-cols-2 lg:grid-cols-4"
        >
          <Field label="From">
            <input
              className={inputClass}
              type="datetime-local"
              value={start}
              onChange={(event) => setStart(event.target.value)}
              required
            />
          </Field>
          <Field label="To">
            <input
              className={inputClass}
              type="datetime-local"
              value={end}
              onChange={(event) => setEnd(event.target.value)}
              required
            />
          </Field>
          <Field label="Service">
            <input
              className={inputClass}
              value={service}
              onChange={(event) => setService(event.target.value)}
              placeholder="any"
            />
          </Field>
          <Field label="Minimum severity">
            <select
              className={inputClass}
              value={severity}
              onChange={(event) => setSeverity(event.target.value)}
            >
              <option value="">any</option>
              {SEVERITY_ORDER.map((value) => (
                <option key={value} value={value}>
                  {value}
                </option>
              ))}
            </select>
          </Field>

          <div className="sm:col-span-2 lg:col-span-3">
            <Field label="Message contains">
              <input
                className={inputClass}
                value={query}
                onChange={(event) => setQuery(event.target.value)}
                placeholder="ConnectionPoolTimeout"
              />
            </Field>
          </div>
          <div className="flex items-end">
            <Button type="submit" className="w-full py-2" busy={results.loading}>
              Search
            </Button>
          </div>
        </form>
      </Card>

      <Card
        title="Matches"
        hint={
          results.data
            ? `${results.data.total} matched, showing ${results.data.returned}`
            : undefined
        }
      >
        {results.initial ? (
          <Skeleton rows={5} />
        ) : results.error ? (
          <ErrorNote error={results.error} onRetry={results.reload} />
        ) : hits.length === 0 ? (
          <Empty
            title="Nothing matched"
            hint="Widen the window, or check that telemetry has been ingested for this workspace."
          />
        ) : (
          <Table head={["Time", "Service", "Severity", "Message", "Template"]}>
            {hits.map((hit, index) => (
              <tr key={`${hit.timestamp}-${index}`} className="hover:bg-paper/60">
                <Td mono className="whitespace-nowrap text-xs text-ink-muted">
                  {dateTime(hit.timestamp)}
                </Td>
                <Td mono className="whitespace-nowrap text-xs">
                  {hit.service}
                </Td>
                <Td>
                  <Pill tone={severityTone(hit.severity)}>{hit.severity}</Pill>
                </Td>
                <Td className="max-w-xl break-anywhere font-mono text-xs text-ink-soft">
                  {hit.message}
                </Td>
                <Td mono className="whitespace-nowrap text-xs text-ink-muted">
                  {shortId(hit.template_id, 8)}
                </Td>
              </tr>
            ))}
          </Table>
        )}
      </Card>

      {can("telemetry:ingest") && <IngestPanel onDone={() => setApplied((v) => v + 1)} />}
    </div>
  );
}

const SAMPLE = `[
  {
    "service": "checkout-svc",
    "timestamp": "${new Date().toISOString()}",
    "severity": "ERROR",
    "message": "ConnectionPoolTimeout: no connection available after 5000ms"
  }
]`;

function IngestPanel({ onDone }: { onDone: () => void }) {
  const [raw, setRaw] = useState(SAMPLE);
  const [result, setResult] = useState<IngestResponse | null>(null);
  const [parseError, setParseError] = useState<string | null>(null);
  const { busy, error, run, clearError: clearError } = useAction();

  const submit = (event: React.FormEvent) => {
    event.preventDefault();
    setParseError(null);

    let lines: unknown;
    try {
      lines = JSON.parse(raw);
    } catch (caught) {
      // Parsed here rather than sent: a JSON syntax error is the operator's
      // typo, and telling them that is more useful than a 422 from the server.
      setParseError(caught instanceof Error ? caught.message : "Invalid JSON.");
      return;
    }
    if (!Array.isArray(lines)) {
      setParseError("Expected an array of log lines.");
      return;
    }

    void run("ingest", async () => {
      setResult(await api.post<IngestResponse>("/api/v1/telemetry/logs", { lines }));
    }, onDone);
  };

  return (
    <Card
      title="Ingest log lines"
      hint="An array of {service, timestamp, severity, message}. Up to 5,000 per batch."
    >
      {error && <ErrorNote error={error} onDismiss={clearError} />}
      <form onSubmit={submit} className="space-y-3 px-5 py-4">
        <textarea
          className={`${codeAreaClass} min-h-[160px]`}
          value={raw}
          onChange={(event) => setRaw(event.target.value)}
          spellCheck={false}
        />
        {parseError && <p className="text-xs text-refutes">{parseError}</p>}

        <div className="flex items-center gap-3">
          <Button type="submit" busy={busy === "ingest"}>
            Ingest
          </Button>
          {result && (
            <p className="text-xs text-ink-muted">
              <span className="text-supports">{result.accepted} accepted</span>
              {result.rejected > 0 && (
                <span className="text-refutes"> · {result.rejected} rejected</span>
              )}
              {result.new_templates > 0 && (
                <span> · {result.new_templates} new template(s)</span>
              )}
              {result.notes.map((note) => (
                <span key={note} className="text-caution"> · {note}</span>
              ))}
            </p>
          )}
        </div>
      </form>
    </Card>
  );
}
