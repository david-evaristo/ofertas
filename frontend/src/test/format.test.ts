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
  hasActiveCatalogFilters,
  parseCatalogFilters,
  serializeCatalogFilters,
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
