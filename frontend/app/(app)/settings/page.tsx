"use client";

/**
 * Workspace settings: who you are, what you may do, and API keys.
 *
 * The scope list is rendered from `/auth/me` rather than from a copy of the
 * role table in the client. The server computes effective scopes by
 * intersecting the role with any grants, and a client that recomputed them
 * would eventually disagree with it — showing a button the API refuses.
 */

import { useState } from "react";

import { useSession } from "@/components/session";
import {
  Button,
  Card,
  ErrorNote,
  Field,
  PageHeader,
  Pill,
  Table,
  Td,
  inputClass,
} from "@/components/ui";
import { api } from "@/lib/api";
import { dateTime, humanise } from "@/lib/format";
import type { ApiKeyCreated, Readiness } from "@/lib/types";
import { useAction, useResource } from "@/lib/use-resource";

const ROLES = ["viewer", "responder", "sre", "admin"];

export default function SettingsPage() {
  const { user, can } = useSession();
  const readiness = useResource<Readiness>((signal) =>
    api.get<Readiness>("/ready", undefined, signal),
  );

  return (
    <div className="space-y-6">
      <PageHeader
        title="Settings"
        hint="Who you are, what this deployment is running, and credentials for services."
      />

      <div className="grid gap-6 lg:grid-cols-2">
        <Card title="Your access" hint="Exactly what the server enforces.">
          <dl className="divide-y divide-paper-line-soft">
            {[
              ["Name", user?.name || "—"],
              ["Email", user?.email || "—"],
              ["Role", humanise(user?.role)],
              ["Credential", humanise(user?.kind)],
              ["Workspace", user?.tenant_id || "—"],
            ].map(([label, value]) => (
              <div key={label} className="flex items-baseline justify-between gap-4 px-5 py-2.5">
                <dt className="text-2xs font-semibold uppercase tracking-wide text-ink-muted">
                  {label}
                </dt>
                <dd className="truncate font-mono text-xs text-ink-soft">{value}</dd>
              </div>
            ))}
          </dl>

          <div className="border-t border-paper-line px-5 py-4">
            <p className="text-2xs font-semibold uppercase tracking-wide text-ink-muted">
              Effective scopes ({user?.scopes.length ?? 0})
            </p>
            <div className="mt-2 flex flex-wrap gap-1.5">
              {(user?.scopes ?? []).map((scope) => (
                <span
                  key={scope}
                  className="rounded bg-paper px-1.5 py-0.5 font-mono text-2xs text-ink-soft"
                >
                  {scope}
                </span>
              ))}
            </div>
            <p className="mt-2.5 text-2xs leading-relaxed text-ink-muted">
              A credential&apos;s scopes are its role&apos;s set intersected with any
              grants — they narrow, never widen. If they unioned, minting a key would be
              a way to grant yourself anything.
            </p>
          </div>
        </Card>

        <Card title="Deployment" hint="What this instance is actually running.">
          {readiness.error ? (
            <ErrorNote error={readiness.error} onRetry={readiness.reload} />
          ) : (
            <>
              <dl className="divide-y divide-paper-line-soft">
                {/* No "API base" row. The address this console talks to is
                    infrastructure, not deployment information a reader needs. */}
                <Row label="Status" value={readiness.data?.status ?? "…"} />
                <Row label="Database" value={readiness.data?.database ?? "…"} />
                <Row
                  label="Configured engine"
                  value={readiness.data?.reasoning_engine ?? "…"}
                />
                <Row
                  label="Engines reachable"
                  value={readiness.data?.engines_available.join(", ") || "…"}
                />
              </dl>

              <div className="border-t border-paper-line px-5 py-4">
                {/* Nothing is asserted until readiness has actually answered.
                    The optional-chain default previously fell through to the
                    "a model engine is configured" branch while loading, which
                    stated something false about the deployment. */}
                {!readiness.data ? (
                  <p className="text-2xs text-ink-muted">
                    Checking what this deployment is running…
                  </p>
                ) : readiness.data.reasoning_engine === "deterministic" ? (
                  <p className="text-2xs leading-relaxed text-ink-muted">
                    Running the <strong>deterministic</strong> engine: explicit rules over
                    statistical signals. No API key needed, and it is also the baseline
                    the evaluation measures every other engine against. A model engine
                    runs alongside it and falls back to it on timeout or malformed output.
                  </p>
                ) : (
                  <p className="text-2xs leading-relaxed text-ink-muted">
                    A model engine is configured. The list above shows which engines
                    actually answer a health check — if the configured one is missing,
                    this deployment is silently serving the deterministic baseline.
                  </p>
                )}

                {(readiness.data?.configuration_problems.length ?? 0) > 0 && (
                  <ul className="mt-3 space-y-1">
                    {readiness.data!.configuration_problems.map((problem) => (
                      <li key={problem} className="text-2xs text-caution">
                        · {problem}
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            </>
          )}
        </Card>
      </div>

      {can("apikeys:manage") && <ApiKeyPanel />}
    </div>
  );
}

function Row({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex items-baseline justify-between gap-4 px-5 py-2.5">
      <dt className="text-2xs font-semibold uppercase tracking-wide text-ink-muted">
        {label}
      </dt>
      <dd className="truncate font-mono text-xs text-ink-soft">{value}</dd>
    </div>
  );
}

function ApiKeyPanel() {
  const [name, setName] = useState("");
  const [role, setRole] = useState("viewer");
  const [created, setCreated] = useState<ApiKeyCreated | null>(null);
  const [copied, setCopied] = useState(false);
  const { busy, error, run, clearError: clearError } = useAction();

  const mint = (event: React.FormEvent) => {
    event.preventDefault();
    void run("mint", async () => {
      setCreated(await api.post<ApiKeyCreated>("/api/v1/auth/api-keys", { name, role }));
      setName("");
      setCopied(false);
    });
  };

  return (
    <Card
      title="API keys"
      hint="For log shippers, CI hooks and anything else that ingests telemetry."
    >
      {error && <ErrorNote error={error} onDismiss={clearError} />}

      <form onSubmit={mint} className="grid gap-3 px-5 py-4 sm:grid-cols-3">
        <div className="sm:col-span-1">
          <Field label="Name">
            <input
              className={inputClass}
              value={name}
              onChange={(event) => setName(event.target.value)}
              placeholder="log shipper"
              required
            />
          </Field>
        </div>
        <div className="sm:col-span-1">
          <Field label="Role" hint="A key can never outrank you.">
            <select
              className={inputClass}
              value={role}
              onChange={(event) => setRole(event.target.value)}
            >
              {ROLES.map((value) => (
                <option key={value} value={value}>
                  {humanise(value)}
                </option>
              ))}
            </select>
          </Field>
        </div>
        <div className="flex items-end">
          <Button type="submit" busy={busy === "mint"} className="w-full py-2">
            Mint key
          </Button>
        </div>
      </form>

      {created && (
        <div className="mx-5 mb-5 rounded-lg border border-caution/30 bg-caution-wash px-4 py-3">
          <p className="text-xs font-medium text-caution">
            Copy this now — it is shown once and never again.
          </p>
          <p className="mt-1.5 text-2xs text-caution/80">
            Only a hash is stored, so there is no endpoint that could return it.
          </p>
          <div className="mt-2 flex items-center gap-2">
            <code className="flex-1 break-all rounded bg-white px-2.5 py-1.5 font-mono text-2xs text-ink">
              {created.secret}
            </code>
            <Button
              variant="secondary"
              onClick={() => {
                void navigator.clipboard.writeText(created.secret);
                setCopied(true);
              }}
            >
              {copied ? "Copied" : "Copy"}
            </Button>
          </div>
        </div>
      )}

      <div className="border-t border-paper-line-soft">
        <Table head={["Usage"]}>
          <tr>
            <Td>
              <p className="text-xs text-ink-muted">
                Send it as a header on every request, against your own API host:
              </p>
              {/* `$OCCAM_API` rather than the real host. Whoever runs this already
                  knows the address; printing it here only publishes it to
                  everyone else who opens the page. */}
              <pre className="mt-2 overflow-x-auto rounded-lg bg-rail px-3.5 py-3 font-mono text-2xs leading-[1.7] text-paper">
                {`curl -X POST "$OCCAM_API/api/v1/telemetry/logs" \\
  -H "X-API-Key: ock_..." \\
  -H "Content-Type: application/json" \\
  -d '{"lines":[{"service":"checkout-svc","timestamp":"...","severity":"ERROR","message":"..."}]}'`}
              </pre>
              <p className="mt-2 text-2xs text-ink-muted">
                A <Pill tone="neutral">viewer</Pill> key can read but not ingest. Telemetry
                ingest needs <code className="font-mono">telemetry:ingest</code>, which{" "}
                <Pill tone="neutral">sre</Pill> and above hold.
              </p>
              {created && (
                <p className="mt-2 text-2xs text-ink-muted">
                  Created {dateTime(created.created_at)}.
                </p>
              )}
            </Td>
          </tr>
        </Table>
      </div>
    </Card>
  );
}
