import { describe, expect, it } from "vitest";
import { matchSkills, slashQuery } from "./slash";

const skill = (name: string) => ({ name, description: "" });

describe("picking a skill", () => {
  it("starts with a slash and ends at the first space", () => {
    expect(slashQuery("/")).toBe("");
    expect(slashQuery("/rel")).toBe("rel");
    for (const text of ["", "rel", " /rel", "/rel ", "/rel notes", "/\n", "see /rel"])
      expect(slashQuery(text)).toBeNull();
  });

  it("lists names that start with the text before those that only have it", () => {
    const all = ["fill-pdf", "pdf", "notes", "PDF-forms"].map(skill);
    const names = (q: string) => matchSkills(all, q).map((s) => s.name);
    expect(names("pdf")).toEqual(["pdf", "PDF-forms", "fill-pdf"]);
    expect(names("")).toEqual(["fill-pdf", "notes", "pdf", "PDF-forms"]);
    expect(names("etc/hosts")).toEqual([]);
  });
});
