/**
 * Endpoint functions for every read-only backend route consumed by the SPA.
 */

import { apiGet } from "./client";
import type {
  CategoryWithCountOut,
  HealthOut,
  OfferOut,
  OffersQueryParams,
  PaginatedResponse,
  ProductDetailOut,
  StoreOut,
  SupermarketOut,
} from "./types";

/**
 * Fetch API and SQLite database health status.
 */
export function fetchHealth(signal?: AbortSignal): Promise<HealthOut> {
  return apiGet<HealthOut>("/health", { signal });
}

/**
 * Fetch paginated active offers with optional search, filters, and sort order.
 */
export function fetchOffers(
  params: OffersQueryParams,
  signal?: AbortSignal,
): Promise<PaginatedResponse<OfferOut>> {
  return apiGet<PaginatedResponse<OfferOut>>("/offers", {
    params: {
      q: params.q,
      category: params.category,
      supermarket: params.supermarket,
      min_price: params.min_price,
      max_price: params.max_price,
      sort: params.sort,
      limit: params.limit,
      offset: params.offset,
    },
    signal,
  });
}

/**
 * Fetch detailed metadata, active offer, and price history for a product.
 */
export function fetchProductDetail(
  productId: number | string,
  signal?: AbortSignal,
): Promise<ProductDetailOut> {
  return apiGet<ProductDetailOut>(`/products/${encodeURIComponent(String(productId))}`, {
    signal,
  });
}

/**
 * Fetch paginated categories with active offer counts.
 */
export function fetchCategories(
  params?: { limit?: number; offset?: number },
  signal?: AbortSignal,
): Promise<PaginatedResponse<CategoryWithCountOut>> {
  return apiGet<PaginatedResponse<CategoryWithCountOut>>("/categories", {
    params,
    signal,
  });
}

/**
 * Fetch paginated supermarket chains.
 */
export function fetchSupermarkets(
  params?: { limit?: number; offset?: number },
  signal?: AbortSignal,
): Promise<PaginatedResponse<SupermarketOut>> {
  return apiGet<PaginatedResponse<SupermarketOut>>("/supermarkets", {
    params,
    signal,
  });
}

/**
 * Fetch paginated monitored stores for a specific supermarket chain.
 */
export function fetchSupermarketStores(
  slug: string,
  params?: { limit?: number; offset?: number },
  signal?: AbortSignal,
): Promise<PaginatedResponse<StoreOut>> {
  return apiGet<PaginatedResponse<StoreOut>>(
    `/supermarkets/${encodeURIComponent(slug)}/stores`,
    {
      params,
      signal,
    },
  );
}
