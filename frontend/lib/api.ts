/**
 * The API client.
 *
 * Three decisions worth stating:
 *
 * 1. **Tokens live in `sessionStorage`, not a cookie.** The API is stateless
 *    and takes a bearer header, so the browser never attaches credentials
 *    automatically — which removes CSRF as a category rather than mitigating
 *    it. `sessionStorage` over `localStorage` means closing the tab ends the
 *    session.
 *
 * 2. **One error type.** Every failure arrives as an `ApiError` carrying the
 *    server's stable `code` and the correlation id, so a screen can branch on
 *    the code and a bug report can quote the id.
 *
 * 3. **Every request takes an `AbortSignal`.** Navigating away mid-load must
 *    not leave a stale response to overwrite fresh state.
 */

import type { ApiErrorBody } from "./types";

/**
 * Deliberately not exported.
 *
 * The component layer has no legitimate reason to hold the API host, and every
 * time it could, it ended up rendered — in an error panel, in a settings row,
 * in a copyable `curl` example. Keeping it module-private means a future screen
 * cannot print it without first making that choice explicit here.
 */
const API_BASE_URL =
  process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000";

const ACCESS_KEY = "occam.access";
const REFRESH_KEY = "occam.refresh";

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly details: Record<string, unknown>;
  readonly correlationId: string | null;

  constructor(status: number, body: ApiErrorBody) {
    super(body.message);
    this.name = "ApiError";
    this.status = status;
    this.code = body.code;
    this.details = body.details ?? {};
    this.correlationId = body.correlation_id;
  }

  /** True when the right response is to send the operator back to login. */
  get isAuthFailure(): boolean {
    return this.status === 401;
  }
}

function storage(): Storage | null {
  // Null during server rendering, and in a browser where storage is blocked.
  if (typeof window === "undefined") return null;
  try {
    return window.sessionStorage;
  } catch {
    return null;
  }
}

export function getAccessToken(): string | null {
  return storage()?.getItem(ACCESS_KEY) ?? null;
}

export function setTokens(tokens: { access_token: string; refresh_token: string }): void {
  const store = storage();
  store?.setItem(ACCESS_KEY, tokens.access_token);
  store?.setItem(REFRESH_KEY, tokens.refresh_token);
}

export function clearTokens(): void {
  const store = storage();
  store?.removeItem(ACCESS_KEY);
  store?.removeItem(REFRESH_KEY);
}

export function isSignedIn(): boolean {
  return getAccessToken() !== null;
}

interface RequestOptions {
  method?: string;
  body?: unknown;
  params?: Record<string, string | number | boolean | undefined>;
  signal?: AbortSignal;
  anonymous?: boolean;
}

async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const { method = "GET", body, params, signal, anonymous = false } = options;

  const url = new URL(path, API_BASE_URL);
  for (const [key, value] of Object.entries(params ?? {})) {
    if (value !== undefined && value !== "") url.searchParams.set(key, String(value));
  }

  const headers: Record<string, string> = { Accept: "application/json" };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (!anonymous) {
    const token = getAccessToken();
    if (token) headers.Authorization = `Bearer ${token}`;
  }

  let response: Response;
  try {
    response = await fetch(url.toString(), {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      signal,
    });
  } catch (caught) {
    // An aborted request is not a failure; it is the caller changing its mind.
    if (caught instanceof DOMException && caught.name === "AbortError") throw caught;
    throw new ApiError(0, {
      code: "network_error",
      // No address in the message. The host is infrastructure, and the console
      // is a place an outside browser lands; the operator who needs the URL can
      // read it from the network tab, where it is already visible to them and
      // only to them.
      message: "Cannot reach the API.",
      details: {},
      correlation_id: null,
    });
  }

  if (response.status === 204) return undefined as T;

  const text = await response.text();
  let payload: unknown = null;
  if (text) {
    try {
      payload = JSON.parse(text);
    } catch {
      payload = null;
    }
  }

  if (!response.ok) {
    const envelope = (payload as { error?: ApiErrorBody } | null)?.error;
    throw new ApiError(
      response.status,
      envelope ?? {
        code: "unexpected_error",
        message: response.statusText || "The request failed.",
        details: {},
        correlation_id: response.headers.get("X-Correlation-ID"),
      },
    );
  }

  return payload as T;
}

export const api = {
  get: <T>(path: string, params?: RequestOptions["params"], signal?: AbortSignal) =>
    request<T>(path, { params, signal }),

  post: <T>(path: string, body?: unknown, signal?: AbortSignal) =>
    request<T>(path, { method: "POST", body, signal }),

  put: <T>(path: string, body?: unknown, signal?: AbortSignal) =>
    request<T>(path, { method: "PUT", body, signal }),

  /** For login and register, which must not send a stale token. */
  anonymousPost: <T>(path: string, body?: unknown) =>
    request<T>(path, { method: "POST", body, anonymous: true }),

  anonymousGet: <T>(path: string, signal?: AbortSignal) =>
    request<T>(path, { anonymous: true, signal }),
};
