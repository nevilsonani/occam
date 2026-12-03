"use client";

/**
 * Incidents: the list, and the form that opens one.
 *
 * Opening an incident runs the investigation inline, which can take a few
 * seconds, so the button says what it is doing. The window defaults to the
 * last thirty minutes because that is what an operator reaching for this
 * almost always wants.
 */

import { useState } from "react";
import Link from "next/link";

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
  inputClass,
} from "@/components/ui";
import { api } from "@/lib/api";
import { dateTime, humanise, statusTone, windowRange } from "@/lib/format";
import type { Incident, IncidentWithInvestigation, Page as PageType } from "@/lib/types";
import { useAction, useResource } from "@/lib/use-resource";

const PAGE_SIZE = 25;

/** `datetime-local` wants a naive local string, so the Z and the ms go. */
function toLocalInput(date: Date): string {
  const offset = date.getTimezoneOffset() * 60_000;
  return new Date(date.getTime() - offset).toISOString().slice(0, 16);
}

export default function IncidentsPage() {
  const { can } = useSession();
  const [status, setStatus] = useState("");
  const [offset, setOffset] = useState(0);
  const [composing, setComposing] = useState(false);

  const incidents = useResource<PageType<Incident>>(
    (signal) =>
      api.get<PageType<Incident>>(
        "/api/v1/incidents",
        { status: status || undefined, limit: PAGE_SIZE, offset },
        signal,
      ),
    [status, offset],
  );

  const items = incidents.data?.items ?? [];

  return (
    <div className="space-y-6">
      <PageHeader
        title="Incidents"
        hint="Each one is a window, a symptom, and whatever the investigation concluded about it."
        action={
          can("incidents:write") && (
            <Button onClick={() => setComposing((value) => !value)}>
              {composing ? "Cancel" : "Open an incident"}
            </Button>
          )
        }
      />

      {composing && (
        <OpenIncidentForm
          onDone={() => {
            setComposing(false);
            incidents.reload();
          }}
        />
      )}

      <Card
        title="Queue"
        hint={`${incidents.data?.count ?? 0} total`}
        action={
          <div className="flex gap-1">
            {["", "open", "resolved"].map((value) => (
              <button
                key={value || "all"}
                onClick={() => {
                  setStatus(value);
                  setOffset(0);
                }}
                className={`rounded-full px-2.5 py-1 text-2xs transition ${
                  status === value
                    ? "bg-ink text-white"
                    : "bg-paper text-ink-muted hover:bg-paper-line"
                }`}
              >
                {value || "all"}
              </button>
            ))}
          </div>
        }
      >
        {incidents.initial ? (
          <Skeleton rows={4} />
        ) : incidents.error ? (
          <ErrorNote error={incidents.error} onRetry={incidents.reload} />
        ) : items.length === 0 ? (
          <Empty
            title="No incidents match"
            hint={
              status
                ? "Clear the filter to see everything."
                : "Open your first one above. An incident needs a time window and the services that are in trouble — everything else is inferred from telemetry."
            }
          />
        ) : (
          <>
            <Table head={["Incident", "Window", "Services", "Status", "Confirmed", "Opened"]}>
              {items.map((incident) => (
                <tr key={incident.incident_id} className="hover:bg-paper/60">
                  <Td>
                    <Link
                      href={`/incidents/${incident.incident_id}`}
                      className="font-medium text-brand hover:text-brand-deep"
                    >
                      {incident.title}
                    </Link>
                    <p className="mt-0.5 line-clamp-1 max-w-sm text-xs text-ink-muted">
                      {incident.symptom}
                    </p>
                  </Td>
                  <Td className="whitespace-nowrap text-xs text-ink-muted">
                    {windowRange(incident.window_start, incident.window_end)}
                  </Td>
                  <Td className="max-w-[12rem] break-anywhere text-xs">
                    {incident.affected_services.length
                      ? incident.affected_services.join(", ")
                      : "—"}
                  </Td>
                  <Td>
                    <Pill tone={statusTone(incident.status)}>{humanise(incident.status)}</Pill>
                  </Td>
                  <Td className="text-xs">
                    {incident.confirmed_cause_class ? (
                      // The human-verified answer, where one exists. This is the
                      // only real ground truth a deployment collects.
                      <span className="text-supports">
                        {humanise(incident.confirmed_cause_class)}
                        {incident.confirmed_service ? ` @ ${incident.confirmed_service}` : ""}
                      </span>
                    ) : (
                      <span className="text-ink-muted">—</span>
                    )}
                  </Td>
                  <Td className="whitespace-nowrap text-xs text-ink-muted">
                    {dateTime(incident.opened_at)}
                  </Td>
                </tr>
              ))}
            </Table>

            {(offset > 0 || incidents.data!.has_more) && (
              <div className="flex items-center justify-between border-t border-paper-line px-5 py-3">
                <Button
                  variant="secondary"
                  disabled={offset === 0}
                  onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
                >
                  Previous
                </Button>
                <span className="text-xs text-ink-muted">
                  {offset + 1}–{offset + items.length} of {incidents.data!.count}
                </span>
                <Button
                  variant="secondary"
                  disabled={!incidents.data!.has_more}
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

function OpenIncidentForm({ onDone }: { onDone: () => void }) {
  const now = new Date();
  const thirtyAgo = new Date(now.getTime() - 30 * 60_000);

  const [title, setTitle] = useState("");
  const [symptom, setSymptom] = useState("");
  const [services, setServices] = useState("");
  const [start, setStart] = useState(toLocalInput(thirtyAgo));
  const [end, setEnd] = useState(toLocalInput(now));
  const [investigate, setInvestigate] = useState(true);
  const { busy, error, run, clearError: clearError } = useAction();

  const submit = (event: React.FormEvent) => {
    event.preventDefault();
    void run("open", async () => {
      await api.post<IncidentWithInvestigation>("/api/v1/incidents", {
        title,
        symptom,
        window_start: new Date(start).toISOString(),
        window_end: new Date(end).toISOString(),
        affected_services: services
          .split(",")
          .map((value) => value.trim())
          .filter(Boolean),
        investigate,
      });
    }, onDone);
  };

  return (
    <Card
      title="Open an incident"
      hint="The investigation runs inline and comes back with the incident."
    >
      {error && <ErrorNote error={error} onDismiss={clearError} />}
      <form onSubmit={submit} className="grid gap-4 px-5 py-4 sm:grid-cols-2">
        <div className="sm:col-span-2">
          <Field label="Title">
            <input
              className={inputClass}
              value={title}
              onChange={(event) => setTitle(event.target.value)}
              placeholder="checkout failing"
              required
              minLength={3}
            />
          </Field>
        </div>

        <div className="sm:col-span-2">
          <Field label="Symptom" hint="What someone actually observed.">
            <textarea
              className={`${inputClass} min-h-[72px]`}
              value={symptom}
              onChange={(event) => setSymptom(event.target.value)}
              placeholder="customers are seeing 500s at checkout"
              required
              minLength={3}
            />
          </Field>
        </div>

        <Field label="Window start">
          <input
            className={inputClass}
            type="datetime-local"
            value={start}
            onChange={(event) => setStart(event.target.value)}
            required
          />
        </Field>

        <Field label="Window end">
          <input
            className={inputClass}
            type="datetime-local"
            value={end}
            onChange={(event) => setEnd(event.target.value)}
            required
          />
        </Field>

        <div className="sm:col-span-2">
          <Field
            label="Affected services"
            hint="Comma-separated. Triage widens to their dependencies automatically, so naming where you noticed the problem is enough."
          >
            <input
              className={inputClass}
              value={services}
              onChange={(event) => setServices(event.target.value)}
              placeholder="checkout-svc"
            />
          </Field>
        </div>

        <label className="flex items-center gap-2 text-xs text-ink-soft sm:col-span-2">
          <input
            type="checkbox"
            checked={investigate}
            onChange={(event) => setInvestigate(event.target.checked)}
            className="rounded border-paper-line"
          />
          Investigate immediately
        </label>

        <div className="sm:col-span-2">
          <Button type="submit" busy={busy === "open"}>
            {investigate ? "Open and investigate" : "Open incident"}
          </Button>
        </div>
      </form>
    </Card>
  );
}
