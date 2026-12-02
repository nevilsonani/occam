"use client";

/**
 * Sign in, or create a workspace.
 *
 * The readiness strip is deliberate: the most common first-run failure is the
 * API not being up, and "The API is not reachable" with the URL it tried is a
 * far better experience than a login form that silently does nothing.
 */

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";

import { useSession } from "@/components/session";
import { Button, Field, inputClass } from "@/components/ui";
import { ApiError, API_BASE_URL, api } from "@/lib/api";
import type { Readiness } from "@/lib/types";

export default function LoginPage() {
  const router = useRouter();
  const { signIn, register, user, loading } = useSession();

  const [mode, setMode] = useState<"signin" | "register">("signin");
  const [workspace, setWorkspace] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<ApiError | null>(null);
  const [busy, setBusy] = useState(false);
  const [readiness, setReadiness] = useState<Readiness | null>(null);
  const [apiReachable, setApiReachable] = useState<boolean | null>(null);

  useEffect(() => {
    if (!loading && user) router.replace("/");
  }, [loading, user, router]);

  useEffect(() => {
    const controller = new AbortController();
    void (async () => {
      try {
        setReadiness(await api.anonymousGet<Readiness>("/ready", controller.signal));
        setApiReachable(true);
      } catch {
        if (!controller.signal.aborted) setApiReachable(false);
      }
    })();
    return () => controller.abort();
  }, []);

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      if (mode === "register") {
        await register(workspace, email, password);
      } else {
        await signIn(email, password);
      }
      router.replace("/");
    } catch (caught) {
      setError(
        caught instanceof ApiError
          ? caught
          : new ApiError(0, {
              code: "unknown_error",
              message: "Something went wrong.",
              details: {},
              correlation_id: null,
            }),
      );
    } finally {
      setBusy(false);
    }
  };

  return (
    <main className="flex min-h-screen">
      <section className="hidden flex-1 flex-col justify-between bg-ink p-10 text-white lg:flex">
        <div className="flex items-center gap-2.5">
          <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-brand text-sm font-bold">
            O
          </span>
          <span className="text-sm font-semibold">Occam</span>
        </div>

        <div className="max-w-lg">
          <h1 className="text-3xl font-semibold leading-tight tracking-tight">
            The simplest explanation that survives falsification.
          </h1>
          <p className="mt-4 text-sm leading-relaxed text-white/65">
            Occam reads your telemetry, forms hypotheses about why a service failed,
            gathers evidence for and against each one, and tries to disprove its own
            leading theory before it will commit to an answer.
          </p>

          <dl className="mt-8 space-y-4">
            {[
              [
                "Every claim is checkable",
                "A finding carries the tool call that produced it. One button re-runs them all.",
              ],
              [
                "Falsification, not just confirmation",
                "A hypothesis must survive a disproof attempt before the run may stop.",
              ],
              [
                "It says when it does not know",
                "Inconclusive is a first-class answer, and the system is measured on getting it right.",
              ],
            ].map(([term, detail]) => (
              <div key={term}>
                <dt className="text-sm font-medium text-white">{term}</dt>
                <dd className="mt-0.5 text-[13px] leading-relaxed text-white/55">{detail}</dd>
              </div>
            ))}
          </dl>
        </div>

        <p className="text-[11px] text-white/40">
          {apiReachable === null
            ? "checking api…"
            : apiReachable && readiness
              ? `api ${readiness.database === "ok" ? "ok" : readiness.database} · engines ${readiness.engines_available.join(", ") || "none"}`
              : "api unreachable"}
        </p>
      </section>

      <section className="flex flex-1 items-center justify-center px-6 py-12">
        <div className="w-full max-w-sm">
          <h2 className="text-lg font-semibold text-ink">
            {mode === "signin" ? "Sign in" : "Create a workspace"}
          </h2>
          <p className="mt-1 text-sm text-ink-muted">
            {mode === "signin"
              ? "Use your workspace credentials."
              : "You will be its first administrator."}
          </p>

          {apiReachable === false && (
            <div className="mt-5 rounded-lg border border-refutes/25 bg-refutes-wash px-4 py-3">
              <p className="text-sm font-medium text-refutes">The API is not reachable.</p>
              <p className="mt-1 font-mono text-[11px] text-refutes/80">{API_BASE_URL}</p>
              <p className="mt-1.5 text-[11px] text-refutes/80">
                Start it with <code className="font-mono">occam serve</code>, or point{" "}
                <code className="font-mono">NEXT_PUBLIC_API_BASE_URL</code> at the right
                host.
              </p>
            </div>
          )}

          {error && (
            <div className="mt-5 rounded-lg border border-refutes/25 bg-refutes-wash px-4 py-3">
              <p className="text-sm font-medium text-refutes">{error.message}</p>
              {error.correlationId && (
                <p className="mt-1 font-mono text-[11px] text-refutes/80">
                  {error.correlationId}
                </p>
              )}
            </div>
          )}

          <form onSubmit={submit} className="mt-6 space-y-4">
            {mode === "register" && (
              <Field label="Workspace name">
                <input
                  className={inputClass}
                  value={workspace}
                  onChange={(event) => setWorkspace(event.target.value)}
                  placeholder="Acme Platform"
                  required
                  minLength={2}
                />
              </Field>
            )}

            <Field label="Email">
              <input
                className={inputClass}
                type="email"
                value={email}
                onChange={(event) => setEmail(event.target.value)}
                placeholder="sre@company.com"
                required
                autoComplete="username"
              />
            </Field>

            <Field
              label="Password"
              hint={mode === "register" ? "At least 10 characters." : undefined}
            >
              <input
                className={inputClass}
                type="password"
                value={password}
                onChange={(event) => setPassword(event.target.value)}
                placeholder="••••••••••••"
                required
                minLength={mode === "register" ? 10 : 1}
                autoComplete={mode === "register" ? "new-password" : "current-password"}
              />
            </Field>

            <Button type="submit" busy={busy} className="w-full py-2">
              {mode === "signin" ? "Sign in" : "Create workspace"}
            </Button>
          </form>

          <button
            onClick={() => {
              setMode(mode === "signin" ? "register" : "signin");
              setError(null);
            }}
            className="mt-4 text-xs text-brand hover:text-brand-deep"
          >
            {mode === "signin"
              ? "No workspace yet? Create one"
              : "Already have a workspace? Sign in"}
          </button>

          <p className="mt-6 text-[11px] leading-relaxed text-ink-muted">
            Sessions are token-based and held in this tab only. Repeated failed attempts
            are rate limited per address.
          </p>
        </div>
      </section>
    </main>
  );
}
