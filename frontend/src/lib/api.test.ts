import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, getHealth } from "./api";

afterEach(() => vi.unstubAllGlobals());

describe("apiGet", () => {
  it("returns parsed JSON from /api", async () => {
    const fetchMock = vi.fn(async () => Response.json({ status: "ok", version: "0.1.0" }));
    vi.stubGlobal("fetch", fetchMock);

    await expect(getHealth()).resolves.toEqual({ status: "ok", version: "0.1.0" });
    expect(fetchMock).toHaveBeenCalledWith("/api/health", expect.anything());
  });

  it("throws ApiError with the backend's detail message", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => Response.json({ detail: "Not found" }, { status: 404 })),
    );

    const err = await getHealth().catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect(err).toMatchObject({ status: 404, message: "Not found" });
  });
});
