import { describe, expect, it } from "vitest";
import { FileError, type PendingFile } from "@/lib/files";
import { attach, isReady, nothing, type Typed } from "./attach";

/** A message box, and files that are read when the test says so. */
function setUp() {
  let typed = nothing("text");
  let left = false;
  const change = (fn: (t: Typed) => Typed) => {
    if (!left) typed = fn(typed);
  };
  const reads: Record<string, { ok: () => void; fail: (e: Error) => void }> = {};
  const prepare = (f: File) =>
    new Promise<PendingFile>((yes, no) => {
      const file = { key: f.name, name: f.name, mime: "", size: 1, data: "", isImage: false };
      reads[f.name] = { ok: () => yes(file), fail: no };
    });
  const pick = (names: string[], vision: boolean | null = null) =>
    attach(
      names.map((n) => new File(["x"], n, { type: n.endsWith("png") ? "image/png" : "" })),
      change,
      vision,
      prepare,
    );
  return { pick, reads, change, typed: () => typed, leave: () => (left = true) };
}
const tick = () => new Promise((r) => setTimeout(r));
const names = (list: { name: string }[]) => list.map((f) => f.name);

describe("attach", () => {
  it("a message can't be sent until its files are read", async () => {
    const { pick, reads, typed } = setUp();
    const done = pick(["a", "b"]);
    expect(names(typed().reading)).toEqual(["a", "b"]);
    reads.a!.ok();
    await tick();
    expect([names(typed().files), names(typed().reading)]).toEqual([["a"], ["b"]]);
    expect(isReady(typed())).toBe(false);
    reads.b!.ok();
    await done;
    expect(names(typed().files)).toEqual(["a", "b"]);
    expect(isReady(typed())).toBe(true);
  });

  it("says why one couldn't be read, and goes on", async () => {
    const { pick, reads, typed } = setUp();
    const done = pick(["a", "b", "c.png"], false);
    reads.a!.fail(new FileError("a: it is damaged"));
    await tick();
    expect(typed().fileErr).toBe("a: it is damaged");
    reads.b!.ok();
    await done;
    expect(names(typed().files)).toEqual(["b"]);
    expect(typed()).toMatchObject({ reading: [], fileErr: expect.stringMatching("images") });
  });

  it("one that is taken out while it is read stays out", async () => {
    const { pick, reads, change, typed } = setUp();
    const done = pick(["a", "b"]);
    change((t) => ({ ...t, reading: [] }));
    expect(isReady(typed())).toBe(true);
    reads.a!.ok();
    await done;
    expect(typed().files).toEqual([]);
    expect(reads.b).toBeUndefined(); // not even read
  });

  it("does nothing to the box of another chat", async () => {
    const { pick, reads, typed, leave } = setUp();
    const done = pick(["a"]);
    leave();
    const before = typed();
    reads.a!.ok();
    await done;
    expect(typed()).toBe(before);
  });

  it("counts those being read", async () => {
    const { pick, typed } = setUp();
    void pick(Array.from({ length: 9 }, (_, i) => `f${i}`));
    void pick(["x", "y"]);
    expect(typed().reading).toHaveLength(9);
    expect(typed().fileErr).toBe("Up to 10 files per message");
  });
});
