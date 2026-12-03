"use client";

/**
 * Every investigation run, newest first.
 *
 * Runs are never overwritten, so this is also the history of what the system
 * concluded before and after an engine or rule change.
 */

import { useState } from "react";
import Link from "next/link";

import {
  Button,
  Card,
  Empty,
  ErrorNote,
  Skeleton,
  PageHeader,
  Pill,
  Table,
  Td,
} from "@/components/ui";
import { api } from "@/lib/api";
import { dateTime, duration, humanise, percent, verdictTone } from "@/lib/format";
import type { Investigation, Page as PageType } from "@/lib/types";
import { useResource } from "@/lib/use-resource";

const PAGE_SIZE = 20;

export default function InvestigationsPage() {
  const [offset, setOffset] = useState(0);

  const runs = useResource<PageType<Investigation>>(
    (signal) =>
      api.get<PageType<Investigation>>(
        "/api/v1/investigations",
        { limit: PAGE_SIZE, offset },
        signal,
      ),
    [offset],
  );

  const items = runs.data?.items ?? [];

  return (
    <div className="space-y-6">
      <PageHeader
        title="Investigations"
        hint="Each run is kept. Comparing what the system concluded across engine changes is the point of not overwriting them."
      />

      <Card title="Runs" hint={`${runs.data?.count ?? 0} total`}>
        {runs.initial ? (
          <Skeleton rows={4} />
        ) : runs.error ? (
          <ErrorNote error={runs.error} onRetry={runs.reload} />
        ) : items.length === 0 ? (
          <Empty title="Nothing investigated yet" hint="Open an incident to produce one." />
        ) : (
          <>
            <Table
              head={["Verdict", "Leading cause", "Confidence", "Engine", "Budget", "Finished"]}
            >
              {items.map((run) => {
                const leader = run.hypotheses[0];
                return (
                  <tr key={run.investigation_id} className="hover:bg-paper/60">
                    <Td>
                      <Link href={`/investigations/${run.investigation_id}`}>
                        <Pill tone={verdictTone(run.verdict)}>
                          {humanise(run.verdict ?? "unknown")}
                        </Pill>
                      </Link>
                    </Td>
                    <Td className="text-xs">
                      {leader ? (
                        <>
                          <span className="text-ink">{humanise(leader.cause_class)}</span>
                          <span className="font-mono text-ink-muted">
                            {" "}
                            @ {leader.service}
                          </span>
                        </>
                      ) : (
                        <span className="text-ink-muted">no hypothesis</span>
                      )}
                    </Td>
                    <Td mono className="text-xs">
                      {leader ? percent(leader.confidence) : "—"}
                    </Td>
                    <Td mono className="text-xs text-ink-muted">
                      {run.engine_used}
                    </Td>
                    <Td mono className="whitespace-nowrap text-xs text-ink-muted">
                      {run.budget?.steps_used ?? 0}/{run.budget?.steps_max ?? 0} ·{" "}
                      {duration(Number(run.budget?.seconds_used ?? 0) * 1000)}
                    </Td>
                    <Td className="whitespace-nowrap text-xs text-ink-muted">
                      {dateTime(run.finished_at)}
                    </Td>
                  </tr>
                );
              })}
            </Table>

            {(offset > 0 || runs.data!.has_more) && (
              <div className="flex items-center justify-between border-t border-paper-line px-5 py-3">
                <Button
                  variant="secondary"
                  disabled={offset === 0}
                  onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
                >
                  Previous
                </Button>
                <span className="text-xs text-ink-muted">
                  {offset + 1}–{offset + items.length} of {runs.data!.count}
                </span>
                <Button
                  variant="secondary"
                  disabled={!runs.data!.has_more}
                  onClick={() => setOffset(offset + PAGE_SIZE)}
                >
                  Next
                </Button>
              </div>
            )}
          </>
        )}
      </Card>
    </div>
  );
}
