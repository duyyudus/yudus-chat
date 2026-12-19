import { describe, expect, it } from "vitest";
import { waitLabel } from "./derive";

describe("waitLabel", () => {
  it("stays quiet for a short wait", () => {
    expect(waitLabel(0)).toEqual({ label: null, hint: false });
    expect(waitLabel(2)).toEqual({ label: null, hint: false });
  });

  it("shows how much of the prompt was read, when the server says", () => {
    expect(waitLabel(1, 0.5).label).toBeNull();
    expect(waitLabel(25, 0.456)).toEqual({ label: "Reading the prompt · 45% · 25s", hint: false });
  });

  it("shows the time waited, then the hint", () => {
    expect(waitLabel(3)).toEqual({ label: "Waiting for the model · 3s", hint: false });
    expect(waitLabel(20).hint).toBe(true);
    expect(waitLabel(65).label).toBe("Waiting for the model · 1m 05s");
  });
});
