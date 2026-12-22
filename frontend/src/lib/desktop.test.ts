import { afterEach, describe, expect, it, vi } from "vitest";
import { isDesktop, saveText, saveUrl, zoomWindow } from "./desktop";

afterEach(() => vi.unstubAllGlobals());

describe("desktop save helpers", () => {
  it("use the window's save dialog when the desktop bridge is there", async () => {
    const api = {
      save_text: vi.fn(async () => "C:/x/chat.md"),
      save_url: vi.fn(async () => "C:/x/backup.json"),
    };
    vi.stubGlobal("window", { pywebview: { api } });
    const fetchBlob = vi.fn(async () => new Blob(["{}"]));

    expect(isDesktop()).toBe(true);
    await saveText("chat.md", "# Hi", "text/markdown");
    await saveUrl("backup.json", "/api/export", fetchBlob);

    expect(api.save_text).toHaveBeenCalledWith("chat.md", "# Hi");
    expect(api.save_url).toHaveBeenCalledWith("backup.json", "/api/export");
    expect(fetchBlob).not.toHaveBeenCalled(); // the backend writes the file, not the page
  });

  it("don't count a bridge that isn't ready yet", () => {
    vi.stubGlobal("window", { pywebview: { api: {} } });
    expect(isDesktop()).toBe(false);
    vi.stubGlobal("window", {});
    expect(isDesktop()).toBe(false);
  });
});

describe("zoomWindow", () => {
  it("asks the desktop window, and leaves a browser tab's own keys alone", () => {
    const api = {
      save_text: vi.fn(),
      save_url: vi.fn(),
      step_zoom: vi.fn(async () => 1.1),
      reset_zoom: vi.fn(async () => 1),
    };
    vi.stubGlobal("window", { pywebview: { api } });
    expect([zoomWindow("in"), zoomWindow("out"), zoomWindow("reset")]).toEqual([true, true, true]);
    expect(api.step_zoom.mock.calls).toEqual([[true], [false]]);
    expect(api.reset_zoom).toHaveBeenCalledOnce();

    vi.stubGlobal("window", {});
    expect(zoomWindow("in")).toBe(false);
  });
});
