/**
 * Helpers for synchronizing catalog filter and pagination state with URLSearchParams.
 */

import type { OfferSortOption } from "../api/types";

export const DEFAULT_OFFERS_LIMIT = 20;

/** Normalized catalog filter state stored in the URL query string. */
export interface CatalogFilterState {
  q: string;
  category: string;
  supermarket: string;
  minPrice: string;
  maxPrice: string;
  sort: OfferSortOption;
  offset: number;
  limit: number;
}

/**
 * Return the default catalog filter state.
 */
export function getDefaultCatalogFilters(): CatalogFilterState {
  return {
    q: "",
    category: "",
    supermarket: "",
    minPrice: "",
    maxPrice: "",
    sort: "discount_desc",
    offset: 0,
    limit: DEFAULT_OFFERS_LIMIT,
  };
}

/**
 * Parse `URLSearchParams` into a normalized `CatalogFilterState`.
 */
export function parseCatalogFilters(searchParams: URLSearchParams): CatalogFilterState {
  const rawSort = searchParams.get("sort");
  const sort: OfferSortOption = rawSort === "price_asc" ? "price_asc" : "discount_desc";

  const rawOffset = Number.parseInt(searchParams.get("offset") ?? "0", 10);
  const offset = Number.isFinite(rawOffset) && rawOffset >= 0 ? rawOffset : 0;

  const rawLimit = Number.parseInt(
    searchParams.get("limit") ?? String(DEFAULT_OFFERS_LIMIT),
    10,
  );
  const limit =
    Number.isFinite(rawLimit) && rawLimit >= 1 && rawLimit <= 100
      ? rawLimit
      : DEFAULT_OFFERS_LIMIT;

  return {
    q: searchParams.get("q") ?? "",
    category: searchParams.get("category") ?? "",
    supermarket: searchParams.get("supermarket") ?? "",
    minPrice: searchParams.get("min_price") ?? "",
    maxPrice: searchParams.get("max_price") ?? "",
    sort,
    offset,
    limit,
  };
}

/**
 * Serialize `CatalogFilterState` to `URLSearchParams`, omitting default or empty fields.
 */
export function serializeCatalogFilters(state: CatalogFilterState): URLSearchParams {
  const next = new URLSearchParams();

  if (state.q.trim()) {
    next.set("q", state.q.trim());
  }
  if (state.category) {
    next.set("category", state.category);
  }
  if (state.supermarket) {
    next.set("supermarket", state.supermarket);
  }
  if (state.minPrice.trim()) {
    next.set("min_price", state.minPrice.trim());
  }
  if (state.maxPrice.trim()) {
    next.set("max_price", state.maxPrice.trim());
  }
  if (state.sort !== "discount_desc") {
    next.set("sort", state.sort);
  }
  if (state.offset > 0) {
    next.set("offset", String(state.offset));
  }
  if (state.limit !== DEFAULT_OFFERS_LIMIT) {
    next.set("limit", String(state.limit));
  }

  return next;
}

/**
 * Check whether any non-default filter is currently active.
 */
export function hasActiveCatalogFilters(state: CatalogFilterState): boolean {
  return Boolean(
    state.q.trim() ||
      state.category ||
      state.supermarket ||
      state.minPrice.trim() ||
      state.maxPrice.trim() ||
      state.sort !== "discount_desc",
  );
}
