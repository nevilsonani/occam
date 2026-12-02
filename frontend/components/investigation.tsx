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
import { Button, Card, ErrorNote, Meter, Pill, Stat } from "./ui";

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

  return (
    <div
      className={`rounded-xl border px-5 py-4 ${
        tone === "supports"
          ? "border-supports/25 bg-supports-wash"
          : tone === "caution"
            ? "border-caution/25 bg-caution-wash"
            : tone === "refutes"
              ? "border-refutes/25 bg-refutes-wash"
              : "border-paper-line bg-paper"
      }`}
    >
      <div className="flex flex-wrap items-center gap-3">
        <Pill tone={tone}>{humanise(verdict)}</Pill>
        <span className="text-xs text-ink-muted">
          engine <span className="font-mono text-ink-soft">{investigation.engine_used}</span>
        </span>
      </div>

      <p className="mt-2 text-sm leading-relaxed text-ink">
        {investigation.narrative || explanation[verdict] || "No narrative was produced."}
      </p>

      {investigation.stopped_because && (
        // Given equal weight to the verdict on purpose. "Stopped because the
        // step budget ran out" and "stopped because it was decided" are very
        // different claims and must not look the same.
        <p className="mt-2.5 border-t border-current/10 pt-2.5 text-xs text-ink-muted">
          <span className="font-medium text-ink-soft">Why it stopped:</span>{" "}
          {investigation.stopped_because}
        </p>
      )}
    </div>
  );
}

export function BudgetStrip({ investigation }: { investigation: Investigation }) {
  const budget = investigation.budget ?? {};
  const steps = Number(budget.steps_used ?? 0);
  const maxSteps = Number(budget.steps_max ?? 0);
  const seconds = Number(budget.seconds_used ?? 0);
  const tokens = Number(budget.tokens_used ?? 0);

  return (
    <div className="grid gap-3 sm:grid-cols-4">
      <Stat
        label="Steps"
        value={maxSteps ? `${steps}/${maxSteps}` : String(steps)}
        hint="two reserved for scoring and reporting"
      />
      <Stat label="Wall clock" value={duration(seconds * 1000)} />
      <Stat
        label="Tokens"
        value={tokens.toLocaleString()}
        hint={tokens === 0 ? "deterministic engine" : undefined}
      />
      <Stat label="Tool calls" value={String(investigation.trajectory.length)} />
    </div>
  );
}

export function Trajectory({ investigation }: { investigation: Investigation }) {
  return (
    <Card
      title="Trajectory"
      hint="Every tool call the investigation made, in order. Triage always comes first."
    >
      <ol className="divide-y divide-paper-line">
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

              <p className="mt-1 truncate font-mono text-[11px] text-ink-muted">
                {Object.keys(step.arguments).length
                  ? JSON.stringify(step.arguments)
                  : "no arguments"}
              </p>

              {step.error && (
                <p className="mt-1 text-[11px] text-refutes">{step.error}</p>
              )}
            </div>
            <span className="shrink-0 font-mono text-[11px] text-ink-muted">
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
  const mark = item.polarity === "supports" ? "+" : item.polarity === "refutes" ? "−" : "·";

  return (
    <li className="px-5 py-2.5">
      <div className="flex gap-3">
        <span
          className={`mt-0.5 w-3 shrink-0 text-center font-mono text-sm ${
            tone === "supports"
              ? "text-supports"
              : tone === "refutes"
                ? "text-refutes"
                : "text-ink-muted"
          }`}
        >
          {mark}
        </span>
        <div className="min-w-0 flex-1">
          <p className="text-xs leading-relaxed text-ink-soft">{item.summary}</p>
          <button
            onClick={() => setOpen((value) => !value)}
            className="mt-1 font-mono text-[11px] text-brand hover:text-brand-deep"
          >
            {open ? "hide" : "show"} citation
          </button>

          {open && (
            <div className="mt-1.5 rounded-lg bg-paper px-3 py-2">
              {/* The literal call, so a reader can re-run it themselves. */}
              <p className="break-all font-mono text-[11px] text-ink-soft">{item.citation}</p>
              <p className="mt-1 font-mono text-[10px] text-ink-muted">
                digest {item.result_digest.slice(0, 16)}… · weight {item.weight.toFixed(2)}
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

  return (
    <Card className={rank === 0 ? "ring-1 ring-brand/20" : ""}>
      <div className="px-5 py-4">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <Pill tone="brand">{humanise(hypothesis.cause_class)}</Pill>
              <span className="font-mono text-xs text-ink">{hypothesis.service}</span>
              <Pill tone={statusTone(hypothesis.status)}>{humanise(hypothesis.status)}</Pill>
              {rank === 0 && <Pill tone="brand">leading</Pill>}
            </div>
            <p className="mt-2 text-sm leading-relaxed text-ink-soft">
              {hypothesis.statement}
            </p>
          </div>

          <div className="w-32 shrink-0">
            <p
              className={`text-right font-mono text-xl ${
                confidenceTone(hypothesis.confidence) === "supports"
                  ? "text-supports"
                  : confidenceTone(hypothesis.confidence) === "caution"
                    ? "text-caution"
                    : "text-ink-muted"
              }`}
            >
              {percent(hypothesis.confidence)}
            </p>
            <div className="mt-1.5">
              <Meter
                value={hypothesis.confidence}
                tone={confidenceTone(hypothesis.confidence)}
              />
            </div>
            <p className="mt-1 text-right text-[10px] text-ink-muted">
              from a {percent(hypothesis.prior)} prior
            </p>
          </div>
        </div>

        {hypothesis.falsification_probe && (
          <p className="mt-3 rounded-lg bg-caution-wash px-3 py-2 text-[11px] leading-relaxed text-caution">
            <span className="font-semibold">Falsification probe:</span>{" "}
            {hypothesis.falsification_probe}
          </p>
        )}
      </div>

      {hypothesis.evidence.length > 0 && (
        <div className="border-t border-paper-line">
          <div className="flex items-center gap-3 px-5 pt-3 text-[11px] text-ink-muted">
            <span className="text-supports">{supporting.length} supporting</span>
            <span className="text-refutes">{refuting.length} refuting</span>
            {neutral.length > 0 && <span>{neutral.length} neutral</span>}
          </div>
          <ul className="divide-y divide-paper-line py-1">
            {[...supporting, ...refuting, ...neutral].map((item) => (
              <EvidenceRow key={item.evidence_id} item={item} />
            ))}
          </ul>
        </div>
      )}

      {hypothesis.evidence.length === 0 && (
        <p className="border-t border-paper-line px-5 py-3 text-[11px] text-ink-muted">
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
      <ol className="divide-y divide-paper-line">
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
                <li key={id} className="font-mono text-[11px] text-ink-muted">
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
  const { busy, error, run } = useAction();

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
      {error && <ErrorNote error={error} />}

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
                className="flex items-center gap-2 font-mono text-[11px]"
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
      <dl className="divide-y divide-paper-line">
        {rows.map(([label, value]) => (
          <div key={label} className="flex items-baseline justify-between gap-4 px-5 py-2.5">
            <dt className="text-[11px] font-semibold uppercase tracking-wide text-ink-muted">
              {label}
            </dt>
            <dd className="truncate font-mono text-xs text-ink-soft">{value}</dd>
          </div>
        ))}
      </dl>
    </Card>
  );
}
