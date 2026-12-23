import { describe, expect, it } from "vitest";
import { modifiersOf, toAddress } from "./browserInput";

describe("toAddress", () => {
  it("takes files and this computer's own addresses", () => {
    expect(toAddress("file:///C:/a/b.html")).toBe("file:///C:/a/b.html");
    expect(toAddress('"C:\\my maps\\a#1.html"')).toBe("file:///C:/my%20maps/a%231.html");
    expect(toAddress("/home/me/a.html")).toBe("file:///home/me/a.html");
    expect(toAddress("localhost:3000/x")).toBe("http://localhost:3000/x");
    expect(toAddress("127.0.0.1:8000")).toBe("http://127.0.0.1:8000");
    expect(toAddress("localhost news")).toContain("duckduckgo");
  });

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
