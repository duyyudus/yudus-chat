import { describe, expect, it } from "vitest";
import type { EndpointModels } from "./api";
import { firstModel } from "./models";

const entry = (status: string, ...models: object[]) =>
  ({ status, models }) as unknown as EndpointModels;
const id = (data: EndpointModels[]) => firstModel(data)?.model.id;

describe("firstModel", () => {
  const unloaded = { id: "unloaded", hidden: false, state: "not-loaded" };
  const loaded = { id: "loaded", hidden: false, state: "loaded" };
  const unknown = { id: "unknown", hidden: false, state: null };

  it("prefers a model that is loaded, on any endpoint", () => {
    expect(id([entry("online", unloaded, loaded)])).toBe("loaded");
    expect(id([entry("online", unloaded), entry("online", loaded)])).toBe("loaded");
  });

  it("keeps the order when the server doesn't say", () => {
    expect(id([entry("online", unknown, loaded)])).toBe("unknown");
  });

  it("falls back to the first one, and skips hidden and offline ones", () => {
    expect(id([entry("online", unloaded)])).toBe("unloaded");
    expect(
      id([entry("offline", loaded), entry("online", { ...loaded, hidden: true }, unloaded)]),
    ).toBe("unloaded");
    expect(firstModel([])).toBeNull();
  });
});
