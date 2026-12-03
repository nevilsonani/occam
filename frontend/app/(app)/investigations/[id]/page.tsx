"use client";

/** One investigation, in full. The same view the incident page embeds. */

import { use, useState } from "react";
import Link from "next/link";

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
  Card,
  CopyId,
  Empty,
  ErrorNote,
  Icon,
  Loading,
  PageHeader,
} from "@/components/ui";
import { api } from "@/lib/api";
import type { Investigation } from "@/lib/types";
import { useResource } from "@/lib/use-resource";

export default function InvestigationDetailPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = use(params);
  const [tab, setTab] = useState<"causes" | "trajectory" | "findings">("causes");

  const resource = useResource<Investigation>(
    (signal) => api.get<Investigation>(`/api/v1/investigations/${id}`, undefined, signal),
    [id],
  );

  if (resource.initial) return <Loading label="Loading investigation" />;
  if (resource.error) return <ErrorNote error={resource.error} onRetry={resource.reload} />;
  if (!resource.data) return null;

  const investigation = resource.data;
  const ranked = investigation.hypotheses;

  return (
    <div className="space-y-6">
      <PageHeader
        title="Investigation"
        back={
          <Link href="/investigations">
            <BackLink>Investigations</BackLink>
          </Link>
        }
        meta={
          <>
            <span className="text-xs text-ink-muted">Incident</span>
            <CopyId value={investigation.incident_id} label="incident id" />
          </>
        }
      />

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
                  hint="Nothing anomalous was detected. That is a conclusion, not a failure."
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
          <Card title="Incident">
            <div className="px-5 py-4">
              <Link
                href={`/incidents/${investigation.incident_id}`}
                className="inline-flex items-center gap-1.5 text-xs font-medium text-brand-deep transition-colors hover:text-brand"
              >
                Open the incident
                <Icon name="arrow-right" className="h-3.5 w-3.5" />
              </Link>
            </div>
          </Card>
        </div>
      </div>
    </div>
  );
}
