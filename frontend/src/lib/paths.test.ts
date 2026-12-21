import { describe, expect, it } from "vitest";
import { folderName } from "./paths";

describe("folderName", () => {
  it("is the last part of a path", () => {
    expect(folderName("C:\\Users\\me\\site")).toBe("site");
    expect(folderName("/home/me/site/")).toBe("site");
  });
  it("keeps a drive or the root as it is", () => {
    expect(folderName("C:\\")).toBe("C:\\");
    expect(folderName("/")).toBe("/");
  });
});
