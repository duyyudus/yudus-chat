import { describe, expect, it, vi } from "vitest";
import { FileError, type PendingFile } from "@/lib/files";
import { attach, isReady, nothing, takeFile, tooMany, type Typed } from "./attach";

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

  it("one that is stuck is no obstacle once it is taken out", async () => {
    const { pick, reads, change, typed } = setUp();
    const done = pick(["a", "b"]);
    takeFile(typed(), typed().reading[0]!.key, change);
    await tick();
    reads.b!.ok();
    await done;
    expect(names(typed().files)).toEqual(["b"]);
    expect(isReady(typed())).toBe(true);
    // Whatever becomes of it.
    reads.a!.fail(new FileError("a: it is damaged"));
    await tick();
    expect(typed()).toMatchObject({ reading: [], fileErr: null });
    expect(names(typed().files)).toEqual(["b"]);
  });

  it("gives up one that takes too long", async () => {
    vi.useFakeTimers();
    try {
      const { pick, reads, typed } = setUp();
      const done = pick(["a", "b"]);
      await vi.advanceTimersByTimeAsync(120_000);
      expect(typed().fileErr).toBe("a: reading it took too long");
      reads.b!.ok();
      await done;
      expect(names(typed().files)).toEqual(["b"]);
    } finally {
      vi.useRealTimers();
    }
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

  it("keeps the order they were picked in, whichever is read first", async () => {
    const { pick, reads, change, typed } = setUp();
    const back = { key: "z", name: "back", mime: "", size: 1, data: "", isImage: false };
    const all = [pick(["a", "b"]), pick(["bad"]), pick(["c"]), pick(["out"]), pick(["d"])];
    reads.d!.ok();
    reads.c!.ok();
    reads.bad!.fail(new FileError("bad: it is damaged"));
    await tick();
    expect(names(typed().files)).toEqual(["c", "d"]);
    // A message that couldn't be sent comes back meanwhile.
    change((t) => ({ ...t, files: [back, ...t.files] }));
    takeFile(typed(), typed().reading.find((r) => r.name === "out")!.key, change);
    reads.a!.ok();
    await tick();
    reads.b!.ok();
    await Promise.all(all);
    expect(names(typed().files)).toEqual(["back", "a", "b", "c", "d"]);
  });

  it.each([10, 20])("can't be sent with more files than fit (%i and one)", async (n) => {
    const { pick, reads, change, typed } = setUp();
    const file = (i: number) => {
      const name = `back${i}`;
      return { key: name, name, mime: "", size: 1, data: "", isImage: false };
    };
    const back = Array.from({ length: n }, (_, i) => file(i));
    const done = pick(["new"]);
    change((t) => ({ ...t, files: [...back, ...t.files] }));
    expect(tooMany(typed())).toBe(n - 9); // the one being read counts
    reads.new!.ok();
    await done;
    expect(isReady(typed())).toBe(false);
    for (let i = 0; tooMany(typed()); i++) takeFile(typed(), `back${i}`, change);
    expect(isReady(typed())).toBe(true);
    expect(names(typed().files)).toEqual([...names(back).slice(n - 9), "new"]);
  });
});
