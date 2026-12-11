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
