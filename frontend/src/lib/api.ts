/** Thin wrapper over fetch for the backend's JSON API under /api. */

export class ApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

/** Whether the backend said no to what was sent. A 409 doesn't tell: it may have it already. */
export const isRefusal = (e: unknown): boolean =>
  e instanceof ApiError && e.status < 500 && e.status !== 409;

/** Whether the backend said for certain that nothing was saved: another error from 500 on may have
 *  come after that. */
export const isNotSaved = (e: unknown): e is ApiError =>
  e instanceof ApiError && (e.status < 500 || e.status === 507);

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
export const apiPost = <T>(path: string, body?: unknown, init?: RequestInit) =>
  request<T>("POST", path, body ?? {}, init);
export const apiPatch = <T>(path: string, body: unknown, init?: RequestInit) =>
  request<T>("PATCH", path, body, init);
export const apiDelete = (path: string) => request<void>("DELETE", path);

// --- types ---------------------------------------------------------------------------

export interface Health {
  status: "ok";
  version: string;
  /** Commit count and hash, like "120 (b29714d)"; null when unknown. */
  build: string | null;
}

export interface Endpoint {
  id: string;
  name: string;
  /** `name` is made from the server software and address, and follows them. */
  auto_name: boolean;
  base_url: string;
  has_api_key: boolean;
  enabled: boolean;
  kind: string;
  sort: number;
  created_at: string;
  /** The models to offer; empty: all of them. */
  models: string[];
}

export interface EndpointInput {
  /** Empty: named automatically. */
  name?: string;
  base_url?: string;
  /** Omit to keep the saved key; "" clears it. */
  api_key?: string;
  enabled?: boolean;
  kind?: EndpointKind;
  models?: string[];
}

export type EndpointKind =
  "auto" | "llamacpp" | "lmstudio" | "ollama" | "vllm" | "tabbyapi" | "generic";

export interface ModelCaps {
  tools: boolean | null;
  vision: boolean | null;
  reasoning: boolean | null;
}

export interface DetectedModel extends ModelCaps {
  context_len: number | null;
  hidden: boolean;
}

/** What the user set for a model; null / missing fields mean "as detected". */
export interface ModelOverride {
  hidden: boolean | null;
  context_len: number | null;
  caps: Partial<Record<keyof ModelCaps, boolean>>;
  params: Params & {
    extra_body?: Record<string, unknown>;
    text_tool_calls?: boolean;
    /** Added to the system prompt of every chat with this model. */
    instructions?: string;
  };
}

/** A model as the app uses it: detected values with the override on top. */
export interface ModelInfo extends DetectedModel {
  id: string;
  /** LM Studio, TabbyAPI: "loaded" / "not-loaded". */
  state?: string | null;
  detected?: DetectedModel;
  override?: ModelOverride | null;
}

export interface Discovery {
  ok: boolean;
  latency_ms: number | null;
  server: string | null;
  kind?: string | null;
  error: string | null;
  models: ModelInfo[];
}

export interface ScanResult {
  base_url: string;
  port: number;
  server: string;
  models: string[];
  needs_key: boolean;
  added: boolean;
}

export interface EndpointModels extends Partial<Discovery> {
  endpoint: Endpoint;
  status: "online" | "offline" | "disabled";
  models: ModelInfo[];
  /** Models chosen for the endpoint that the server doesn't list. */
  unlisted?: string[];
}

// --- calls ---------------------------------------------------------------------------

export const getHealth = (signal?: AbortSignal) => apiGet<Health>("/health", { signal });

export const listModels = (refresh = false) =>
  apiGet<EndpointModels[]>(`/models${refresh ? "?refresh=1" : ""}`);

export const createEndpoint = (input: EndpointInput & { base_url: string }) =>
  apiPost<Endpoint>("/endpoints", input);
export const updateEndpoint = (id: string, input: EndpointInput) =>
  apiPatch<Endpoint>(`/endpoints/${id}`, input);
export const deleteEndpoint = (id: string) => apiDelete(`/endpoints/${id}`);
export const testEndpoint = (id: string) => apiPost<Discovery>(`/endpoints/${id}/test`);
/** The models of a server that isn't added yet. */
export const modelsAt = (base_url: string, api_key?: string) =>
  apiPost<Discovery>("/endpoints/models", { base_url, api_key });
export const scanEndpoints = () => apiPost<{ found: ScanResult[] }>("/endpoints/scan");

export const putModelOverride = (
  endpointId: string,
  modelId: string,
  override: Partial<ModelOverride>,
) =>
  request<{ override: ModelOverride | null }>(
    "PUT",
    `/models/${endpointId}/${modelId.split("/").map(encodeURIComponent).join("/")}`,
    override,
  );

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
> & {
  /** Thinking switch for this chat; missing means "auto" (nothing sent). */
  think?: ThinkMode;
};

export type ThinkMode = "auto" | "on" | "off";

/** A file attached to a user message, as its content part keeps it. */
export interface AttachmentMeta {
  type: "attachment";
  id: string;
  name: string;
  mime: string;
  size: number;
}

/** The skill the user picked for a message with `/name`, as the model got it. */
export interface PickedSkill {
  type: "skill";
  name: string;
  text: string;
}

export type ContentPart = { type: "text"; text?: string } | AttachmentMeta | PickedSkill;

export interface ChatSummary {
  id: string;
  title: string;
  model_id: string | null;
  pinned: boolean;
  /** A reply is being written, and whether it waits for the user to allow a tool. */
  generating: boolean;
  /** That reply. */
  generating_id: string | null;
  needs_approval: boolean;
  created_at: string;
  updated_at: string;
}

/** About how many tokens each part of the context takes. A part that takes none is left out.
 * `fixed` is `system` and `tools` together, for older replies, where only the sum is known,
 * or not even that (0). */
export type ContextParts = Partial<
  Record<"fixed" | "system" | "tools" | "messages" | "summary" | "replies" | "tool_calls", number>
>;

export interface MessageStats {
  status?: "streaming" | "done" | "stopped" | "error";
  finish_reason?: string;
  error?: string;
  prompt_tokens?: number;
  completion_tokens?: number;
  tok_per_s?: number;
  /** How much of the context the conversation fills after this reply. */
  context_tokens?: number;
  context_parts?: ContextParts;
  think_ms?: number | null;
  duration_ms?: number;
  /** Older tool results left out of the request because the conversation didn't fit. */
  context_trimmed?: number;
  /** The older part of the conversation (and the reply's first `rounds`) as the model sees it from
   * this reply on: a summary, because all of it didn't fit. */
  compaction?: Compaction & { rounds: number };
  /** The picked folder the reply worked in, "" for the chat's own; not known for older ones. */
  folder?: string;
  /** The user undid this reply's file changes: when, and which files it had changed. */
  undone?: { at: string; files: string[] };
  /** Copied from another chat, which has what undo needs. */
  forked?: boolean;
  /** A user message marked in the navigation rail. */
  bookmarked?: boolean;
}

export type ToolCallStatus =
  /** Asked for, but not started: other calls go first. */
  | "queued"
  | "running"
  | "needs_approval"
  | "done"
  | "error"
  | "skipped"
  | "cancelled"
  /** Cut off while it ran: it may have done part of its work, or all of it. */
  | "unknown";

/** One finished (or cancelled) tool call, as saved with the reply. */
export interface ServerToolCall {
  id: string;
  name: string;
  arguments: unknown;
  status: ToolCallStatus;
  ok?: boolean;
  summary?: string;
  meta?: Record<string, unknown>;
  started_at?: number;
  duration_ms?: number;
  cached?: boolean;
}

/** A tool round of a reply: the text written before its calls, and the calls. */
export interface ServerRound {
  content: string;
  reasoning: string | null;
  think_ms: number | null;
  calls: ServerToolCall[];
}

export interface ServerMessage {
  id: string;
  parent_id: string | null;
  role: "system" | "user" | "assistant" | "tool";
  content: string | ContentPart[];
  reasoning: string | null;
  tool_calls?: ServerRound[] | null;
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
  /** Tool name → on/off for this chat; null means every tool's default. */
  tools: ToolSwitches | null;
  /** Skill name → on/off for this chat; skills not listed follow Settings. */
  skills: ToolSwitches | null;
  /** Tools that run without asking in this chat; "auto:<name>": the model decides which calls ask. */
  allow_tools: string[];
  active_leaf_id: string | null;
  pinned: boolean;
  /** The folder on the computer the user picked; null: a saved chat works in its own. */
  work_dir: string | null;
  temporary: boolean;
  created_at: string;
  updated_at: string;
  /** Which of two answers about the chat is newer: the one with the higher `n`. After a restart
   *  (another `run`) that begins anew. */
  as_of?: { run: string; n: number };
  /** The questions about tool calls that were open then. */
  asking?: { id: string; always_id: string }[];
}

export interface ChatFull extends ChatMeta {
  messages: ServerMessage[];
  generating: boolean;
  /** The reply being written. */
  generating_id?: string | null;
  /** What that reply was sent for: the `new_id` of the request. */
  generating_for?: string | null;
  /** A reply is about to be written: `messages` may lack it, or what it is to. */
  preparing?: boolean;
}

export interface ChatPatch {
  /** Numbers a client's changes: the backend leaves out one that comes after a later one. */
  edit?: { by: string; n: number };
  title?: string;
  endpoint_id?: string;
  model_id?: string;
  /** null resets to the app default. */
  system_prompt?: string | null;
  params?: Params | null;
  tools?: ToolSwitches | null;
  /** null makes every skill follow Settings. */
  skills?: ToolSwitches | null;
  /** null clears the list. */
  allow_tools?: null;
  /** Tools to take out of it, however it is by then. */
  ask_tools?: string[];
  /** Tools to add to it, likewise. */
  permit_tools?: string[];
  active_leaf_id?: string;
  /** With active_leaf_id, which counts only if the chat has no message newer than this. */
  newest_id?: string;
  pinned?: boolean;
  /** null goes back to the chat's own folder. */
  work_dir?: string | null;
}

export type ToolSwitches = Record<string, boolean>;

export interface SearchSettings {
  max_results: number;
  region: string;
  safesearch: "on" | "moderate" | "off";
}

/** Which search services have a key. The keys themselves never leave the backend. */
export interface SearchKeys {
  exa: boolean;
  tavily: boolean;
}

export interface Settings {
  system_prompt: string;
  params: Params;
  auto_title: boolean;
  confirm_temp_leave: boolean;
  /** Tools available app-wide; missing means available. */
  tools_enabled: ToolSwitches;
  max_tool_rounds: number;
  /** The same for chats with a working folder, and for helper agents. */
  max_folder_rounds: number;
  /** Helper agents of a reply that work at the same time. */
  helpers_at_once: number;
  tool_result_limit: number;
  search: SearchSettings;
  text_tool_calls: boolean;
  /** Built-in tools: ask before each run, or run automatically. Missing = the tool's default. */
  tool_approval: Record<string, "ask" | "auto">;
  run_python: PythonSettings;
  run_command: CommandSettings;
  /** Skills the model isn't told about, by name. */
  skills_off: string[];
  /** Seconds to wait for the model: until its first token, then between chunks. */
  timeouts: { first_token: number; between_tokens: number };
  mcp_enabled: boolean;
}

export interface CommandSettings {
  /** "auto": PowerShell on Windows (7 if installed, else 5.1), bash elsewhere. */
  shell: "auto" | "git-bash";
  /** Seconds, when the model doesn't give a time limit. */
  timeout: number;
  /** Git's read-only commands run without asking. Missing (saved before it existed): on. */
  git_unasked?: boolean;
}

/** The OS, and the shell each choice of run_command's runs; git_bash is null if missing. */
export interface CommandShells {
  os: string;
  auto: string;
  git_bash: string | null;
}

export interface PythonSettings {
  timeout: number;
  packages: string;
}

export interface ToolInfo {
  name: string;
  title: string;
  description: string;
  needs_approval: boolean;
  default_on: boolean;
  available: boolean;
  /** In a new chat the model decides which of its calls ask. */
  auto?: boolean;
  /** The MCP server the tool comes from; null for built-in tools. */
  server: string | null;
  /** Built-in tools that go together under one heading ("Files"). */
  group?: string | null;
  /** Only for chats that work in a folder. */
  needs_folder?: boolean;
  /** Whether a side chat can use it. Those that can't are refused when called. */
  in_side?: boolean;
}

export type ToolPolicy = "auto" | "ask" | "off";

export interface McpTool {
  /** The name the server uses. */
  name: string;
  /** The name the model sees: `server__tool`. */
  id: string;
  title: string | null;
  description: string;
  policy: ToolPolicy;
}

export interface McpServerInput {
  name: string;
  transport: "stdio" | "http";
  command?: string | null;
  args?: string[];
  env?: Record<string, string>;
  url?: string | null;
  headers?: Record<string, string>;
  enabled?: boolean;
}

export interface McpServer extends Required<McpServerInput> {
  id: string;
  tool_policy: Record<string, ToolPolicy>;
  created_at: string;
  status: "connecting" | "connected" | "error" | "stopped" | "disabled";
  error: string | null;
  tools: McpTool[];
}

/** Values the backend never sends back (env, headers); sending it back keeps the saved one. */
export const SECRET_MASK = "********";

export interface PythonEnv {
  exists: boolean;
  /** The folder is there, even if its Python doesn't work. */
  folder_exists: boolean;
  path: string | null;
  version: string | null;
  ok?: boolean;
  log?: string;
}

export const listChats = (q = "") =>
  apiGet<ChatSummary[]>(`/chats${q.trim() ? `?q=${encodeURIComponent(q.trim())}` : ""}`);
export const createChat = (
  input: {
    /** The id the chat gets. */
    new_id: string;
    temporary?: boolean;
    /** Makes a side chat about a passage of another chat, or going on from a reply (no quote). */
    side?: { chat_id: string; message_id: string; quote: string };
    endpoint_id?: string;
    model_id?: string;
    allow_tools?: string[];
  } & Pick<ChatPatch, "system_prompt" | "params" | "tools" | "skills" | "work_dir">,
  signal?: AbortSignal,
) => apiPost<ChatFull>("/chats", input, { signal });
/** The folder as a chat would store it (full, resolved path); fails saying why it can't be one. */
export const checkFolder = (path: string, signal?: AbortSignal) =>
  apiPost<{ path: string }>("/folders/check", { path }, { signal });
export const getChat = (id: string) => apiGet<ChatFull>(`/chats/${id}`);
/** Show the folder the chat works in, in the file manager of the computer the app runs on. */
export const openChatFolder = (id: string) => apiPost<void>(`/chats/${id}/open-folder`);
export const updateChat = (id: string, patch: ChatPatch, signal?: AbortSignal) =>
  apiPatch<ChatMeta>(`/chats/${id}`, patch, { signal });
/** Delete a chat unless it is a saved one (by now). */
export const discardChat = (id: string, keepalive = false) =>
  request<void>("DELETE", `/chats/${id}/temporary`, undefined, { keepalive });
export const deleteChats = (ids: string[]) =>
  apiPost<{ deleted: string[] }>("/chats/delete", { ids });
export const deleteAllChats = () =>
  request<{ deleted: number }>("DELETE", "/chats", { confirm: "delete all" });
/** `attempt`: a higher number each time. The backend leaves out one that comes after a later one. */
export const keepChat = (id: string, attempt: number) =>
  apiPost<ChatMeta>(`/chats/${id}/keep`, { attempt }, { keepalive: true });
/** A new saved chat with this one's history up to a reply. */
export const forkChat = (id: string, messageId: string) =>
  apiPost<ChatMeta>(`/chats/${id}/fork`, { message_id: messageId });
/** What stands for the older messages, and about how many tokens the request had before and after
 * (not known for older chats). */
export interface Compaction {
  summary: string;
  before?: number;
  after?: number;
}

type PromptPart = { type: string; text?: string; image_url?: { url: string } };

export interface PromptMessage {
  role: string;
  content?: string | PromptPart[] | null;
  reasoning_content?: string;
  tool_calls?: { id: string; function: { name: string; arguments: string } }[];
  tool_call_id?: string;
}

/** A request to the model as it was sent, except that pictures are only named. */
export interface SentPrompt {
  /** The reply it was for. */
  message_id: string;
  sent_at: string;
  request: {
    model: string;
    messages: PromptMessage[];
    tools?: { function: { name: string; description?: string; parameters?: unknown } }[];
    [setting: string]: unknown;
  };
  /** Estimates: of all, and of each message and tool in order. */
  tokens: { total: number; messages: number[]; tools: number[] };
}

/** The chat's latest request to the model; null if none was kept. */
export const getPrompt = (id: string) =>
  apiGet<{ prompt: SentPrompt | null }>(`/chats/${id}/prompt`);

/** A summary of the chat's active branch, to start a new chat from. Can take a while. */
export const summarizeChat = (id: string) =>
  apiPost<{ summary: string; title: string }>(`/chats/${id}/summary`);
/** Stops this reply, and no other. `stopping`: a file change or program is still being finished;
 *  the stream ends after it. Neither: the reply was over already. */
/** Gives up without an answer in time; the backend answers within about 5 seconds. */
export async function stopChat(id: string, messageId: string) {
  const ctrl = new AbortController();
  let timer: ReturnType<typeof setTimeout> | undefined;
  const late = new Promise<never>((_, reject) => {
    timer = setTimeout(() => {
      reject(new Error("No answer"));
      ctrl.abort();
    }, 15_000);
  });
  const asked = apiPost<{ stopped: boolean; stopping: boolean }>(
    `/chats/${id}/stop`,
    { message_id: messageId },
    { signal: ctrl.signal },
  );
  try {
    return await Promise.race([asked, late]);
  } finally {
    clearTimeout(timer);
  }
}

/** What became of something sent as `messageId`, whose answer was lost. `withdrawn`: it wasn't
 *  taken, and won't be any more. */
export const withdraw = (id: string, messageId: string) =>
  apiPost<{ state: "here" | "preparing" | "withdrawn" }>(`/chats/${id}/withdraw`, {
    message_id: messageId,
  });

export const listTools = () => apiGet<ToolInfo[]>("/tools");

export const answerToolCall = (
  chatId: string,
  messageId: string | null,
  callId: string,
  /** The question that was shown: a call is asked about again if what it would do changes. */
  approvalId: string | undefined,
  approve: boolean,
  more: {
    always?: boolean;
    /** With `always`: which offer of that it answers, if the question named one. */
    always_id?: string;
    /** The user checked what earlier calls did that the card warned of. */
    settled?: boolean;
    /** To a question. */
    answer?: string;
  } = {},
  signal?: AbortSignal,
) =>
  /** `chat`: with `always`, the settings as they are then. */
  apiPost<{ ok: boolean; tool: string; chat?: ChatMeta }>(
    `/chats/${chatId}/tool-approval`,
    {
      call_id: callId,
      message_id: messageId,
      approval_id: approvalId,
      approve,
      always: false,
      ...more,
    },
    { signal },
  );

/** What undoing a reply's file changes does: the replies it takes back (oldest first; the
 * first is the one asked for) and what happens to each file. */
export interface UndoPlan {
  replies: { id: string; prompt: string; created_at: string | null }[];
  files: {
    path: string;
    action: "restore" | "delete" | "unchanged";
    /** Changed after these replies or between them, outside this chat: undo loses that change. */
    changed_since: boolean;
    /** How many versions with such changes would be lost, and can be kept as copies. */
    keeps: number;
  }[];
  /** Stands for this plan and the files as they are now: undoing sends it back. */
  token: string;
}

export const getUndoPlan = (chatId: string, messageId: string) =>
  apiGet<UndoPlan>(`/chats/${chatId}/messages/${messageId}/undo`);
/** Does what the plan said; ApiError 409 if a file changed since the plan was made. `keep`: first
 *  saves files with changes from outside the chat beside themselves. */
export const undoReply = (chatId: string, messageId: string, token: string, keep: boolean) =>
  apiPost<UndoPlan & { undone: string[] }>(`/chats/${chatId}/messages/${messageId}/undo`, {
    token,
    keep,
  });

export const bookmarkMessage = (
  chatId: string,
  messageId: string,
  on: boolean,
  signal?: AbortSignal,
) => apiPost<void>(`/chats/${chatId}/messages/${messageId}/bookmark`, { on }, { signal });

/** A skill (SKILL.md in its folder): the model sees its name and description. */
export interface SkillInfo {
  name: string;
  description: string;
  folder: string;
  source: "app" | "folder";
  on: boolean;
}

export interface SkillsList {
  /** The app's skills folder: a folder per skill, each with a SKILL.md. */
  folder: string;
  /** `dir` is the name of the skill's folder in it. */
  skills: (SkillInfo & { dir: string })[];
  /** Folders in it that couldn't be used, and why. */
  problems: { folder: string; message: string }[];
}

/** The skills a chat could use: the app's, and the folder's if it works in one. `on` is
 * what Settings says, without the chat's own switches. */
export const getAvailableSkills = (workDir: string | null) =>
  apiGet<SkillInfo[]>(
    `/skills/available${workDir ? `?work_dir=${encodeURIComponent(workDir)}` : ""}`,
  );
export const getSkills = () => apiGet<SkillsList>("/skills");

export interface SkillText {
  name: string;
  description: string;
  instructions: string;
}

/** One of the app's skills, to edit. */
export interface SkillFields extends SkillText {
  dir: string;
  /** Sent back when saving, so a change to the file in between is noticed. */
  version: string;
  /** Why it can't be used as it is. */
  problem: string | null;
}

const skillPath = (dir: string) => `/skills/app/${encodeURIComponent(dir)}`;
export const getSkill = (dir: string) => apiGet<SkillFields>(skillPath(dir));
export const createSkill = (skill: SkillText) => apiPost<SkillFields>("/skills/app", skill);
export const saveSkill = (dir: string, skill: SkillText & { version: string }) =>
  request<SkillFields>("PUT", skillPath(dir), skill);
export const deleteSkill = (dir: string) => apiDelete(skillPath(dir));

/** A skill in a downloaded repository or zip, not added yet. */
export interface FoundSkill {
  /** Its folder in there. */
  path: string;
  name: string;
  description: string;
  /** Why it can't be added. */
  problem: string | null;
  notes: string[];
  /** The app has a skill of this name, which it would replace. */
  replaces: boolean;
  files: { path: string; size: number }[];
}

export interface FoundSkills {
  id: string;
  skills: FoundSkill[];
}

/** Download a repository or zip and list its skills. Adds nothing. */
export const lookForSkills = (address: string) =>
  apiPost<FoundSkills>("/skills/install", { address });
/** The same for a zip on this computer. */
export async function lookInZip(file: File): Promise<FoundSkills> {
  const res = await fetch(`/api/skills/install/zip?name=${encodeURIComponent(file.name)}`, {
    method: "POST",
    headers: { "Content-Type": "application/zip" },
    body: file,
  });
  if (!res.ok) throw await errorFrom(res);
  return (await res.json()) as FoundSkills;
}
export const getFoundFile = (id: string, skill: string, file: string) =>
  apiGet<{ text: string | null; note: string | null }>(
    `/skills/install/${id}/file?skill=${encodeURIComponent(skill)}&file=${encodeURIComponent(file)}`,
  );
export const installSkills = (id: string, paths: string[]) =>
  apiPost<{ added: string[] }>(`/skills/install/${id}`, { paths });
export const forgetSkills = (id: string) => apiDelete(`/skills/install/${id}`);
export const getCommandShells = () => apiGet<CommandShells>("/tools/run_command/shells");
export const getPythonEnv = () => apiGet<PythonEnv>("/tools/run_python/env");
export const setupPythonEnv = (packages: string, reset = false) =>
  apiPost<PythonEnv>("/tools/run_python/env", { packages, reset });

export const listMcpServers = () => apiGet<McpServer[]>("/mcp-servers");
export const createMcpServer = (input: McpServerInput) => apiPost<McpServer>("/mcp-servers", input);
export const importMcpServers = (config: unknown) =>
  apiPost<{ added: McpServer[]; skipped: string[]; errors: string[] }>("/mcp-servers/import", {
    config,
  });
export const updateMcpServer = (
  id: string,
  patch: Partial<McpServerInput> & { tool_policy?: Record<string, ToolPolicy> },
) => apiPatch<McpServer>(`/mcp-servers/${id}`, patch);
export const deleteMcpServer = (id: string) => apiDelete(`/mcp-servers/${id}`);
export const restartMcpServer = (id: string) => apiPost<McpServer>(`/mcp-servers/${id}/restart`);

export const toolImageUrl = (chatId: string, file: string) =>
  `/api/chats/${chatId}/tool-images/${file}`;

/** A file made in the chat's own folder. */
export const madeFileUrl = (chatId: string, path: string) =>
  // The desktop window refuses addresses with two dots in a row, which a name may have.
  `/api/chats/${chatId}/made-files?path=${encodeURIComponent(path).replaceAll("..", "%2E%2E")}`;
export const madeFile = async (chatId: string, path: string): Promise<Blob> => {
  const res = await fetch(madeFileUrl(chatId, path));
  if (!res.ok) throw await errorFrom(res);
  return res.blob();
};

export const attachmentUrl = (chatId: string, id: string) =>
  `/api/chats/${chatId}/attachments/${id}`;
/** The text of a PDF or Office file (none for a scan); `data` is the file in base64. */
export const documentText = (name: string, data: string, signal?: AbortSignal) =>
  apiPost<{ text: string; scan?: boolean }>("/document-text", { name, data }, { signal });
export const uploadAttachment = (
  chatId: string,
  file: { name: string; mime: string; data: string },
  signal?: AbortSignal,
) => apiPost<AttachmentMeta>(`/chats/${chatId}/attachments`, file, { signal });

export interface ImportReport {
  chats: number;
  chats_skipped: number;
  endpoints: number;
  model_overrides: number;
  mcp_servers: number;
  settings: boolean;
  errors: string[];
}
export const exportBackup = async (): Promise<Blob> => {
  const res = await fetch("/api/export");
  if (!res.ok) throw await errorFrom(res);
  return res.blob();
};
export const importBackup = (data: unknown) => apiPost<ImportReport>("/import", data);

export const getSettings = () => apiGet<Settings>("/settings");
export const putSettings = (patch: Partial<Settings>) =>
  request<Settings>("PUT", "/settings", patch);

export const getSearchKeys = () => apiGet<SearchKeys>("/settings/search-keys");
/** An empty string removes a key. */
export const putSearchKeys = (patch: Partial<Record<keyof SearchKeys, string>>) =>
  request<SearchKeys>("PUT", "/settings/search-keys", patch);
