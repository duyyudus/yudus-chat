import { describe, expect, it } from "vitest";
import { seconds } from "./duration";

describe("seconds", () => {
  it("gets coarser as the time gets longer", () => {
    expect(seconds(undefined)).toBe("");
    expect(seconds(5_230)).toBe("5.2s");
    expect(seconds(84_000)).toBe("1m 24s");
    expect(seconds(3_720_000)).toBe("1h 2m");
  });
});
