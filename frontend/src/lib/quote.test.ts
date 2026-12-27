import { expect, it } from "vitest";
import { addQuote, splitQuotes } from "./quote";

it("quotes a passage, with room for the question", () => {
  expect(addQuote("", " China ")).toBe("> China\n\n");
  expect(addQuote("", "One\n\n\n\nTwo\n  three")).toBe("> One\n>\n> Two\n>   three\n\n");
});

it("goes after what is typed, also another quote", () => {
  expect(addQuote("Compare: ", "tea")).toBe("Compare:\n\n> tea\n\n");
  expect(addQuote(addQuote("", "tea"), "coffee")).toBe("> tea\n\n> coffee\n\n");
});

it("finds the quotes in a message", () => {
  const text = addQuote(addQuote("", "One\n\n  two") + "Why?", "tea") + "And this?";
  expect(splitQuotes(text)).toEqual([
    { quote: true, text: "One\n\n  two" },
    { quote: false, text: "Why?" },
    { quote: true, text: "tea" },
    { quote: false, text: "And this?" },
  ]);
  expect(splitQuotes(addQuote(addQuote("", "a"), "b"))).toEqual([
    { quote: true, text: "a" },
    { quote: true, text: "b" },
  ]);
});

it("leaves other text as it is", () => {
  for (const text of ["  hi\n\n", "3a4\n> new line", ">>> print(1)", ">5 people"]) {
    expect(splitQuotes(text)).toEqual([{ quote: false, text }]);
  }
});
