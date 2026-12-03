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
import {
  Card,
  Empty,
  ErrorNote,
  Icon,
  PageHeader,
  Pill,
  Readout,
  ReadoutRow,
  Skeleton,
  Table,
  Td,
  Tr,
} from "@/components/ui";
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

      <ReadoutRow>
        <Readout
          label="Open incidents"
          value={String(open)}
          tone={open > 0 ? "caution" : "neutral"}
          hint={open === 0 ? "nothing waiting" : "awaiting resolution"}
        />
        <Readout
          label="Investigations"
          value={String(investigations.data?.count ?? 0)}
          hint="runs on record"
        />
        <Readout
          label="Explained"
          value={String(explained)}
          tone={explained > 0 ? "supports" : "neutral"}
          hint="named a cause"
        />
        <Readout
          label="Declined"
          value={String(declined)}
          hint="inconclusive or no signal"
        />
      </ReadoutRow>

      <SystemState state={readiness} />

      {can("incidents:read") && (
        <Card
          title="Recent incidents"
          action={
            <Link
              href="/incidents"
              className="inline-flex items-center gap-1 text-xs font-medium text-brand-deep transition-colors hover:text-brand"
            >
              View all
              <Icon name="arrow-right" className="h-3.5 w-3.5" />
            </Link>
          }
        >
          {incidents.initial ? (
            <Skeleton rows={3} />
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
                <Tr key={incident.incident_id}>
                  <Td>
                    <Link
                      href={`/incidents/${incident.incident_id}`}
                      className="font-medium text-ink transition-colors group-hover:text-brand-deep"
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
                    {incident.affected_services.length ? (
                      <span className="font-mono text-ink-soft">
                        {incident.affected_services.join(", ")}
                      </span>
                    ) : (
                      <span className="text-ink-faint">—</span>
                    )}
                  </Td>
                  <Td>
                    <Pill tone={statusTone(incident.status)}>{humanise(incident.status)}</Pill>
                  </Td>
                  <Td className="whitespace-nowrap text-xs text-ink-muted">
                    {dateTime(incident.opened_at)}
                  </Td>
                </Tr>
              ))}
            </Table>
          )}
        </Card>
      )}

      {can("investigations:read") && runs.length > 0 && (
        <Card title="Latest investigations">
          <Table head={["Verdict", "Engine", "Steps", "Why it stopped", "Finished"]}>
            {runs.slice(0, 6).map((run) => (
              <Tr key={run.investigation_id}>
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
              </Tr>
            ))}
          </Table>
        </Card>
      )}
    </div>
  );
}

/**
 * System state.
 *
 * The honest version of this panel leads with its conclusion. Four cells
 * reading `ok / ok / deterministic / deterministic` is a debug dump: it makes
 * the operator diff two values to find the one thing that matters, which is
 * whether the engine that was *configured* is the engine that actually
 * *answers*. So that comparison is made here and stated, and the raw readings
 * sit underneath for when someone needs them.
 */
function SystemState({
  state,
}: {
  state: ReturnType<typeof useResource<Readiness>>;
}) {
  if (state.initial) {
    return (
      <Card title="System state">
        <Skeleton rows={2} />
      </Card>
    );
  }
  if (state.error) {
    return (
      <Card title="System state">
        <ErrorNote error={state.error} onRetry={state.reload} />
      </Card>
    );
  }
  if (!state.data) return null;

  const { status, database, reasoning_engine, engines_available, configuration_problems } =
    state.data;

  const answering = engines_available.includes(reasoning_engine);
  const healthy = status === "ok" && database === "ok" && answering;
  const problems = configuration_problems.length;

  const headline = !answering
    ? `Configured for ${reasoning_engine}, but it is not answering`
    : database !== "ok"
      ? "The database is not answering"
      : problems > 0
        ? `Answering on ${reasoning_engine}, with ${problems} configuration problem${problems === 1 ? "" : "s"}`
        : `Healthy, answering on ${reasoning_engine}`;

  const tone = !answering || database !== "ok" ? "refutes" : problems > 0 ? "caution" : "supports";

  return (
    <Card title="System state" hint="Which engines actually answer, not which are configured.">
      <div className="flex items-center gap-3 border-b border-paper-line-soft px-5 py-3.5">
        <span
          aria-hidden
          className={`flex h-6 w-6 items-center justify-center rounded-full ${
            healthy && problems === 0
              ? "bg-supports-wash text-supports"
              : tone === "caution"
                ? "bg-caution-wash text-caution"
                : "bg-refutes-wash text-refutes"
          }`}
        >
          <Icon
            name={healthy && problems === 0 ? "check" : "incident"}
            className="h-3.5 w-3.5"
          />
        </span>
        <p className="text-sm font-medium text-ink">{headline}</p>
      </div>

      <dl className="grid gap-x-8 gap-y-3.5 px-5 py-4 sm:grid-cols-2 lg:grid-cols-4">
        <Detail label="Status">
          <Pill tone={status === "ok" ? "supports" : "caution"}>{status}</Pill>
        </Detail>
        <Detail label="Database">
          <Pill tone={database === "ok" ? "supports" : "refutes"}>{database}</Pill>
        </Detail>
        <Detail label="Configured engine">
          <span className="font-mono text-xs text-ink-soft">{reasoning_engine}</span>
        </Detail>
        <Detail label="Engines reachable">
          <span className="font-mono text-xs text-ink-soft">
            {engines_available.join(", ") || <span className="text-refutes">none</span>}
          </span>
        </Detail>
      </dl>

      {problems > 0 && (
        <ul className="space-y-1.5 border-t border-paper-line-soft bg-caution-wash/40 px-5 py-3.5">
          {configuration_problems.map((problem) => (
            <li key={problem} className="flex items-start gap-2 text-xs text-caution">
              <Icon name="incident" className="mt-px h-3.5 w-3.5" />
              {problem}
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

function Detail({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div>
      <dt className="text-2xs font-medium uppercase tracking-[0.06em] text-ink-faint">
        {label}
      </dt>
      <dd className="mt-1.5">{children}</dd>
    </div>
  );
}
