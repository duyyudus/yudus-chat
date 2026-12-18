/** Thin wrapper over fetch for the backend's JSON API under /api. */

export class ApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

/** Turns a non-2xx response into an ApiError carrying the backend's message. */
export async function errorFrom(res: Response): Promise<ApiError> {
  let message = res.statusText || `HTTP ${res.status}`;
  try {
    const body = (await res.json()) as { detail?: unknown };
    if (typeof body.detail === "string") message = body.detail;
    // FastAPI validation errors: [{msg, loc}, …]
    else if (Array.isArray(body.detail) && body.detail.length > 0) {
      const first = body.detail[0] as { msg?: unknown };
      if (typeof first.msg === "string") message = first.msg.replace(/^Value error, /, "");
    }
  } catch {
    // Not JSON: keep the status text.
  }
  return new ApiError(res.status, message);
}

async function request<T>(
  method: string,
  path: string,
  body?: unknown,
  init?: RequestInit,
): Promise<T> {
  const res = await fetch(`/api${path}`, {
    ...init,
    method,
    headers: {
      Accept: "application/json",
      ...(body !== undefined ? { "Content-Type": "application/json" } : {}),
      ...init?.headers,
    },
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  if (!res.ok) throw await errorFrom(res);
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

export const apiGet = <T>(path: string, init?: RequestInit) =>
  request<T>("GET", path, undefined, init);
export const apiPost = <T>(path: string, body?: unknown) => request<T>("POST", path, body ?? {});
export const apiPatch = <T>(path: string, body: unknown) => request<T>("PATCH", path, body);
export const apiDelete = (path: string) => request<void>("DELETE", path);

// --- types ---------------------------------------------------------------------------

export interface Health {
  status: "ok";
  version: string;
}

export interface Endpoint {
  id: string;
  name: string;
  base_url: string;
  has_api_key: boolean;
  enabled: boolean;
  kind: string;
  sort: number;
  created_at: string;
}

export interface EndpointInput {
  name?: string;
  base_url?: string;
  /** Omit to keep the saved key; "" clears it. */
  api_key?: string;
  enabled?: boolean;
}

export interface ModelInfo {
  id: string;
  context_len: number | null;
  vision: boolean | null;
  hidden: boolean;
}

export interface Discovery {
  ok: boolean;
  latency_ms: number | null;
  server: string | null;
  error: string | null;
  models: ModelInfo[];
}

export interface EndpointModels extends Partial<Discovery> {
  endpoint: Endpoint;
  status: "online" | "offline" | "disabled";
  models: ModelInfo[];
}

// --- calls ---------------------------------------------------------------------------

export const getHealth = (signal?: AbortSignal) => apiGet<Health>("/health", { signal });

export const listModels = (refresh = false) =>
  apiGet<EndpointModels[]>(`/models${refresh ? "?refresh=1" : ""}`);

export const createEndpoint = (input: EndpointInput & { name: string; base_url: string }) =>
  apiPost<Endpoint>("/endpoints", input);
export const updateEndpoint = (id: string, input: EndpointInput) =>
  apiPatch<Endpoint>(`/endpoints/${id}`, input);
export const deleteEndpoint = (id: string) => apiDelete(`/endpoints/${id}`);
export const testEndpoint = (id: string) => apiPost<Discovery>(`/endpoints/${id}/test`);
