/**
 * TypeScript contracts mirroring backend Pydantic schemas in `app/domain/schemas.py`.
 */

/** Decimal serialized by FastAPI/Pydantic as string or number. */
export type DecimalValue = string | number;

/** Generic paginated response envelope. */
export interface PaginatedResponse<T> {
  items: T[];
  total: number;
  limit: number;
  offset: number;
}

/** Response payload for `GET /health`. */
export interface HealthOut {
  status: string;
  database: string;
}

/** Supermarket chain summary. */
export interface SupermarketOut {
  id: number;
  slug: string;
  name: string;
  website: string;
  city: string;
}

/** Monitored physical or regional store for a supermarket. */
export interface StoreOut {
  id: number;
  supermarket_id: number;
  name: string;
  city: string;
  region_key: string;
}

/** Product category summary. */
export interface CategoryOut {
  id: number;
  name: string;
  slug: string;
}

/** Product category with active offer count. */
export interface CategoryWithCountOut extends CategoryOut {
  offer_count: number;
}

/** Compact active offer attached to a product detail payload. */
export interface OfferSummaryOut {
  id: number;
  store_id: number | null;
  current_price: DecimalValue;
  previous_price: DecimalValue | null;
  discount_pct: DecimalValue | null;
  valid_from: string | null;
  valid_until: string | null;
  is_active: boolean;
  source_url: string;
  collected_at: string;
}

/** Offer listing item returned by `GET /offers`. */
export interface OfferOut {
  id: number;
  product_id: number;
  product_name: string;
  brand: string | null;
  unit: string;
  image_url: string | null;
  category_name: string | null;
  category_slug: string | null;
  supermarket_slug: string;
  supermarket_name: string;
  store_id: number | null;
  current_price: DecimalValue;
  previous_price: DecimalValue | null;
  discount_pct: DecimalValue | null;
  valid_from: string | null;
  valid_until: string | null;
  is_active: boolean;
  source_url: string;
  collected_at: string;
}

/** Historical price snapshot for a product. */
export interface PriceHistoryOut {
  id: number;
  product_id: number;
  store_id: number | null;
  current_price: DecimalValue;
  previous_price: DecimalValue | null;
  collected_at: string;
}

/** Full product detail returned by `GET /products/{product_id}`. */
export interface ProductDetailOut {
  id: number;
  supermarket_id: number;
  supermarket_slug: string;
  supermarket_name: string;
  external_id: string | null;
  sku_id: string | null;
  ean: string | null;
  name: string;
  description: string | null;
  brand: string | null;
  unit: string;
  image_url: string | null;
  category: CategoryOut | null;
  active_offer: OfferSummaryOut | null;
  updated_at: string;
  price_history: PriceHistoryOut[];
}

/** Supported sort orders for `GET /offers`. */
export type OfferSortOption = "discount_desc" | "price_asc";

/** Strategy used to match equivalent products across supermarkets. */
export type ComparisonMatchType = "ean" | "canonical";

/** Comparison granularity level. */
export type ComparisonMatchLevel = "exact" | "same_brand" | "equivalent";

/** Filter value for comparison match level. */
export type MatchLevelFilter = ComparisonMatchLevel | "all";

/** Pricing mode used in cross-supermarket comparisons. */
export type PriceMode = "best" | "regular";

/** Channel where an offer was collected. */
export type OfferChannel = "online" | "physical";

/** Canonical base unit for unit price comparisons. */
export type BaseUnit = "kg" | "l" | "un";

/** Supported sort orders for `GET /products/compare`. */
export type ComparisonSort = "savings_pct_desc" | "savings_desc" | "min_price_asc";

/** Best active offer for a product at a single supermarket. */
export interface ComparisonOfferOut {
  supermarket_id: number;
  supermarket_slug: string;
  supermarket_name: string;
  product_id: number;
  product_name: string;
  brand?: string | null;
  unit?: string;
  store_id: number | null;
  channel?: OfferChannel;
  current_price: DecimalValue;
  previous_price: DecimalValue | null;
  club_price?: DecimalValue | null;
  club_type?: string | null;
  requires_membership?: boolean;
  effective_price?: DecimalValue | null;
  price_is_club?: boolean;
  base_unit?: BaseUnit | null;
  base_quantity?: DecimalValue | null;
  unit_price?: DecimalValue | null;
  discount_pct: DecimalValue | null;
  valid_from: string | null;
  valid_until: string | null;
  source_url: string;
  collected_at: string;
}

/** Cross-supermarket price comparison group for a matched product. */
export interface ProductComparisonOut {
  ean: string | null;
  match_type: ComparisonMatchType;
  match_level?: ComparisonMatchLevel;
  match_score?: number;
  price_mode?: PriceMode;
  comparison_unit?: BaseUnit | null;
  name: string;
  brand: string | null;
  unit: string;
  image_url: string | null;
  category: CategoryOut | null;
  supermarket_count: number;
  min_price: DecimalValue;
  max_price: DecimalValue;
  savings_amount: DecimalValue;
  savings_pct: DecimalValue;
  best_supermarket_slug: string;
  offers: ComparisonOfferOut[];
}

/** Query parameters accepted by `GET /products/compare`. */
export interface ComparisonQueryParams {
  q?: string;
  category?: string;
  supermarket?: string[];
  min_supermarkets?: number;
  match_level?: MatchLevelFilter;
  price_mode?: PriceMode;
  channel?: OfferChannel;
  sort?: ComparisonSort;
  limit?: number;
  offset?: number;
}

/** Query parameters accepted by `GET /offers`. */
export interface OffersQueryParams {
  q?: string;
  category?: string;
  supermarket?: string;
  min_price?: string;
  max_price?: string;
  sort?: OfferSortOption;
  limit?: number;
  offset?: number;
}
