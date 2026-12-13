/**
 * Helpers for synchronizing catalog filter and pagination state with URLSearchParams.
 */

import type {
  ComparisonSort,
  MatchLevelFilter,
  OfferChannel,
  OfferSortOption,
  PriceMode,
} from "../api/types";

export const DEFAULT_OFFERS_LIMIT = 20;
export const DEFAULT_COMPARISON_LIMIT = 20;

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

/** Minimum number of supermarkets required for a comparison group. */
export type ComparisonMinSupermarkets = 2 | 3;

/** Normalized comparison filter state stored in the URL query string. */
export interface ComparisonFilterState {
  q: string;
  category: string;
  supermarkets: string[];
  minSupermarkets: ComparisonMinSupermarkets;
  matchLevel: MatchLevelFilter;
  priceMode: PriceMode;
  channel: OfferChannel | "";
  sort: ComparisonSort;
  offset: number;
  limit: number;
}

const COMPARISON_SORT_OPTIONS: ComparisonSort[] = [
  "savings_pct_desc",
  "savings_desc",
  "min_price_asc",
];
const MATCH_LEVEL_OPTIONS: MatchLevelFilter[] = [
  "all",
  "exact",
  "same_brand",
  "equivalent",
];
const PRICE_MODE_OPTIONS: PriceMode[] = ["best", "regular"];
const CHANNEL_OPTIONS: OfferChannel[] = ["online", "physical"];

/**
 * Return the default comparison filter state.
 */
export function getDefaultComparisonFilters(): ComparisonFilterState {
  return {
    q: "",
    category: "",
    supermarkets: [],
    minSupermarkets: 2,
    matchLevel: "all",
    priceMode: "best",
    channel: "",
    sort: "savings_pct_desc",
    offset: 0,
    limit: DEFAULT_COMPARISON_LIMIT,
  };
}

/**
 * Parse `URLSearchParams` into a normalized `ComparisonFilterState`.
 */
export function parseComparisonFilters(
  searchParams: URLSearchParams,
): ComparisonFilterState {
  const rawSort = searchParams.get("sort");
  const sort: ComparisonSort = COMPARISON_SORT_OPTIONS.includes(
    rawSort as ComparisonSort,
  )
    ? (rawSort as ComparisonSort)
    : "savings_pct_desc";

  const rawMatchLevel = searchParams.get("match_level");
  const matchLevel: MatchLevelFilter = MATCH_LEVEL_OPTIONS.includes(
    rawMatchLevel as MatchLevelFilter,
  )
    ? (rawMatchLevel as MatchLevelFilter)
    : "all";

  const rawPriceMode = searchParams.get("price_mode");
  const priceMode: PriceMode = PRICE_MODE_OPTIONS.includes(
    rawPriceMode as PriceMode,
  )
    ? (rawPriceMode as PriceMode)
    : "best";

  const rawChannel = searchParams.get("channel");
  const channel: OfferChannel | "" = CHANNEL_OPTIONS.includes(
    rawChannel as OfferChannel,
  )
    ? (rawChannel as OfferChannel)
    : "";

  const rawMinSupermarkets = Number.parseInt(
    searchParams.get("min_supermarkets") ?? "2",
    10,
  );
  const minSupermarkets: ComparisonMinSupermarkets =
    rawMinSupermarkets === 3 ? 3 : 2;

  const rawOffset = Number.parseInt(searchParams.get("offset") ?? "0", 10);
  const offset = Number.isFinite(rawOffset) && rawOffset >= 0 ? rawOffset : 0;

  const rawLimit = Number.parseInt(
    searchParams.get("limit") ?? String(DEFAULT_COMPARISON_LIMIT),
    10,
  );
  const limit =
    Number.isFinite(rawLimit) && rawLimit >= 1 && rawLimit <= 100
      ? rawLimit
      : DEFAULT_COMPARISON_LIMIT;

  const supermarkets = searchParams
    .getAll("supermarket")
    .map((slug) => slug.trim())
    .filter(Boolean);

  return {
    q: searchParams.get("q") ?? "",
    category: searchParams.get("category") ?? "",
    supermarkets,
    minSupermarkets,
    matchLevel,
    priceMode,
    channel,
    sort,
    offset,
    limit,
  };
}

/**
 * Serialize `ComparisonFilterState` to `URLSearchParams`, repeating supermarket slugs.
 */
export function serializeComparisonFilters(
  state: ComparisonFilterState,
): URLSearchParams {
  const next = new URLSearchParams();

  if (state.q.trim()) {
    next.set("q", state.q.trim());
  }
  if (state.category) {
    next.set("category", state.category);
  }
  for (const slug of state.supermarkets) {
    if (slug.trim()) {
      next.append("supermarket", slug.trim());
    }
  }
  if (state.minSupermarkets !== 2) {
    next.set("min_supermarkets", String(state.minSupermarkets));
  }
  if (state.matchLevel !== "all") {
    next.set("match_level", state.matchLevel);
  }
  if (state.priceMode !== "best") {
    next.set("price_mode", state.priceMode);
  }
  if (state.channel) {
    next.set("channel", state.channel);
  }
  if (state.sort !== "savings_pct_desc") {
    next.set("sort", state.sort);
  }
  if (state.offset > 0) {
    next.set("offset", String(state.offset));
  }
  if (state.limit !== DEFAULT_COMPARISON_LIMIT) {
    next.set("limit", String(state.limit));
  }

  return next;
}

/**
 * Check whether any non-default comparison filter is currently active.
 */
export function hasActiveComparisonFilters(
  state: ComparisonFilterState,
): boolean {
  return Boolean(
    state.q.trim() ||
      state.category ||
      state.supermarkets.length > 0 ||
      state.minSupermarkets !== 2 ||
      state.matchLevel !== "all" ||
      state.priceMode !== "best" ||
      state.channel ||
      state.sort !== "savings_pct_desc",
  );
}
