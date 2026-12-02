"use client";

/**
 * Overview.
 *
 * Answers the two questions an operator opens the console with: what is open
 * right now, and is the system itself healthy enough to be trusted. The second
 * is not decoration — a deployment that silently fell back to the baseline
 * engine should say so before anyone acts on its conclusions.
 */

import Link from "next/link";

import { useSession } from "@/components/session";
import { Card, Empty, ErrorNote, Loading, PageHeader, Pill, Stat, Table, Td } from "@/components/ui";
import { api } from "@/lib/api";
import { dateTime, humanise, statusTone, verdictTone, windowRange } from "@/lib/format";
import type { Incident, Investigation, Page as PageType, Readiness } from "@/lib/types";
import { useResource } from "@/lib/use-resource";

export default function OverviewPage() {
  const { user, can } = useSession();

  const incidents = useResource<PageType<Incident>>((signal) =>
    api.get<PageType<Incident>>("/api/v1/incidents", { limit: 8 }, signal),
  );
  const investigations = useResource<PageType<Investigation>>((signal) =>
    api.get<PageType<Investigation>>("/api/v1/investigations", { limit: 50 }, signal),
  );
  const readiness = useResource<Readiness>((signal) =>
    api.get<Readiness>("/ready", undefined, signal),
  );

  const incidentItems = incidents.data?.items ?? [];
  const runs = investigations.data?.items ?? [];

  const open = incidentItems.filter((incident) => incident.status === "open").length;
  const explained = runs.filter((run) => run.verdict === "explained").length;
  const declined = runs.filter(
    (run) => run.verdict === "inconclusive" || run.verdict === "no_signal",
  ).length;

  return (
    <div className="space-y-6">
      <PageHeader
        title={`Good to see you, ${user?.name?.split(" ")[0] ?? "there"}`}
        hint="What is open, and whether the system is in a state you can trust."
      />

      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <Stat
          label="Open incidents"
          value={String(open)}
          tone={open > 0 ? "caution" : "neutral"}
          hint={open === 0 ? "nothing waiting" : "awaiting resolution"}
        />
        <Stat label="Investigations" value={String(investigations.data?.count ?? 0)} />
        <Stat
          label="Explained"
          value={String(explained)}
          tone="supports"
          hint="named a cause"
        />
        <Stat
          label="Declined"
          value={String(declined)}
          hint="inconclusive or no signal"
        />
      </div>

      <Card
        title="System state"
        hint="Which engines actually answer, not which are configured."
      >
        {readiness.initial ? (
          <Loading />
        ) : readiness.error ? (
          <ErrorNote error={readiness.error} onRetry={readiness.reload} />
        ) : readiness.data ? (
          <div className="grid gap-x-8 gap-y-3 px-5 py-4 sm:grid-cols-2 lg:grid-cols-4">
            <Detail label="Status">
              <Pill tone={readiness.data.status === "ok" ? "supports" : "caution"}>
                {readiness.data.status}
              </Pill>
            </Detail>
            <Detail label="Database">
              <Pill tone={readiness.data.database === "ok" ? "supports" : "refutes"}>
                {readiness.data.database}
              </Pill>
            </Detail>
            <Detail label="Configured engine">
              <span className="font-mono text-xs text-ink-soft">
                {readiness.data.reasoning_engine}
              </span>
            </Detail>
            <Detail label="Engines reachable">
              <span className="font-mono text-xs text-ink-soft">
                {readiness.data.engines_available.join(", ") || "none"}
              </span>
            </Detail>

            {readiness.data.configuration_problems.length > 0 && (
              <div className="sm:col-span-2 lg:col-span-4">
                <ul className="mt-1 space-y-1">
                  {readiness.data.configuration_problems.map((problem) => (
                    <li key={problem} className="text-xs text-caution">
                      · {problem}
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        ) : null}
      </Card>

      {can("incidents:read") && (
        <Card
          title="Recent incidents"
          action={
            <Link href="/incidents" className="text-xs font-medium text-brand">
              View all →
            </Link>
          }
        >
          {incidents.initial ? (
            <Loading />
          ) : incidents.error ? (
            <ErrorNote error={incidents.error} onRetry={incidents.reload} />
          ) : incidentItems.length === 0 ? (
            <Empty
              title="No incidents yet"
              hint="Incidents you open appear here. Start one from the Incidents page with the time window and the services that are in trouble."
            />
          ) : (
            <Table head={["Incident", "Window", "Services", "Status", "Opened"]}>
              {incidentItems.map((incident) => (
                <tr key={incident.incident_id} className="hover:bg-paper/60">
                  <Td>
                    <Link
                      href={`/incidents/${incident.incident_id}`}
                      className="font-medium text-brand hover:text-brand-deep"
                    >
                      {incident.title}
                    </Link>
                    <p className="mt-0.5 line-clamp-1 text-xs text-ink-muted">
                      {incident.symptom}
                    </p>
                  </Td>
                  <Td className="whitespace-nowrap text-xs text-ink-muted">
                    {windowRange(incident.window_start, incident.window_end)}
                  </Td>
                  <Td className="text-xs">
                    {incident.affected_services.length
                      ? incident.affected_services.join(", ")
                      : "—"}
                  </Td>
                  <Td>
                    <Pill tone={statusTone(incident.status)}>{humanise(incident.status)}</Pill>
                  </Td>
                  <Td className="whitespace-nowrap text-xs text-ink-muted">
                    {dateTime(incident.opened_at)}
                  </Td>
                </tr>
              ))}
            </Table>
          )}
        </Card>
      )}

      {can("investigations:read") && runs.length > 0 && (
        <Card title="Latest investigations">
          <Table head={["Verdict", "Engine", "Steps", "Why it stopped", "Finished"]}>
            {runs.slice(0, 6).map((run) => (
              <tr key={run.investigation_id} className="hover:bg-paper/60">
                <Td>
                  <Link href={`/investigations/${run.investigation_id}`}>
                    <Pill tone={verdictTone(run.verdict)}>
                      {humanise(run.verdict ?? "unknown")}
                    </Pill>
                  </Link>
                </Td>
                <Td mono className="text-xs text-ink-muted">
                  {run.engine_used}
                </Td>
                <Td mono className="text-xs text-ink-muted">
                  {run.budget?.steps_used ?? 0}/{run.budget?.steps_max ?? 0}
                </Td>
                <Td className="max-w-md text-xs text-ink-muted">
                  {run.stopped_because || "—"}
                </Td>
                <Td className="whitespace-nowrap text-xs text-ink-muted">
                  {dateTime(run.finished_at)}
                </Td>
              </tr>
            ))}
          </Table>
        </Card>
      )}
    </div>
  );
}

function Detail({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div>
      <p className="text-[11px] font-semibold uppercase tracking-wide text-ink-muted">
        {label}
      </p>
      <div className="mt-1">{children}</div>
    </div>
  );
}
