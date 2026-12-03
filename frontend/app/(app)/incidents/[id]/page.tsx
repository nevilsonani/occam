"use client";

/**
 * One incident, and what the investigation concluded about it.
 *
 * The confirm panel is the quietly important part: it records what a human
 * decided the cause actually was. Every quality figure the project publishes
 * comes from synthetic cases; this is the only real-world ground truth a
 * deployment ever collects.
 */

import { use, useState } from "react";
import Link from "next/link";

import { useSession } from "@/components/session";
import {
  BudgetStrip,
  Findings,
  HypothesisCard,
  InvestigationMeta,
  Trajectory,
  VerdictBanner,
  VerifyPanel,
} from "@/components/investigation";
import {
  BackLink,
  Button,
  Card,
  Empty,
  ErrorNote,
  Field,
  Loading,
  PageHeader,
  Pill,
  inputClass,
} from "@/components/ui";
import { api } from "@/lib/api";
import { dateTime, humanise, statusTone, windowRange } from "@/lib/format";
import type { IncidentWithInvestigation } from "@/lib/types";
import { useAction, useResource } from "@/lib/use-resource";

const CAUSE_CLASSES = [
  "bad_deploy",
  "dependency_failure",
  "resource_saturation",
  "config_change",
  "traffic_spike",
  "external_provider",
  "data_issue",
  "cascading_failure",
  "unknown",
];

export default function IncidentDetailPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = use(params);
  const { can } = useSession();
  const [tab, setTab] = useState<"causes" | "trajectory" | "findings">("causes");

  const resource = useResource<IncidentWithInvestigation>(
    (signal) =>
      api.get<IncidentWithInvestigation>(`/api/v1/incidents/${id}`, undefined, signal),
    [id],
  );
  const { busy, error: actionError, run, clearError: clearActionError } = useAction();

  if (resource.initial) return <Loading label="Loading incident" />;
  if (resource.error) return <ErrorNote error={resource.error} onRetry={resource.reload} />;
  if (!resource.data) return null;

  const { incident, investigation } = resource.data;
  const ranked = investigation?.hypotheses ?? [];

  const reinvestigate = () =>
    run(
      "investigate",
      () => api.post(`/api/v1/incidents/${id}/investigate`),
      resource.reload,
    );

  return (
    <div className="space-y-6">
      <PageHeader
        back={
          <Link href="/incidents">
            <BackLink>Incidents</BackLink>
          </Link>
        }
        title={incident.title}
        hint={incident.symptom}
        meta={
          <>
            <Pill tone={statusTone(incident.status)}>{humanise(incident.status)}</Pill>
            <span className="text-xs text-ink-muted">
              {windowRange(incident.window_start, incident.window_end)}
            </span>
            {incident.affected_services.length > 0 && (
              <span className="font-mono text-xs text-ink-soft">
                {incident.affected_services.join(", ")}
              </span>
            )}
            <span className="text-xs text-ink-muted">
              opened {dateTime(incident.opened_at)}
            </span>
          </>
        }
        action={
          can("investigations:run") && (
            <Button
              variant="secondary"
              icon="refresh"
              onClick={reinvestigate}
              busy={busy === "investigate"}
            >
              Re-investigate
            </Button>
          )
        }
      />

      {actionError && <ErrorNote error={actionError} onDismiss={clearActionError} />}

      {!investigation ? (
        <Card>
          <Empty
            title="Not investigated yet"
            hint="Run an investigation to see hypotheses, evidence and a cited conclusion."
          />
        </Card>
      ) : (
        <>
          <VerdictBanner investigation={investigation} />
          <BudgetStrip investigation={investigation} />

          <div className="grid gap-6 lg:grid-cols-3">
            <div className="space-y-4 lg:col-span-2">
              <div className="flex gap-1 border-b border-paper-line">
                {(
                  [
                    ["causes", `Ranked causes (${ranked.length})`],
                    ["trajectory", `Trajectory (${investigation.trajectory.length})`],
                    ["findings", `Findings (${investigation.findings.length})`],
                  ] as const
                ).map(([key, label]) => (
                  <button
                    key={key}
                    onClick={() => setTab(key)}
                    className={`-mb-px border-b-2 px-3 py-2 text-xs font-medium transition ${
                      tab === key
                        ? "border-brand text-brand"
                        : "border-transparent text-ink-muted hover:text-ink"
                    }`}
                  >
                    {label}
                  </button>
                ))}
              </div>

              {tab === "causes" &&
                (ranked.length === 0 ? (
                  <Card>
                    <Empty
                      title="No hypotheses were formed"
                      hint="Nothing anomalous was detected in this window. That is a conclusion, not a failure."
                    />
                  </Card>
                ) : (
                  <div className="space-y-4">
                    {ranked.map((hypothesis, index) => (
                      <HypothesisCard
                        key={hypothesis.hypothesis_id}
                        hypothesis={hypothesis}
                        rank={index}
                      />
                    ))}
                  </div>
                ))}

              {tab === "trajectory" && <Trajectory investigation={investigation} />}
              {tab === "findings" && <Findings investigation={investigation} />}
            </div>

            <div className="space-y-4">
              <VerifyPanel investigationId={investigation.investigation_id} />
              <InvestigationMeta investigation={investigation} />

              {can("incidents:write") && (
                <ConfirmPanel
                  incidentId={id}
                  confirmed={
                    incident.confirmed_cause_class
                      ? {
                          cause: incident.confirmed_cause_class,
                          service: incident.confirmed_service ?? "",
                        }
                      : null
                  }
                  suggestion={
                    ranked[0]
                      ? { cause: ranked[0].cause_class, service: ranked[0].service }
                      : null
                  }
                  onDone={resource.reload}
                />
              )}
            </div>
          </div>
        </>
      )}
    </div>
  );
}

function ConfirmPanel({
  incidentId,
  confirmed,
  suggestion,
  onDone,
}: {
  incidentId: string;
  confirmed: { cause: string; service: string } | null;
  suggestion: { cause: string; service: string } | null;
  onDone: () => void;
}) {
  const [cause, setCause] = useState(confirmed?.cause ?? suggestion?.cause ?? "bad_deploy");
  const [service, setService] = useState(confirmed?.service ?? suggestion?.service ?? "");
  const { busy, error, run, clearError: clearError } = useAction();

  if (confirmed) {
    const agreed =
      suggestion?.cause === confirmed.cause && suggestion?.service === confirmed.service;
    return (
      <Card title="Confirmed cause">
        <div className="px-5 py-4">
          <p className="text-sm text-ink">
            {humanise(confirmed.cause)}
            {confirmed.service && (
              <span className="font-mono text-xs text-ink-muted"> @ {confirmed.service}</span>
            )}
          </p>
          {suggestion && (
            // Whether the system agreed with the human is the single most
            // useful number a deployment accumulates.
            <p className="mt-2 text-2xs text-ink-muted">
              The system said{" "}
              <span className="font-mono">
                {humanise(suggestion.cause)} @ {suggestion.service}
              </span>{" "}
              —{" "}
              <span className={agreed ? "text-supports" : "text-refutes"}>
                {agreed ? "agreed" : "disagreed"}
              </span>
              .
            </p>
          )}
        </div>
      </Card>
    );
  }

  return (
    <Card
      title="Record the real cause"
      hint="Once you know. This is the only real-world ground truth the system gets."
    >
      {error && <ErrorNote error={error} onDismiss={clearError} />}
      <form
        onSubmit={(event) => {
          event.preventDefault();
          void run(
            "confirm",
            () =>
              api.post(`/api/v1/incidents/${incidentId}/confirm`, {
                cause_class: cause,
                service,
              }),
            onDone,
          );
        }}
        className="space-y-3 px-5 py-4"
      >
        <Field label="Cause class">
          <select
            className={inputClass}
            value={cause}
            onChange={(event) => setCause(event.target.value)}
          >
            {CAUSE_CLASSES.map((value) => (
              <option key={value} value={value}>
                {humanise(value)}
              </option>
            ))}
          </select>
        </Field>
        <Field label="Service">
          <input
            className={inputClass}
            value={service}
            onChange={(event) => setService(event.target.value)}
            placeholder="checkout-svc"
            required
          />
        </Field>
        <Button type="submit" busy={busy === "confirm"} className="w-full">
          Confirm
        </Button>
      </form>
    </Card>
  );
}
