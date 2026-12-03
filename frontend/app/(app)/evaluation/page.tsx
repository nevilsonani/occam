"use client";

/**
 * Measured quality.
 *
 * This page exists because the usual answer to "is your AI any good?" is a
 * demo and a shrug. Here it is a number, computed against incidents whose
 * cause is known by construction, reproducible on demand.
 *
 * Two presentation decisions worth defending:
 *
 * - **Weak metrics are shown as prominently as strong ones.** Tool precision
 *   is 44%; hiding it would make the rest less believable, not more.
 * - **Hallucination rate is rendered inverted** — green at zero, red above —
 *   because it is the one metric where any non-zero value is a correctness
 *   bug rather than a quality shortfall.
 */

import { useState } from "react";

import { useSession } from "@/components/session";
import {
  Button,
  Card,
  ErrorNote,
  Meter,
  PageHeader,
  Pill,
  Readout,
  ReadoutRow,
  Table,
  Td,
} from "@/components/ui";
import { api } from "@/lib/api";
import { percent } from "@/lib/format";
import type { EvaluationRun } from "@/lib/types";
import { useAction } from "@/lib/use-resource";

interface MetricRow {
  key: keyof EvaluationRun["metrics"];
  label: string;
  detail: string;
  /** Lower is better, so the bar and the colour invert. */
  inverted?: boolean;
}

const HEADLINE: MetricRow[] = [
  {
    key: "top1_accuracy",
    label: "Root cause exact",
    detail: "Right cause class and right service. Both halves have to be right to be useful.",
  },
  {
    key: "service_accuracy",
    label: "Root service correct",
    detail: "Naming where is the first thing on-call needs, and the easier half.",
  },
  {
    key: "cause_accuracy",
    label: "Cause class correct",
    detail: "Nine classes, so chance is about 11%.",
  },
  {
    key: "top3_accuracy",
    label: "Correct answer in top 3",
    detail: "What a human actually consumes — the ranked list, not just the first row.",
  },
];

const QUALITY: MetricRow[] = [
  {
    key: "hallucination_rate",
    label: "Hallucination rate",
    detail:
      "Findings whose citation does not reproduce when re-executed. Any non-zero value is a correctness bug, not a quality shortfall.",
    inverted: true,
  },
  {
    key: "abstention_accuracy",
    label: "Correctly declined",
    detail:
      "Quiet windows with nothing wrong. Without these, accuracy rewards a system that always answers.",
  },
  {
    key: "evidence_precision",
    label: "Evidence precision",
    detail:
      "The generator plants unrelated deploys and a permanently noisy service. Citing them is measurably wrong.",
  },
  {
    key: "evidence_recall",
    label: "Evidence recall",
    detail: "Did it gather evidence about the causal service at all.",
  },
  {
    key: "tool_recall",
    label: "Tool recall",
    detail:
      "Graded against the necessary tools, not one prescribed sequence — several orders are reasonable.",
  },
  {
    key: "tool_precision",
    label: "Tool precision",
    detail:
      "Restraint. Calling every tool scores perfect recall and is not a good investigation.",
  },
  {
    key: "budget_exhaustion_rate",
    label: "Ended on budget",
    detail:
      "Runs cut off rather than decided. A high value would invalidate every accuracy figure above.",
    inverted: true,
  },
];

export default function EvaluationPage() {
  const { can } = useSession();
  const [run, setRun] = useState<EvaluationRun | null>(null);
  const { busy, error, run: perform } = useAction();

  const execute = () =>
    perform("evaluate", async () => {
      setRun(
        await api.post<EvaluationRun>("/api/v1/evaluation/run", {
          seeds: [11, 23, 37],
          include_quiet: true,
        }),
      );
    });

  const metrics = run?.metrics;

  return (
    <div className="space-y-6">
      <PageHeader
        title="Evaluation"
        hint="Quality measured against incidents whose cause is known by construction."
        action={
          can("evaluation:run") && (
            <Button onClick={execute} busy={busy === "evaluate"}>
              Run the suite
            </Button>
          )
        }
      />

      <div className="rounded-xl border border-paper-line bg-white px-5 py-4">
        <p className="text-sm font-medium text-ink">How this is possible</p>
        <p className="mt-1.5 text-xs leading-relaxed text-ink-muted">
          A generator builds a service topology, produces realistic baseline telemetry,
          then injects a fault of a <strong>known class</strong> into a{" "}
          <strong>known service</strong> — with decoys: unrelated deploys inside the
          window and a service that is noisy all the time. Because the generator chose
          the cause, the scorer can grade the answer. Everything derives from a seed, so
          the same run produces the same numbers.
        </p>
        <p className="mt-2 text-xs leading-relaxed text-ink-muted">
          Hallucination rate is not a judgement: every cited tool call is{" "}
          <strong>re-executed</strong> and its result re-digested. A claim whose citation
          no longer reproduces is unfounded, and that is decidable.
        </p>
      </div>

      {error && <ErrorNote error={error} onRetry={execute} />}

      {!metrics && !error && (
        <Card>
          <div className="px-5 py-10 text-center">
            <p className="text-sm font-medium text-ink-soft">No run yet</p>
            <p className="mx-auto mt-1 max-w-md text-xs text-ink-muted">
              {can("evaluation:run")
                ? "Run the suite to measure this deployment. It takes a few seconds and touches neither your telemetry nor the database."
                : "Your role cannot start a run. Ask an SRE or an administrator."}
            </p>
          </div>
        </Card>
      )}

      {metrics && (
        <>
          <ReadoutRow>
            <Readout
              label="Engine"
              value={metrics.engine}
              hint={
                metrics.engine === "deterministic" ? "the baseline" : "vs. the baseline"
              }
            />
            <Readout
              label="Cases"
              value={String(metrics.cases)}
              hint={`${metrics.diagnostic_cases} with a fault, ${metrics.quiet_cases} quiet`}
            />
            <Readout
              label="Mean steps"
              value={metrics.mean_steps.toFixed(1)}
              hint="per investigation"
            />
            <Readout
              label="Mean time"
              value={`${metrics.mean_seconds.toFixed(2)}s`}
              hint="per investigation"
            />
          </ReadoutRow>

          <Card title="Accuracy" hint="Against the injected ground truth.">
            <div className="divide-y divide-paper-line-soft">
              {HEADLINE.map((row) => (
                <MetricBar key={row.key} row={row} value={metrics[row.key] as number} />
              ))}
            </div>
          </Card>

          <Card title="Evidence, abstention and cost">
            <div className="divide-y divide-paper-line-soft">
              {QUALITY.map((row) => (
                <MetricBar key={row.key} row={row} value={metrics[row.key] as number} />
              ))}
            </div>
          </Card>

          <Card
            title="Full report"
            hint="Every case in the suite, including the ones that did not land exactly."
          >
            <pre className="overflow-x-auto px-5 py-4 font-mono text-[11px] leading-relaxed text-ink-soft">
              {run?.report}
            </pre>
          </Card>

          <Card title="Reading these honestly">
            <Table head={["Metric", "Reading"]}>
              <tr>
                <Td className="text-xs font-medium">Service beats class</Td>
                <Td className="text-xs text-ink-muted">
                  The system is better at <em>where</em> than at <em>what</em>. The gap is
                  concentrated in neighbouring classes that share evidence — a cascade is
                  a dependency failure that propagated, and separating them needs finer
                  temporal reasoning.
                </Td>
              </tr>
              <tr>
                <Td className="text-xs font-medium">Zero hallucination is structural</Td>
                <Td className="text-xs text-ink-muted">
                  Findings are built <em>from</em> evidence records, so there is no code
                  path that constructs an uncited claim. It is asserted rather than
                  assumed, because a silent enforcement nobody checks can quietly stop
                  working.
                </Td>
              </tr>
              <tr>
                <Td className="text-xs font-medium">Small abstention sample</Td>
                <Td className="text-xs text-ink-muted">
                  {metrics.quiet_cases} quiet cases. Enough to say the system does not
                  manufacture causes from ordinary variation; not much more than that.
                </Td>
              </tr>
              <tr>
                <Td className="text-xs font-medium">Tool precision is a trade</Td>
                <Td className="text-xs text-ink-muted">
                  The planner works through a fixed triage order rather than reasoning
                  about which single call is most informative. Every tool is cheap and
                  local; on a deployment where a query costs money this would need to
                  change.
                </Td>
              </tr>
            </Table>
          </Card>
        </>
      )}
    </div>
  );
}

function MetricBar({ row, value }: { row: MetricRow; value: number }) {
  const good = row.inverted ? value <= 0.001 : value >= 0.8;
  const fair = row.inverted ? value <= 0.1 : value >= 0.5;
  const tone = good ? "supports" : fair ? "caution" : "refutes";

  return (
    <div className="px-5 py-3.5">
      <div className="flex items-baseline justify-between gap-4">
        <p className="text-sm font-medium text-ink">{row.label}</p>
        <div className="flex items-center gap-2">
          {row.inverted && value <= 0.001 && <Pill tone="supports">clean</Pill>}
          <span
            className={`font-mono text-sm ${
              tone === "supports"
                ? "text-supports"
                : tone === "caution"
                  ? "text-caution"
                  : "text-refutes"
            }`}
          >
            {percent(value, 1)}
          </span>
        </div>
      </div>
      <div className="mt-2">
        <Meter value={row.inverted ? 1 - value : value} tone={tone} />
      </div>
      <p className="mt-1.5 text-[11px] leading-relaxed text-ink-muted">{row.detail}</p>
    </div>
  );
}
