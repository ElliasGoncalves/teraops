// Small client for the TeraOps API: envelope handling, CSRF header, step-up header.

export interface FieldIssue {
  field: string;
  issue: string;
  message?: string;
}

export class ApiError extends Error {
  status: number;
  code: string;
  retryAfter?: number;
  details?: FieldIssue[];

  constructor(status: number, code: string, message: string, retryAfter?: number, details?: ApiError["details"]) {
    super(message);
    this.status = status;
    this.code = code;
    this.retryAfter = retryAfter;
    this.details = details;
  }
}

function readCookie(name: string): string {
  const match = document.cookie.split("; ").find((c) => c.startsWith(name + "="));
  return match ? decodeURIComponent(match.slice(name.length + 1)) : "";
}

export interface RequestOptions {
  method?: "GET" | "POST" | "PATCH" | "DELETE" | "PUT";
  body?: unknown;
  stepUpToken?: string;
  query?: Record<string, string | number | undefined>;
}

let onUnauthenticated: (() => void) | null = null;
export function setUnauthenticatedHandler(fn: (() => void) | null) {
  onUnauthenticated = fn;
}

async function call<T>(path: string, opts: RequestOptions = {}): Promise<{ data: T; next_cursor?: string | null }> {
  const method = opts.method ?? "GET";
  const headers: Record<string, string> = { Accept: "application/json" };
  if (opts.body !== undefined) headers["Content-Type"] = "application/json";
  if (method !== "GET") headers["X-CSRF-Token"] = readCookie("teraops_csrf");
  if (opts.stepUpToken) headers["X-Step-Up-Token"] = opts.stepUpToken;
  let url = path;
  if (opts.query) {
    const params = new URLSearchParams();
    for (const [k, v] of Object.entries(opts.query)) if (v !== undefined && v !== "") params.set(k, String(v));
    const qs = params.toString();
    if (qs) url += "?" + qs;
  }
  let resp: Response;
  try {
    resp = await fetch(url, {
      method,
      headers,
      credentials: "same-origin",
      body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
    });
  } catch {
    throw new ApiError(0, "NETWORK", "Cannot reach TeraOps. Check your connection.");
  }
  let payload: any = null;
  try {
    payload = await resp.json();
  } catch {
    payload = null;
  }
  if (!resp.ok) {
    const err = payload?.error ?? {};
    const retry = Number(resp.headers.get("Retry-After") ?? "") || undefined;
    const apiErr = new ApiError(resp.status, err.code ?? "ERROR", err.message ?? `Request failed (${resp.status})`, retry, err.details);
    if (apiErr.code === "UNAUTHENTICATED" && path !== "/v1/auth/login" && path !== "/v1/auth/step-up") {
      onUnauthenticated?.();
    }
    throw apiErr;
  }
  return payload ?? { data: null };
}

export const api = {
  get: async <T>(path: string, query?: RequestOptions["query"]) => (await call<T>(path, { query })).data,
  page: <T>(path: string, query?: RequestOptions["query"]) => call<T[]>(path, { query }),
  post: async <T>(path: string, body?: unknown, stepUpToken?: string) =>
    (await call<T>(path, { method: "POST", body: body ?? {}, stepUpToken })).data,
  patch: async <T>(path: string, body: unknown) => (await call<T>(path, { method: "PATCH", body })).data,
  del: async <T>(path: string, stepUpToken?: string) => (await call<T>(path, { method: "DELETE", stepUpToken })).data,
};

export async function stepUp(password: string, totpCode: string, action: string, target = ""): Promise<string> {
  const data = await api.post<{ step_up_token: string }>("/v1/auth/step-up", {
    password,
    totp_code: totpCode,
    action,
    target,
  });
  return data.step_up_token;
}

/** Field-level messages from a validation error, keyed by field path ("supply_per_kwh", "tags.0"). */
export function fieldErrors(err: unknown): Record<string, string> {
  const out: Record<string, string> = {};
  if (err instanceof ApiError && err.details) {
    for (const d of err.details) if (!(d.field in out)) out[d.field] = d.message || d.issue;
  }
  return out;
}

/** Empty or blank form text becomes null; anything else a number (NaN is left for the API to reject). */
export function numberOrNull(value: string): number | null {
  return value.trim() === "" ? null : Number(value);
}
