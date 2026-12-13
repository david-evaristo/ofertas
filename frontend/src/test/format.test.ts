import { describe, expect, it } from "vitest";

import {
  formatCurrencyBrl,
  formatDiscountPct,
  formatShortDateSp,
  formatTimestampSp,
  parseDecimal,
} from "../utils/format";
import {
  getDefaultCatalogFilters,
  getDefaultComparisonFilters,
  hasActiveCatalogFilters,
  hasActiveComparisonFilters,
  parseCatalogFilters,
  parseComparisonFilters,
  serializeCatalogFilters,
  serializeComparisonFilters,
} from "../utils/queryParams";

describe("format utilities", () => {
  it("parses decimal strings and numbers safely", () => {
    expect(parseDecimal("12.99")).toBe(12.99);
    expect(parseDecimal("12,99")).toBe(12.99);
    expect(parseDecimal(15.5)).toBe(15.5);
    expect(parseDecimal("")).toBeNull();
    expect(parseDecimal("abc")).toBeNull();
    expect(parseDecimal(null)).toBeNull();
  });

  it("formats BRL currency in pt-BR", () => {
    expect(formatCurrencyBrl("12.99")).toBe("R$ 12,99");
    expect(formatCurrencyBrl(1299.5)).toBe("R$ 1.299,50");
    expect(formatCurrencyBrl(null)).toBe("—");
  });

  it("formats positive discount percentages and hides zero or negative values", () => {
    expect(formatDiscountPct("28.4")).toBe("-28%");
    expect(formatDiscountPct(15.6)).toBe("-16%");
    expect(formatDiscountPct("0")).toBeNull();
    expect(formatDiscountPct("-5")).toBeNull();
    expect(formatDiscountPct(null)).toBeNull();
  });

  it("formats ISO timestamps in America/Sao_Paulo timezone", () => {
    expect(formatTimestampSp("2026-04-10T15:30:00Z")).toBe("10/04/2026 12:30");
    expect(formatShortDateSp("2026-04-10T15:30:00Z")).toBe("10/04");
    expect(formatTimestampSp("invalid")).toBe("—");
    expect(formatTimestampSp(null)).toBe("—");
  });
});

describe("queryParams utilities", () => {
  it("parses defaults and valid values from URLSearchParams", () => {
    const empty = parseCatalogFilters(new URLSearchParams());
    expect(empty).toEqual(getDefaultCatalogFilters());

    const populated = parseCatalogFilters(
      new URLSearchParams(
        "q=cafe&category=bebidas&supermarket=savegnago&min_price=5&max_price=30&sort=price_asc&offset=20&limit=40",
      ),
    );
    expect(populated).toEqual({
      q: "cafe",
      category: "bebidas",
      supermarket: "savegnago",
      minPrice: "5",
      maxPrice: "30",
      sort: "price_asc",
      offset: 20,
      limit: 40,
    });
    expect(hasActiveCatalogFilters(populated)).toBe(true);
    expect(hasActiveCatalogFilters(empty)).toBe(false);
  });

  it("serializes only non-default values", () => {
    const defaults = getDefaultCatalogFilters();
    expect(serializeCatalogFilters(defaults).toString()).toBe("");

    const customized = {
      ...defaults,
      q: "  arroz  ",
      category: "mercearia",
      offset: 20,
    };
    expect(serializeCatalogFilters(customized).toString()).toBe(
      "q=arroz&category=mercearia&offset=20",
    );
  });
});

describe("comparison queryParams utilities", () => {
  it("parses comparison defaults", () => {
    expect(parseComparisonFilters(new URLSearchParams())).toEqual(
      getDefaultComparisonFilters(),
    );
  });

  it("parses repeated supermarket slugs and non-default options", () => {
    const state = parseComparisonFilters(
      new URLSearchParams(
        "q=cafe&category=bebidas&supermarket=savegnago&supermarket=jau-serve&min_supermarkets=3&sort=min_price_asc&offset=20&limit=40",
      ),
    );

    expect(state).toEqual({
      q: "cafe",
      category: "bebidas",
      supermarkets: ["savegnago", "jau-serve"],
      minSupermarkets: 3,
      matchLevel: "all",
      priceMode: "best",
      channel: "",
      sort: "min_price_asc",
      offset: 20,
      limit: 40,
    });
    expect(hasActiveComparisonFilters(state)).toBe(true);
  });

  it("parses match_level, price_mode, and channel filters", () => {
    const state = parseComparisonFilters(
      new URLSearchParams(
        "match_level=same_brand&price_mode=regular&channel=physical",
      ),
    );
    expect(state.matchLevel).toBe("same_brand");
    expect(state.priceMode).toBe("regular");
    expect(state.channel).toBe("physical");
    expect(serializeComparisonFilters(state).toString()).toBe(
      "match_level=same_brand&price_mode=regular&channel=physical",
    );
  });

  it("falls back to supported values for invalid comparison parameters", () => {
    const state = parseComparisonFilters(
      new URLSearchParams("min_supermarkets=9&sort=unknown&offset=-4&limit=500"),
    );

    expect(state.minSupermarkets).toBe(2);
    expect(state.sort).toBe("savings_pct_desc");
    expect(state.offset).toBe(0);
    expect(state.limit).toBe(20);
  });

  it("serializes repeated supermarket slugs and omits defaults", () => {
    const defaults = getDefaultComparisonFilters();
    expect(serializeComparisonFilters(defaults).toString()).toBe("");

    const customized = {
      ...defaults,
      q: "  arroz  ",
      supermarkets: ["savegnago", "jau-serve"],
      minSupermarkets: 3 as const,
      sort: "savings_desc" as const,
      offset: 20,
    };
    expect(serializeComparisonFilters(customized).toString()).toBe(
      "q=arroz&supermarket=savegnago&supermarket=jau-serve&min_supermarkets=3&sort=savings_desc&offset=20",
    );
  });
});
