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

// --- chats ---------------------------------------------------------------------------

export type Params = Partial<
  Record<
    | "temperature"
    | "top_p"
    | "top_k"
    | "min_p"
    | "max_tokens"
    | "presence_penalty"
    | "frequency_penalty"
    | "repeat_penalty"
    | "seed",
    number | null
  >
>;

export interface ChatSummary {
  id: string;
  title: string;
  model_id: string | null;
  created_at: string;
  updated_at: string;
}

export interface MessageStats {
  status?: "streaming" | "done" | "stopped" | "error";
  finish_reason?: string;
  error?: string;
  prompt_tokens?: number;
  completion_tokens?: number;
  tok_per_s?: number;
  think_ms?: number | null;
  duration_ms?: number;
}

export interface ServerMessage {
  id: string;
  parent_id: string | null;
  role: "system" | "user" | "assistant" | "tool";
  content: string | { type: string; text?: string }[];
  reasoning: string | null;
  model_id: string | null;
  stats: MessageStats | null;
  created_at: string;
}

export interface ChatMeta {
  id: string;
  title: string;
  endpoint_id: string | null;
  model_id: string | null;
  system_prompt: string | null;
  params: Params;
  active_leaf_id: string | null;
  temporary: boolean;
  created_at: string;
  updated_at: string;
}

export interface ChatFull extends ChatMeta {
  messages: ServerMessage[];
  generating: boolean;
}

export interface ChatPatch {
  title?: string;
  endpoint_id?: string;
  model_id?: string;
  /** null resets to the app default. */
  system_prompt?: string | null;
  params?: Params | null;
  active_leaf_id?: string;
}

export interface Settings {
  system_prompt: string;
  params: Params;
  auto_title: boolean;
  confirm_temp_leave: boolean;
}

export const listChats = (q = "") =>
  apiGet<ChatSummary[]>(`/chats${q.trim() ? `?q=${encodeURIComponent(q.trim())}` : ""}`);
export const createChat = (
  input: {
    temporary?: boolean;
    endpoint_id?: string;
    model_id?: string;
  } & Pick<ChatPatch, "system_prompt" | "params">,
) => apiPost<ChatFull>("/chats", input);
export const getChat = (id: string) => apiGet<ChatFull>(`/chats/${id}`);
export const updateChat = (id: string, patch: ChatPatch) =>
  apiPatch<ChatMeta>(`/chats/${id}`, patch);
export const deleteChat = (id: string) => apiDelete(`/chats/${id}`);
export const deleteChats = (ids: string[]) =>
  apiPost<{ deleted: string[] }>("/chats/delete", { ids });
export const deleteAllChats = () =>
  request<{ deleted: number }>("DELETE", "/chats", { confirm: "delete all" });
export const keepChat = (id: string) => apiPost<ChatMeta>(`/chats/${id}/keep`);
export const stopChat = (id: string) => apiPost<{ stopped: boolean }>(`/chats/${id}/stop`);

export const getSettings = () => apiGet<Settings>("/settings");
export const putSettings = (patch: Partial<Settings>) =>
  request<Settings>("PUT", "/settings", patch);
