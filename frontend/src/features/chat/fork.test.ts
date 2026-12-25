import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { useUi } from "@/app/ui";
import { ApiError } from "@/lib/api";
import * as api from "@/lib/api";
import * as actions from "./actions";
import { forkFrom, useFork } from "./fork";
import { useChat } from "./store";

const chat = { id: "c1" } as api.ChatMeta;
let saved: () => Promise<void>;

beforeEach(() => {
  saved = () => Promise.resolve();
  useFork.setState({ busy: false, failed: null });
  useUi.setState({ view: "chat", chatId: "c1", confirm: null });
  vi.spyOn(useChat.getState(), "settingsSaved").mockImplementation(() => saved());
  vi.spyOn(actions, "goToChat").mockImplementation(() => {});
});
afterEach(() => vi.restoreAllMocks());

it("opens the fork, once the settings are saved", async () => {
  let done = () => {};
  saved = () => new Promise((r) => (done = r));
  const fork = vi.spyOn(api, "forkChat").mockResolvedValue({ ...chat, id: "c2" });
  const forking = forkFrom("c1", "a1");
  await Promise.resolve();
  expect(fork).not.toHaveBeenCalled();
  void forkFrom("c1", "a2"); // one at a time
  done();
  await forking;
  expect(fork.mock.calls).toEqual([["c1", "a1"]]);
  expect(actions.goToChat).toHaveBeenCalledWith("c2");
  expect(useFork.getState()).toEqual({ busy: false, failed: null });
});

it("doesn't fork with settings that couldn't be saved", async () => {
  saved = () => Promise.reject(new Error("No answer"));
  const fork = vi.spyOn(api, "forkChat");
  await forkFrom("c1", "a1");
  expect(fork).not.toHaveBeenCalled();
  expect(useFork.getState().failed).toEqual({ messageId: "a1", why: "No answer" });
});

it("leaves the user alone who went elsewhere", async () => {
  const fork = vi.spyOn(api, "forkChat").mockImplementation(async () => {
    useUi.setState({ chatId: "c9" });
    return { ...chat, id: "c2" };
  });
  await forkFrom("c1", "a1");
  expect(actions.goToChat).not.toHaveBeenCalled();

  fork.mockRejectedValue(new ApiError(507, "Couldn't be copied"));
  await forkFrom("c1", "a1");
  expect(useUi.getState().confirm).toBeNull();
  expect(useFork.getState().failed?.why).toBe("Couldn't be copied");
});
