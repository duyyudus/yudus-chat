import { describe, expect, it } from "vitest";
import { modifiersOf, toAddress } from "./browserInput";

describe("toAddress", () => {
  it("keeps addresses and completes them", () => {
    expect(toAddress("https://a.test/x")).toBe("https://a.test/x");
    expect(toAddress(" vnexpress.net/kinh-doanh ")).toBe("https://vnexpress.net/kinh-doanh");
    expect(toAddress("example.com:8080/a?b=c.d")).toBe("https://example.com:8080/a?b=c.d");
  });
  it("searches for the rest", () => {
    expect(toAddress("giá vàng")).toBe("https://duckduckgo.com/?q=gi%C3%A1%20v%C3%A0ng");
    expect(toAddress("what is 3.5")).toContain("duckduckgo.com");
    expect(toAddress("javascript:alert(1)")).toContain("duckduckgo.com");
    expect(toAddress("  ")).toBeNull();
  });
});

it("modifiersOf", () => {
  expect(modifiersOf({ altKey: false, ctrlKey: true, metaKey: false, shiftKey: true })).toBe(10);
});
