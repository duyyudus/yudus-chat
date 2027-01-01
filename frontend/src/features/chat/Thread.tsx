/** A chat's messages and its message box, as the main view and the side popup both show them. */

import { useQuery } from "@tanstack/react-query";
import { useCallback, useMemo, useState } from "react";
import { Composer, type ToolPermission } from "@/features/composer/Composer";
import { UnsavedSettings } from "./UnsavedSettings";
import type { Typed } from "@/features/composer/attach";
import type { ChatMeta, ThinkMode } from "@/lib/api";
import { collectSources } from "@/lib/citations";
import { findModel, useModels } from "@/lib/models";
import { chatSkillsQuery, useTools } from "./actions";
import { changesFiles, contextUsed } from "./derive";
import { forkFrom } from "./fork";
import { autoFor, defaultsOf } from "./permissions";
import { startSide } from "./side";
import { AssistantReply, UserBubble, type Branch } from "./Messages";
import { useChat, useChatStore, useThisChat, type Msg, type Selection } from "./store";
import { childrenIndex, pathTo } from "./tree";
import { UndoDialog } from "./UndoDialog";

const NONE: Msg[] = [];

export function Thread({
  path,
  before = NONE,
  selection,
  onAct,
}: {
  path: Msg[];
  /** Messages the model reads first (a side chat's main chat): `[n]` may cite their searches. */
  before?: Msg[];
  /** The model that answers; null when none is usable. */
  selection: Selection | null;
  /** Called when a new reply is asked for. */
  onAct: () => void;
}) {
  const messages = useThisChat((s) => s.messages);
  const streaming = useThisChat((s) => s.streaming);
  const aside = useThisChat((s) => s.aside);
  const chat = useThisChat((s) => s.chat);
  const store = useChatStore();
  const { edit, regenerate, switchBranch, reconnect } = store.getState();
  // The reply whose file changes the user is about to undo.
  const [undoing, setUndoing] = useState<string | null>(null);
  const { data } = useModels();
  const model = findModel(data, selection?.endpointId, selection?.modelId)?.model;
  const kids = useMemo(() => childrenIndex(messages), [messages]);
  const sources = useMemo(
    () =>
      collectSources([...before, ...path].flatMap((m) => (m.role === "assistant" ? m.rounds : []))),
    [before, path],
  );

  const branchFor = (id: string, parentId: string | null): Branch => {
    const list = kids.get(parentId ?? "") ?? [];
    return {
      index: list.findIndex((m) => m.id === id),
      count: list.length,
      onPrev: () => switchBranch(id, -1),
      onNext: () => switchBranch(id, 1),
      disabled: streaming && !aside,
    };
  };

  const thread = path.map((m) => (
    <div key={m.id} data-message-id={m.id}>
      {m.role === "user" ? (
        <UserBubble
          message={m}
          branch={branchFor(m.id, m.parentId)}
          canEdit={!!selection && !streaming}
          onEdit={(text) => {
            if (!selection) return;
            onAct();
            void edit(m.id, text, selection);
          }}
        />
      ) : (
        <AssistantReply
          message={m}
          sources={sources}
          contextSize={model?.context_len ?? null}
          branch={branchFor(m.id, m.parentId)}
          canRegenerate={
            !!selection && !streaming && !!m.parentId && !m.parentId.startsWith("tmp-")
          }
          onRegenerate={() => {
            if (!selection) return;
            onAct();
            void regenerate(m.id, selection);
          }}
          canRegenerateWith={!streaming && !!m.parentId && !m.parentId.startsWith("tmp-")}
          onRegenerateWith={(other) => {
            onAct();
            void regenerate(m.id, other, true);
          }}
          canUndo={
            !!chat && !chat.temporary && !streaming && !m.undone && !m.forked && changesFiles(m)
          }
          onUndo={() => setUndoing(m.id)}
          onFork={
            chat && !chat.temporary && !m.id.startsWith("tmp-")
              ? () => void forkFrom(chat.id, m.id)
              : undefined
          }
          onSideChat={
            // Not from a side chat, nor a failed reply: the model sees one only if it used tools.
            chat && store === useChat && m.status !== "error" && !m.id.startsWith("tmp-")
              ? () => startSide({ chatId: chat.id, messageId: m.id, quote: "" })
              : undefined
          }
          onReconnect={m.unsure && !streaming ? reconnect : undefined}
        />
      )}
    </div>
  ));
  return (
    <>
      {thread}
      {undoing && chat && (
        <UndoDialog chatId={chat.id} messageId={undoing} onClose={() => setUndoing(null)} />
      )}
    </>
  );
}

export function ChatComposer({
  selection,
  loadingModels,
  onAct,
  allowed,
  about,
  ...rest
}: {
  selection: Selection | null;
  loadingModels: boolean;
  onAct: () => void;
  /** Tools that won't ask, before the chat exists and unless its draft has its own. */
  allowed?: string[];
  placeholder: string;
  temporary?: boolean;
  /** For a side chat: the main chat, whose folder it reads in. */
  about?: ChatMeta | null;
  autoFocus?: boolean;
}) {
  const chat = useThisChat((s) => s.chat);
  const draft = useThisChat((s) => s.draft);
  const streaming = useThisChat((s) => s.streaming);
  const stopping = useThisChat((s) => s.stopping);
  const stopFailed = useThisChat((s) => s.stopFailed);
  const held = useThisChat((s) => {
    if (s.keepState === "unsure") return "This chat may have been saved: still checking";
    if (!s.held) return null;
    return s.keepState
      ? "Not sent yet: still saving this chat"
      : "Not sent yet: still checking on your last message here";
  });
  const used = useThisChat((s) => contextUsed(pathTo(s.messages, s.leafId)));
  const { send, stop, update, takeUnsent, type } = useChatStore().getState();
  const maybeAllowed = useThisChat((s) => s.maybeAllowed);
  const typed = useThisChat((s) => s.typed);
  const place = useThisChat((s) => s.place);
  const onType = useCallback(
    (change: (typed: Typed) => Typed) => type(place, change),
    [type, place],
  );
  const unsent = useThisChat((s) => s.unsent);
  const { data: toolList } = useTools();
  const { data } = useModels();
  const model = findModel(data, selection?.endpointId, selection?.modelId)?.model;

  // Tools for this chat: available app-wide, then this chat's switches over each default.
  const switches = (chat ? chat.tools : draft.tools) ?? {};
  const allow = [
    ...((chat ?? draft).allow_tools ?? allowed ?? defaultsOf(toolList ?? [])),
    ...maybeAllowed,
  ];
  // The one that asks least, while it isn't known which holds.
  const permissionOf = (name: string): ToolPermission =>
    allow.includes(name) ? "allowed" : allow.includes(autoFor(name)) ? "auto" : "manual";
  // Every chat has a folder, its own or a picked one, except temporary ones.
  const side = about !== undefined;
  const home = side ? about : chat;
  const folder = !(home ? home.temporary : side || rest.temporary);
  const tools = (toolList ?? [])
    .filter((t) => t.available && (folder || !t.needs_folder))
    // The others are as in the main chat and only refused: without them the server would have
    // to read the whole conversation again.
    .filter((t) => !side || t.in_side !== false)
    .map((t) => ({
      name: t.name,
      title: t.title,
      description: t.description,
      on: switches[t.name] ?? t.default_on,
      permission: t.needs_approval ? permissionOf(t.name) : undefined,
      server: t.server,
      group: t.group ?? null,
    }));
  const params = (chat ? chat.params : draft.params) ?? {};

  // The skills this chat uses, to pick one from with `/`: none when the skill tool is off.
  const workDir = (home ? (home.temporary ? null : home.work_dir) : draft.work_dir) ?? null;
  const { data: skillList, refetch } = useQuery(chatSkillsQuery(workDir));
  const skillSwitches = (chat ? chat.skills : draft.skills) ?? {};
  const skills = tools.some((t) => t.name === "skill" && t.on)
    ? (skillList ?? [])
        .filter((s) => skillSwitches[s.name] ?? s.on)
        .map((s) => ({
          name: s.name,
          description: s.description,
          inFolder: s.source === "folder",
        }))
    : [];
  const setPermission = (names: string[], to: ToolPermission) => {
    const change =
      to === "manual"
        ? { ask_tools: names }
        : { permit_tools: to === "auto" ? names.map(autoFor) : names };
    void update(change).catch(() => {});
  };
  const setThink = (mode: ThinkMode) => {
    const next = { ...params };
    if (mode === "auto") delete next.think;
    else next.think = mode;
    void update({ params: next }).catch(() => {});
  };

  return (
    <>
      <UnsavedSettings className="mx-auto mb-2 max-w-(--chat-width) px-4" />
      <Composer
        {...rest}
        typed={typed}
        onType={onType}
        streaming={streaming}
        stopping={stopping}
        stopFailed={stopFailed}
        held={held}
        disabled={!model}
        disabledReason={!loadingModels && !model ? "Choose a model first" : undefined}
        onSend={(text, files) => {
          if (!selection || !model) return;
          onAct();
          void send(text, selection, files);
        }}
        onStop={stop}
        unsent={unsent}
        onTakeUnsent={takeUnsent}
        tools={tools}
        onToggleTools={(changes) =>
          void update({ tools: { ...switches, ...changes } }).catch(() => {})
        }
        onPermission={setPermission}
        toolsOffReason={
          model?.tools === false
            ? "This model is marked as not handling tools (Settings › Models)"
            : undefined
        }
        vision={model?.vision ?? null}
        contextFree={model?.context_len ? Math.max(0, model.context_len - (used ?? 0)) : null}
        think={params.think ?? "auto"}
        skills={skills}
        onSlash={() => void refetch()}
        onThink={model && model.reasoning !== false ? setThink : undefined}
      />
    </>
  );
}
