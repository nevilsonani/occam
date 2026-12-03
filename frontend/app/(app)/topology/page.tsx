"use client";

/**
 * The service dependency graph.
 *
 * Direction is the thing operators get backwards, so the page says it in
 * three places: the hint, the column headers, and the arrow between them.
 * A failure propagates from callee to caller, which means the **callee** is
 * the suspect when the caller is in pain — and an inverted graph sends every
 * dependency investigation to exactly the wrong service.
 *
 * Saving replaces the whole graph rather than merging. A graph assembled from
 * partial updates drifts from reality, and a stale edge is worse than a
 * missing one.
 */

import { useMemo, useState } from "react";

import { useSession } from "@/components/session";
import {
  Button,
  Card,
  Empty,
  ErrorNote,
  Icon,
  Skeleton,
  PageHeader,
  Table,
  Td,
  codeAreaClass,
} from "@/components/ui";
import { api } from "@/lib/api";
import type { Readiness, TopologyResponse } from "@/lib/types";
import { useAction, useResource } from "@/lib/use-resource";

const EXAMPLE = `{
  "edge-gateway": ["checkout-svc", "catalog-svc"],
  "checkout-svc": ["payment-svc", "ledger-db"],
  "catalog-svc": ["search-svc"],
  "payment-svc": ["ledger-db"],
  "ledger-db": [],
  "search-svc": []
}`;

export default function TopologyPage() {
  const { can } = useSession();
  const [raw, setRaw] = useState(EXAMPLE);
  const [saved, setSaved] = useState<TopologyResponse | null>(null);
  const { busy, error, run, clearError: clearError } = useAction();

  // Readiness is unrelated to topology, but it is the cheapest way to confirm
  // the API is actually reachable before an operator pastes a graph into a
  // box and presses save.
  const readiness = useResource<Readiness>((signal) =>
    api.get<Readiness>("/ready", undefined, signal),
  );

  // Derived during render, not in an effect. The parse is a pure function of
  // the textarea, so computing it in an effect would mean rendering once with
  // stale results and again with fresh ones on every keystroke.
  const { parsed, parseError } = useMemo(() => {
    try {
      const value = JSON.parse(raw) as unknown;
      if (typeof value !== "object" || value === null || Array.isArray(value)) {
        throw new Error("Expected an object mapping each caller to its callees.");
      }
      const graph: Record<string, string[]> = {};
      for (const [caller, callees] of Object.entries(value)) {
        if (!Array.isArray(callees) || callees.some((item) => typeof item !== "string")) {
          throw new Error(`"${caller}" must map to an array of service names.`);
        }
        graph[caller] = callees as string[];
      }
      return { parsed: graph, parseError: null as string | null };
    } catch (caught) {
      return {
        parsed: null as Record<string, string[]> | null,
        parseError: caught instanceof Error ? caught.message : "Invalid JSON.",
      };
    }
  }, [raw]);

  const edges = parsed
    ? Object.entries(parsed).flatMap(([caller, callees]) =>
        callees.map((callee) => ({ caller, callee })),
      )
    : [];

  const services = parsed
    ? Array.from(
        new Set([...Object.keys(parsed), ...Object.values(parsed).flat()]),
      ).sort()
    : [];

  const save = () => {
    if (!parsed) return;
    void run("save", async () => {
      setSaved(
        await api.put<TopologyResponse>("/api/v1/telemetry/topology", {
          dependencies: parsed,
        }),
      );
    });
  };

  return (
    <div className="space-y-6">
      <PageHeader
        title="Topology"
        hint="Which service calls which. Triage widens from the services named on an incident to everything they depend on, so this graph decides what gets examined."
      />

      {readiness.error && <ErrorNote error={readiness.error} onRetry={readiness.reload} />}

      {/* The rule carried by structure rather than by a paragraph. Direction is
          the one thing that is easy to enter backwards and impossible to notice
          afterwards, so it is shown as the shape of the data itself. */}
      <div className="flex flex-col gap-4 rounded-card border border-paper-line bg-paper-raised px-5 py-4 sm:flex-row sm:items-center sm:gap-8">
        <div className="shrink-0">
          <p className="text-sm font-semibold text-ink">Direction matters</p>
          <p className="mt-1 max-w-measure text-xs leading-relaxed text-ink-muted">
            Entered backwards, every dependency investigation goes to the wrong place.
          </p>
        </div>
        <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-2 rounded-lg bg-paper-sunken px-3.5 py-2.5 font-mono text-xs ring-1 ring-inset ring-paper-line">
          <span className="whitespace-nowrap text-ink">&quot;checkout-svc&quot;</span>
          <span className="whitespace-nowrap text-2xs uppercase tracking-[0.06em] text-ink-faint">
            calls
          </span>
          <Icon name="arrow-right" className="h-3.5 w-3.5 text-ink-faint" />
          <span className="whitespace-nowrap text-ink">[&quot;ledger-db&quot;]</span>
          <span className="flex items-center gap-1.5 whitespace-nowrap font-sans text-2xs text-ink-muted">
            <span className="hidden h-3.5 w-px bg-paper-line sm:block" />
            failure flows
            <span className="font-mono">ledger-db</span>
            <Icon name="arrow-right" className="h-3 w-3" />
            <span className="font-mono">checkout-svc</span>
          </span>
        </div>
      </div>

      {/* items-start: each card sizes to its own content. Equal-height columns
          leave a void under whichever list is shorter. */}
      <div className="grid items-start gap-6 lg:grid-cols-2">
        <Card
          title="Graph"
          hint="Replaces the stored graph entirely — partial updates drift from reality."
          action={
            can("topology:write") && (
              <Button onClick={save} busy={busy === "save"} disabled={!parsed}>
                Save graph
              </Button>
            )
          }
        >
          {error && <ErrorNote error={error} onDismiss={clearError} />}
          <div className="space-y-3 px-5 py-4">
            <textarea
              className={`${codeAreaClass} min-h-[280px]`}
              value={raw}
              onChange={(event) => setRaw(event.target.value)}
              spellCheck={false}
            />
            {parseError ? (
              <p className="text-xs text-refutes">{parseError}</p>
            ) : (
              <p className="text-xs text-ink-muted">
                {services.length} service(s), {edges.length} edge(s).
              </p>
            )}
            {saved && (
              <p className="text-xs text-supports">
                Saved: {saved.services} service(s), {saved.edges} edge(s).
              </p>
            )}
            {!can("topology:write") && (
              <p className="text-xs text-ink-muted">
                Your role cannot edit the topology — this is a preview only.
              </p>
            )}
          </div>
        </Card>

        <Card title="Edges" hint="caller → callee">
          {edges.length === 0 ? (
            <Empty
              title="No edges"
              hint={parseError ? "Fix the JSON to see the parsed graph." : undefined}
            />
          ) : (
            <Table head={["Caller (in pain)", "", "Callee (suspect)"]}>
              {edges.map(({ caller, callee }) => (
                <tr key={`${caller}->${callee}`} className="hover:bg-paper/60">
                  <Td mono className="text-xs">
                    {caller}
                  </Td>
                  <Td className="w-8 text-center">
                    <Icon name="arrow-right" className="mx-auto h-3.5 w-3.5 text-ink-faint" />
                  </Td>
                  <Td mono className="text-xs">
                    {callee}
                  </Td>
                </tr>
              ))}
            </Table>
          )}
        </Card>
      </div>

      <Card title="Services" hint="Every name mentioned, as a caller or a callee.">
        {readiness.initial ? (
          <Skeleton rows={4} />
        ) : services.length === 0 ? (
          <Empty title="No services" />
        ) : (
          <div className="flex flex-wrap gap-2 px-5 py-4">
            {services.map((name) => {
              const callees = parsed?.[name] ?? [];
              return (
                <span
                  key={name}
                  title={
                    callees.length ? `depends on ${callees.join(", ")}` : "depends on nothing"
                  }
                  className={`rounded-lg px-2.5 py-1 font-mono text-xs ${
                    callees.length === 0
                      ? // Leaves are where failures usually originate, so they
                        // are visually distinct.
                        "bg-caution-wash text-caution"
                      : "bg-paper text-ink-soft"
                  }`}
                >
                  {name}
                </span>
              );
            })}
          </div>
        )}
        <p className="border-t border-paper-line px-5 py-3 text-2xs text-ink-muted">
          Amber services call nothing — they are leaves, and a failure that starts
          anywhere usually starts at one. Services are also discovered automatically
          from ingested telemetry, so a name you never declared can still appear in an
          investigation.
        </p>
      </Card>
    </div>
  );
}
