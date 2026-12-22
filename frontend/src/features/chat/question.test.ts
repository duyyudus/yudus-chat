import { describe, expect, it } from "vitest";
import { answerText } from "./question";

const options = [{ label: "SQLite" }, { label: "Postgres" }, { label: "Both" }];

describe("answerText", () => {
  it("puts the options in the order shown, then the user's own words", () => {
    expect(answerText(options, ["Postgres", "SQLite"], "")).toBe("SQLite, Postgres");
    expect(answerText(options, ["Both"], "  but SQLite first ")).toBe("Both\nbut SQLite first");
    expect(answerText(options, [], " neither ")).toBe("neither");
    expect(answerText([], [], "  ")).toBe("");
  });
});
