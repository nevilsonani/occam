"use client";

/**
 * The investigation view.
 *
 * This is the screen the whole system exists to produce, so it is built around
 * one idea: **nothing is asserted without showing the reader how to check it.**
 *
 * - Every hypothesis shows its evidence, split into what supports and what
 *   refutes it, because a conclusion drawn only from confirmations is the
 *   failure mode this project is designed against.
 * - Every piece of evidence renders its *citation* — the literal tool call —
 *   so it can be re-run by hand.
 * - `stopped_because` is given the same prominence as the verdict. A run that
 *   ended on budget must not read like a conclusion.
 * - The verify button re-executes every citation and reports what held.
 */

import { useState } from "react";

import { api } from "@/lib/api";
import {
  confidenceTone,
  dateTime,
  duration,
  humanise,
  percent,
  polarityTone,
  statusTone,
  verdictTone,
} from "@/lib/format";
import type { Evidence, Hypothesis, Investigation, VerificationReport } from "@/lib/types";
import { useAction } from "@/lib/use-resource";
import { Button, Card, ErrorNote, Icon, Meter, Pill, Readout, ReadoutRow } from "./ui";

const PHASE_LABEL: Record<string, string> = {
  triage: "Triage",
  hypothesize: "Hypothesise",
  gather: "Gather",
  falsify: "Falsify",
  score: "Score",
  report: "Report",
};

export function VerdictBanner({ investigation }: { investigation: Investigation }) {
  const verdict = investigation.verdict ?? "unknown";
  const tone = verdictTone(investigation.verdict);
  const explanation: Record<string, string> = {
    explained: "A cause cleared the confidence threshold and survived falsification.",
    inconclusive: "Leads were found, but none survived scrutiny well enough to name.",
    no_signal: "Nothing anomalous was found in the telemetry for this window.",
    aborted: "The run could not complete.",
  };

  const surface: Record<string, string> = {
    supports: "border-supports/20 bg-supports-wash",
    caution: "border-caution/20 bg-caution-wash",
    refutes: "border-refutes/20 bg-refutes-wash",
    brand: "border-brand/20 bg-brand-wash",
    neutral: "border-paper-line bg-paper-raised",
  };
  const rule: Record<string, string> = {
    supports: "border-supports/15",
    caution: "border-caution/15",
    refutes: "border-refutes/15",
    brand: "border-brand/15",
    neutral: "border-paper-line",
  };
  // Secondary text on a tinted surface is tinted from that same hue. Grey on a
  // coloured wash reads as a styling mistake, because it is one.
  const quiet: Record<string, string> = {
    supports: "text-supports/80",
    caution: "text-caution/80",
    refutes: "text-refutes/80",
    brand: "text-brand-deep/80",
    neutral: "text-ink-muted",
  };

  return (
    // Two columns on wide screens. The narrative is prose and belongs at a
    // readable measure, but a measure-capped paragraph inside a full-width
    // tinted card leaves a large empty panel beside it. The run's own facts
    // fill that column instead of nothing.
    <div className={`overflow-hidden rounded-card border ${surface[tone]}`}>
      <div className="flex flex-col gap-5 px-5 py-4 lg:flex-row lg:gap-8">
        <div className="min-w-0 flex-1">
          <Pill tone={tone}>{humanise(verdict)}</Pill>
          <p className="mt-2.5 max-w-measure text-base leading-relaxed text-ink">
            {investigation.narrative || explanation[verdict] || "No narrative was produced."}
          </p>
        </div>

        <dl
          className={`shrink-0 space-y-3 border-t pt-4 lg:w-56 lg:border-l lg:border-t-0 lg:pl-8 lg:pt-0 ${rule[tone]}`}
        >
          <div>
            <dt className={`text-2xs font-semibold uppercase tracking-[0.06em] ${quiet[tone]}`}>
              Engine
            </dt>
            <dd className="mt-1 font-mono text-xs text-ink">{investigation.engine_used}</dd>
          </div>
          {investigation.stopped_because && (
            // Given equal weight to the verdict on purpose. "Stopped because
            // the step budget ran out" and "stopped because it was decided"
            // are very different claims and must not look the same.
            <div>
              <dt className={`text-2xs font-semibold uppercase tracking-[0.06em] ${quiet[tone]}`}>
                Why it stopped
              </dt>
              <dd className={`mt-1 text-xs leading-relaxed ${quiet[tone]}`}>
                {investigation.stopped_because}
              </dd>
            </div>
          )}
        </dl>
      </div>
    </div>
  );
}

export function BudgetStrip({ investigation }: { investigation: Investigation }) {
  const budget = investigation.budget ?? {};
  const steps = Number(budget.steps_used ?? 0);
  const maxSteps = Number(budget.steps_max ?? 0);
  const seconds = Number(budget.seconds_used ?? 0);
  const tokens = Number(budget.tokens_used ?? 0);

  // Steps are the budget that actually binds — a run cut off mid-thought is a
  // run whose verdict is suspect, so it gets the warning tone as it fills.
  const pressure = maxSteps ? steps / maxSteps : 0;

  return (
    <ReadoutRow>
      <Readout
        label="Steps"
        value={maxSteps ? `${steps}/${maxSteps}` : String(steps)}
        tone={pressure >= 0.9 ? "caution" : "neutral"}
        hint="two reserved for scoring and reporting"
      />
      <Readout label="Wall clock" value={duration(seconds * 1000)} hint="end to end" />
      <Readout
        label="Tokens"
        value={tokens.toLocaleString()}
        hint={tokens === 0 ? "none — deterministic engine" : "consumed"}
      />
      <Readout
        label="Tool calls"
        value={String(investigation.trajectory.length)}
        hint="all re-executable"
      />
    </ReadoutRow>
  );
}

export function Trajectory({ investigation }: { investigation: Investigation }) {
  return (
    <Card
      title="Trajectory"
      hint="Every tool call the investigation made, in order. Triage always comes first."
    >
      <ol className="divide-y divide-paper-line-soft">
        {investigation.trajectory.map((step, index) => (
          <li key={`${step.sequence}-${index}`} className="flex gap-4 px-5 py-3">
            <span className="mt-0.5 w-6 shrink-0 text-right font-mono text-xs text-ink-muted">
              {index + 1}
            </span>
            <div className="min-w-0 flex-1">
              <div className="flex flex-wrap items-center gap-2">
                <Pill tone={step.phase === "falsify" ? "caution" : "brand"}>
                  {PHASE_LABEL[step.phase] ?? humanise(step.phase)}
                </Pill>
                <span className="font-mono text-xs text-ink">{step.tool_name}</span>
                {step.repeat && (
                  <Pill tone="caution" title="The same call with the same arguments">
                    repeat
                  </Pill>
                )}
                {step.error && <Pill tone="refutes">error</Pill>}
              </div>

              <p className="mt-1 truncate font-mono text-2xs text-ink-muted">
                {Object.keys(step.arguments).length
                  ? JSON.stringify(step.arguments)
                  : "no arguments"}
              </p>

              {step.error && (
                <p className="mt-1 text-2xs text-refutes">{step.error}</p>
              )}
            </div>
            <span className="shrink-0 font-mono text-2xs text-ink-muted">
              {duration(step.duration_ms)}
            </span>
          </li>
        ))}
        {investigation.trajectory.length === 0 && (
          <li className="px-5 py-8 text-center text-xs text-ink-muted">
            No tool calls were recorded.
          </li>
        )}
      </ol>
    </Card>
  );
}

function EvidenceRow({ item }: { item: Evidence }) {
  const [open, setOpen] = useState(false);
  const tone = polarityTone(item.polarity);

  // Polarity is carried by a drawn mark in a tinted chip, not by a "+" or "−"
  // typed as text. A character borrowed from the glyph table never sits on the
  // same optical centre as the sentence beside it.
  const chip: Record<string, string> = {
    supports: "bg-supports-wash text-supports",
    refutes: "bg-refutes-wash text-refutes",
    caution: "bg-caution-wash text-caution",
    brand: "bg-brand-wash text-brand-deep",
    neutral: "bg-paper-sunken text-ink-faint",
  };

  return (
    <li className="group/ev px-5 py-2.5 transition-colors hover:bg-paper/60">
      <div className="flex gap-3">
        <span
          aria-label={item.polarity}
          className={`mt-px flex h-4 w-4 shrink-0 items-center justify-center rounded-full ${chip[tone]}`}
        >
          <Icon
            name={
              item.polarity === "supports" ? "plus" : item.polarity === "refutes" ? "minus" : "check"
            }
            className="h-2.5 w-2.5"
          />
        </span>
        <div className="min-w-0 flex-1">
          <p className="max-w-measure text-xs leading-relaxed text-ink-soft">{item.summary}</p>
          <button
            onClick={() => setOpen((value) => !value)}
            aria-expanded={open}
            className="mt-1 inline-flex items-center gap-1 text-2xs font-medium text-brand-deep transition-colors hover:text-brand"
          >
            {open ? "Hide" : "Show"} citation
          </button>

          {open && (
            <div className="animate-rise-in mt-2 rounded-lg border border-paper-line bg-paper px-3 py-2.5">
              {/* The literal call, so a reader can re-run it themselves. */}
              <p className="break-all font-mono text-2xs leading-relaxed text-ink-soft">
                {item.citation}
              </p>
              <p className="mt-1.5 flex flex-wrap gap-x-3 font-mono text-2xs text-ink-faint">
                <span>digest {item.result_digest.slice(0, 16)}…</span>
                <span>weight {item.weight.toFixed(2)}</span>
              </p>
            </div>
          )}
        </div>
      </div>
    </li>
  );
}

export function HypothesisCard({
  hypothesis,
  rank,
}: {
  hypothesis: Hypothesis;
  rank: number;
}) {
  const supporting = hypothesis.evidence.filter((item) => item.polarity === "supports");
  const refuting = hypothesis.evidence.filter((item) => item.polarity === "refutes");
  const neutral = hypothesis.evidence.filter((item) => item.polarity === "neutral");

  const refuted = hypothesis.status === "refuted";

  return (
    <Card
      className={
        rank === 0
          ? "border-brand/30"
          : refuted
            ? // A refuted hypothesis is kept on the page deliberately, but it
              // should not compete with the ones still standing.
              "opacity-80"
            : ""
      }
    >
      <div className="px-5 py-4">
        <div className="flex flex-wrap items-center gap-2">
          <Pill tone="brand">{humanise(hypothesis.cause_class)}</Pill>
          <span className="font-mono text-xs font-medium text-ink">{hypothesis.service}</span>
          <Pill tone={statusTone(hypothesis.status)}>{humanise(hypothesis.status)}</Pill>
          {rank === 0 && <Pill tone="brand">leading</Pill>}
        </div>

        <div className="mt-3 flex flex-col gap-4 sm:flex-row sm:items-start sm:gap-6">
          <p className="min-w-0 max-w-measure flex-1 text-sm leading-relaxed text-ink-soft">
            {hypothesis.statement}
          </p>

          {/* The figure sits on the track it measures, with its provenance
              directly beneath. It used to float centred above the bar, which
              reads as a widget that was never finished. */}
          <div className="w-full shrink-0 sm:w-40">
            <Meter
              value={hypothesis.confidence}
              tone={confidenceTone(hypothesis.confidence)}
              label={percent(hypothesis.confidence)}
              caption={`from ${percent(hypothesis.prior)}`}
            />
          </div>
        </div>

        {hypothesis.falsification_probe && (
          <div className="mt-3.5 flex items-start gap-2 rounded-lg bg-caution-wash px-3 py-2.5">
            <Icon name="probe" className="mt-px h-3.5 w-3.5 text-caution" />
            <p className="max-w-measure text-xs leading-relaxed text-caution">
              <span className="font-semibold">Falsification probe.</span>{" "}
              {hypothesis.falsification_probe}
            </p>
          </div>
        )}
      </div>

      {hypothesis.evidence.length > 0 && (
        <div className="border-t border-paper-line-soft bg-paper/40">
          <div className="flex items-center gap-4 px-5 pt-3 text-2xs font-medium">
            <span className="text-supports">{supporting.length} supporting</span>
            <span className={refuting.length > 0 ? "text-refutes" : "text-ink-faint"}>
              {refuting.length} refuting
            </span>
            {neutral.length > 0 && <span className="text-ink-muted">{neutral.length} neutral</span>}
          </div>
          <ul className="divide-y divide-paper-line-soft py-1">
            {[...supporting, ...refuting, ...neutral].map((item) => (
              <EvidenceRow key={item.evidence_id} item={item} />
            ))}
          </ul>
        </div>
      )}

      {hypothesis.evidence.length === 0 && (
        <p className="max-w-measure border-t border-paper-line-soft px-5 py-3 text-xs leading-relaxed text-ink-muted">
          No evidence was gathered for this hypothesis, so its confidence is still its
          prior — a guess, not a finding.
        </p>
      )}
    </Card>
  );
}

export function Findings({ investigation }: { investigation: Investigation }) {
  const byId = new Map(investigation.hypotheses.flatMap((h) => h.evidence).map((e) => [e.evidence_id, e]));

  if (investigation.findings.length === 0) {
    return (
      <Card title="Findings" hint="Claims bound to evidence">
        <p className="px-5 py-8 text-center text-xs text-ink-muted">
          No findings were reported. A hypothesis with no gathered evidence is skipped
          rather than presented with its prior.
        </p>
      </Card>
    );
  }

  return (
    <Card
      title="Findings"
      hint="Every claim lists the evidence it rests on. An uncited claim is dropped before it reaches here."
    >
      <ol className="divide-y divide-paper-line-soft">
        {investigation.findings.map((finding) => (
          <li key={finding.finding_id} className="px-5 py-3.5">
            <div className="flex items-start justify-between gap-4">
              <p className="text-sm leading-relaxed text-ink-soft">{finding.statement}</p>
              <span className="shrink-0 font-mono text-xs text-ink-muted">
                {percent(finding.confidence)}
              </span>
            </div>
            <ul className="mt-2 space-y-0.5">
              {finding.evidence_ids.map((id) => (
                <li key={id} className="font-mono text-2xs text-ink-muted">
                  ↳ {byId.get(id)?.citation ?? id}
                </li>
              ))}
            </ul>
          </li>
        ))}
      </ol>
    </Card>
  );
}

/**
 * Re-executes every citation and reports what still holds.
 *
 * The point of the whole design made pressable: this is not a model grading
 * itself, it is the same queries run a second time with their results
 * re-digested.
 */
export function VerifyPanel({ investigationId }: { investigationId: string }) {
  const [report, setReport] = useState<VerificationReport | null>(null);
  const { busy, error, run, clearError: clearError } = useAction();

  const verify = () =>
    run("verify", async () => {
      setReport(
        await api.post<VerificationReport>(
          `/api/v1/investigations/${investigationId}/verify`,
        ),
      );
    });

  return (
    <Card
      title="Verify citations"
      hint="Re-runs every cited query and compares the result digest."
      action={
        <Button onClick={verify} busy={busy === "verify"} variant="secondary">
          Re-execute
        </Button>
      }
    >
      {error && <ErrorNote error={error} onDismiss={clearError} />}

      {!report && !error && (
        <p className="px-5 py-6 text-xs leading-relaxed text-ink-muted">
          Every finding cites a tool call and a digest of its result. Re-running them is
          how &ldquo;did this hallucinate?&rdquo; becomes a decidable check rather than a
          judgement. A citation that no longer reproduces is not necessarily invented —
          telemetry retention may have rolled past the window — but the claim is no
          longer evidenced.
        </p>
      )}

      {report && (
        <div className="px-5 py-4">
          <div className="flex flex-wrap items-center gap-3">
            <Pill tone={report.all_citations_hold ? "supports" : "refutes"}>
              {report.all_citations_hold ? "All citations hold" : "Divergence found"}
            </Pill>
            <span className="text-xs text-ink-muted">
              {report.reproduced} of {report.evidence_checked} reproduced
            </span>
          </div>

          <ul className="mt-3 space-y-1">
            {report.results.map((result) => (
              <li
                key={result.evidence_id}
                className="flex items-center gap-2 font-mono text-2xs"
              >
                <span
                  className={
                    result.status === "reproduced" ? "text-supports" : "text-refutes"
                  }
                >
                  {result.status === "reproduced" ? "✓" : "✗"}
                </span>
                <span className="text-ink-soft">{result.tool_name ?? result.evidence_id}</span>
                <span className="text-ink-muted">{result.status}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </Card>
  );
}

export function InvestigationMeta({ investigation }: { investigation: Investigation }) {
  const rows: [string, string][] = [
    ["Investigation", investigation.investigation_id],
    ["Status", humanise(investigation.status)],
    ["Final phase", PHASE_LABEL[investigation.phase] ?? humanise(investigation.phase)],
    ["Started", dateTime(investigation.started_at)],
    ["Finished", dateTime(investigation.finished_at)],
  ];
  return (
    <Card title="Run">
      <dl className="divide-y divide-paper-line-soft">
        {rows.map(([label, value]) => (
          <div key={label} className="flex items-baseline justify-between gap-4 px-5 py-2.5">
            <dt className="text-2xs font-semibold uppercase tracking-wide text-ink-muted">
              {label}
            </dt>
            <dd className="truncate font-mono text-xs text-ink-soft">{value}</dd>
          </div>
        ))}
      </dl>
    </Card>
  );
}
