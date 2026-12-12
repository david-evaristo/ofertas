import { describe, expect, it, vi } from "vitest";

import { ApiError, apiGet, buildApiUrl } from "../api/client";

describe("API client", () => {
  it("builds URLs omitting empty parameters", () => {
    const url = buildApiUrl("/offers", {
      q: "cafe",
      category: "",
      min_price: null,
      offset: 0,
    });
    expect(url).toBe("/api/offers?q=cafe&offset=0");
  });

  it("repeats array query parameters for each supermarket", () => {
    const url = buildApiUrl("/products/compare", {
      supermarket: ["savegnago", "jau-serve"],
      min_supermarkets: 2,
    });
    expect(url).toBe(
      "/api/products/compare?supermarket=savegnago&supermarket=jau-serve&min_supermarkets=2",
    );
  });

  it("omits empty entries inside array query parameters", () => {
    const url = buildApiUrl("/products/compare", {
      supermarket: ["savegnago", "  ", ""],
    });
    expect(url).toBe("/api/products/compare?supermarket=savegnago");
  });

  it("parses successful JSON responses", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ status: "ok", database: "ok" }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    const data = await apiGet<{ status: string; database: string }>("/health");
    expect(data).toEqual({ status: "ok", database: "ok" });
  });

  it("throws ApiError with detail on HTTP 404", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ detail: "Product not found" }), {
          status: 404,
          headers: { "Content-Type": "application/json" },
        }),
      ),
    );

    await expect(apiGet("/products/999")).rejects.toMatchObject({
      name: "ApiError",
      status: 404,
      detail: "Product not found",
      isNetworkError: false,
    });
  });

  it("formats FastAPI 422 validation errors", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(
          JSON.stringify({
            detail: [{ loc: ["query", "min_price"], msg: "Input should be greater than or equal to 0" }],
          }),
          { status: 422, headers: { "Content-Type": "application/json" } },
        ),
      ),
    );

    await expect(apiGet("/offers", { params: { min_price: "-1" } })).rejects.toMatchObject({
      status: 422,
      detail: "min_price: Input should be greater than or equal to 0",
    });
  });

  it("throws network ApiError when fetch rejects", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));

    try {
      await apiGet("/health");
      expect.unreachable("Should have thrown ApiError");
    } catch (error) {
      expect(error).toBeInstanceOf(ApiError);
      expect((error as ApiError).isNetworkError).toBe(true);
      expect((error as ApiError).status).toBe(0);
    }
  });
});
