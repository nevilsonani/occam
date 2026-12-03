"use client";

/**
 * Sign in, or create a workspace.
 *
 * The page stays quiet when the API is healthy. It speaks up only when the API
 * cannot be reached, because the most common first-run failure is the API not
 * being up, and naming the address it tried beats a form that silently does
 * nothing.
 */

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";

import { useSession } from "@/components/session";
import { Button, Field, Icon, inputClass } from "@/components/ui";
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
  const [apiReachable, setApiReachable] = useState<boolean | null>(null);

  useEffect(() => {
    if (!loading && user) router.replace("/");
  }, [loading, user, router]);

  useEffect(() => {
    const controller = new AbortController();
    void (async () => {
      try {
        await api.anonymousGet<Readiness>("/ready", controller.signal);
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
      <section className="on-rail relative hidden flex-1 flex-col justify-between overflow-hidden bg-rail p-10 text-white lg:flex">
        {/* One soft light source behind the headline. A single authored
            moment, not an effect applied to every element. */}
        <div
          aria-hidden
          className="pointer-events-none absolute -left-40 top-1/4 h-[34rem] w-[34rem] rounded-full bg-brand/20 blur-[120px]"
        />

        <div className="relative flex items-center gap-2.5">
          <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-brand text-xs font-bold shadow-[inset_0_1px_0_0_rgb(255_255_255_/_0.2)]">
            O
          </span>
          <span className="text-sm font-semibold tracking-[-0.011em]">Occam</span>
        </div>

        <div className="relative max-w-xl">
          <h1 className="text-balance text-3xl font-semibold leading-[1.15] tracking-[-0.026em]">
            The simplest explanation that survives falsification.
          </h1>
          <p className="mt-4 max-w-measure text-base leading-relaxed text-white/60">
            Occam reads your telemetry, forms hypotheses about why a service failed,
            gathers evidence for and against each one, and tries to disprove its own
            leading theory before it will commit to an answer.
          </p>

          <dl className="mt-9 space-y-5 border-l border-white/10 pl-5">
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
                <dd className="mt-1 max-w-measure text-sm leading-relaxed text-white/50">
                  {detail}
                </dd>
              </div>
            ))}
          </dl>
        </div>

        <p className="relative text-2xs text-white/30">
          Evidence-grounded incident root-cause analysis.
        </p>
      </section>

      <section className="flex flex-1 items-center justify-center px-6 py-12">
        <div className="w-full max-w-sm animate-rise-in">
          {/* The mark appears here only on narrow viewports, where the rail
              that normally carries it is hidden. */}
          <div className="mb-7 flex items-center gap-2.5 lg:hidden">
            <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-brand text-xs font-bold text-white">
              O
            </span>
            <span className="text-sm font-semibold tracking-[-0.011em] text-ink">Occam</span>
          </div>

          <h2 className="text-xl font-semibold tracking-[-0.016em] text-ink">
            {mode === "signin" ? "Sign in" : "Create a workspace"}
          </h2>
          <p className="mt-1.5 text-sm text-ink-muted">
            {mode === "signin"
              ? "Use your workspace credentials."
              : "You will be its first administrator."}
          </p>

          {apiReachable === false && (
            <div className="animate-rise-in mt-5 flex items-start gap-2.5 rounded-lg border border-refutes/25 bg-refutes-wash px-4 py-3.5">
              <Icon name="incident" className="mt-px h-4 w-4 text-refutes" />
              <div className="min-w-0">
                <p className="text-sm font-medium text-refutes">The API is not reachable.</p>
                <p className="mt-1 break-anywhere font-mono text-2xs text-refutes/75">
                  {API_BASE_URL}
                </p>
                <p className="mt-1.5 text-xs leading-relaxed text-refutes/75">
                  Nothing answered at that address. Signing in will not work until it
                  does — contact whoever operates this deployment.
                </p>
              </div>
            </div>
          )}

          {error && (
            <div className="animate-rise-in mt-5 flex items-start gap-2.5 rounded-lg border border-refutes/25 bg-refutes-wash px-4 py-3.5">
              <Icon name="incident" className="mt-px h-4 w-4 text-refutes" />
              <div className="min-w-0">
                <p className="text-sm font-medium text-refutes">{error.message}</p>
                {error.correlationId && (
                  <p className="mt-1 break-anywhere font-mono text-2xs text-refutes/75">
                    {error.correlationId}
                  </p>
                )}
              </div>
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
        </div>
      </section>
    </main>
  );
}
