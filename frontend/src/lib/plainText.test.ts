import { describe, expect, it } from "vitest";
import { toPlainText } from "./plainText";

describe("toPlainText", () => {
  it("drops the marks and keeps the words", () => {
    expect(toPlainText("# Tea\n\nFrom **China**, *not* `India` [1].")).toBe(
      "Tea\n\nFrom China, not India [1].",
    );
  });

  it("keeps code as written", () => {
    expect(toPlainText("Run:\n\n```py\nx = a * b * c\n\n# **hi**\n```")).toBe(
      "Run:\n\nx = a * b * c\n\n# **hi**",
    );
    expect(toPlainText("Use `__init__` and snake_case_name")).toBe(
      "Use __init__ and snake_case_name",
    );
  });

  it("keeps lists readable", () => {
    expect(toPlainText("3. one\n4. two\n   - **in**\n   - out\n\nEnd")).toBe(
      "3. one\n4. two\n   - in\n   - out\n\nEnd",
    );
    expect(toPlainText("- [x] done\n- [ ] not")).toBe("- [x] done\n- [ ] not");
  });

  it("writes tables with tabs and links with their address", () => {
    expect(toPlainText("| a | b |\n|---|---|\n| **1** | 2 |")).toBe("a\tb\n1\t2");
    expect(toPlainText("[docs](https://a.org) and https://b.org")).toBe(
      "docs (https://a.org) and https://b.org",
    );
  });

  it("leaves maths and HTML alone", () => {
    expect(toPlainText("So $a_1*b_2*c$ <b>holds</b>.")).toBe("So a_1*b_2*c <b>holds</b>.");
  });
});
