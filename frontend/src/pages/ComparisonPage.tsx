import { useCallback, useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";

import {
  fetchCategories,
  fetchProductComparisons,
  fetchSupermarkets,
} from "../api/endpoints";
import { ComparisonCard } from "../components/comparison/ComparisonCard";
import { ComparisonEmptyState } from "../components/comparison/ComparisonEmptyState";
import { ComparisonFilterBar } from "../components/comparison/ComparisonFilterBar";
import { ComparisonListItem } from "../components/comparison/ComparisonListItem";
import {
  ComparisonCompactListSkeleton,
  ComparisonListSkeleton,
} from "../components/comparison/ComparisonSkeleton";
import { Alert } from "../components/ui/Alert";
import { Badge } from "../components/ui/Badge";
import { Pagination } from "../components/ui/Pagination";
import { ViewModeToggle } from "../components/ui/ViewModeToggle";
import { useAsyncData } from "../hooks/useAsyncData";
import { useDebouncedValue } from "../hooks/useDebouncedValue";
import { useViewMode } from "../hooks/useViewMode";
import {
  type ComparisonFilterState,
  getDefaultComparisonFilters,
  hasActiveComparisonFilters,
  parseComparisonFilters,
  serializeComparisonFilters,
} from "../utils/queryParams";

/**
 * Cross-supermarket comparison page (`/comparar`) with URL-synced filters and pagination.
 */
export function ComparisonPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const filters = useMemo(
    () => parseComparisonFilters(searchParams),
    [searchParams],
  );
  const [searchInput, setSearchInput] = useState(filters.q);
  const debouncedSearch = useDebouncedValue(searchInput, 300);
  const [viewMode, setViewMode] = useViewMode(
    "ofertas:comparison_view_mode",
    "list",
  );

  useEffect(() => {
    document.title = "Comparar preços | Se Ta Caro Não Compra";
  }, []);

  useEffect(() => {
    setSearchInput(filters.q);
  }, [filters.q]);

  const updateFilters = useCallback(
    (patch: Partial<ComparisonFilterState>) => {
      const next: ComparisonFilterState = { ...filters, ...patch };
      if (patch.offset === undefined) {
        next.offset = 0;
      }
      setSearchParams(serializeComparisonFilters(next), { replace: true });
    },
    [filters, setSearchParams],
  );

  useEffect(() => {
    if (debouncedSearch !== searchInput) {
      return;
    }
    const trimmed = debouncedSearch.trim();
    if (trimmed !== filters.q) {
      updateFilters({ q: trimmed });
    }
  }, [debouncedSearch, searchInput, filters.q, updateFilters]);

  const handleClearFilters = useCallback(() => {
    setSearchInput("");
    setSearchParams(serializeComparisonFilters(getDefaultComparisonFilters()), {
      replace: true,
    });
  }, [setSearchParams]);

  const supermarketKey = filters.supermarkets.join(",");

  const categoriesState = useAsyncData(
    (signal) =>
      fetchCategories(
        {
          limit: 100,
          only_comparable: true,
          supermarket:
            filters.supermarkets.length > 0 ? filters.supermarkets : undefined,
          min_supermarkets: filters.minSupermarkets,
          match_level: filters.matchLevel,
          price_mode: filters.priceMode,
          channel: filters.channel || undefined,
        },
        signal,
      ),
    [
      supermarketKey,
      filters.minSupermarkets,
      filters.matchLevel,
      filters.priceMode,
      filters.channel,
    ],
  );

  const supermarketsState = useAsyncData(
    (signal) => fetchSupermarkets({ limit: 100 }, signal),
    [],
  );

  const comparisonsState = useAsyncData(
    (signal) =>
      fetchProductComparisons(
        {
          q: filters.q || undefined,
          category: filters.category || undefined,
          supermarket:
            filters.supermarkets.length > 0 ? filters.supermarkets : undefined,
          min_supermarkets: filters.minSupermarkets,
          match_level: filters.matchLevel,
          price_mode: filters.priceMode,
          channel: filters.channel || undefined,
          sort: filters.sort,
          limit: filters.limit,
          offset: filters.offset,
        },
        signal,
      ),
    [
      filters.q,
      filters.category,
      supermarketKey,
      filters.minSupermarkets,
      filters.matchLevel,
      filters.priceMode,
      filters.channel,
      filters.sort,
      filters.limit,
      filters.offset,
    ],
  );

  const categories = categoriesState.data?.items ?? [];
  const supermarkets = supermarketsState.data?.items ?? [];
  const hasActiveFilters = hasActiveComparisonFilters({
    ...filters,
    q: searchInput,
  });

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-3 border-b border-outline-variant pb-4 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <h1 className="font-display text-3xl leading-tight text-on-surface sm:text-[40px] sm:leading-[46px]">
            Comparar preços
          </h1>
          <p className="mt-1 text-sm text-on-surface-variant sm:text-base">
            Veja o mesmo produto em supermercados diferentes e destaque a maior
            economia.
          </p>
        </div>
        <Badge variant="success" className="self-start sm:self-auto">
          <span
            className="material-symbols-outlined text-[16px]"
            aria-hidden="true"
          >
            join_inner
          </span>
          <span>Correspondência por EAN</span>
        </Badge>
      </div>

      <div className="flex flex-col gap-6 lg:flex-row lg:items-start">
        <ComparisonFilterBar
          searchInput={searchInput}
          onSearchInputChange={setSearchInput}
          filters={filters}
          categories={categories}
          supermarkets={supermarkets}
          onFilterChange={updateFilters}
          onClearFilters={handleClearFilters}
        />

        <section
          aria-label="Resultados da comparação de preços"
          className="min-w-0 flex-1 space-y-5"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="text-sm font-medium text-on-surface-variant">
              {comparisonsState.loading
                ? "Buscando comparações..."
                : comparisonsState.data
                  ? `${comparisonsState.data.total} produto${
                      comparisonsState.data.total === 1 ? "" : "s"
                    } com correspondência`
                  : "Comparações"}
            </p>

            <ViewModeToggle value={viewMode} onChange={setViewMode} />
          </div>

          {comparisonsState.loading ? (
            viewMode === "list" ? (
              <ComparisonCompactListSkeleton count={4} />
            ) : (
              <ComparisonListSkeleton count={4} />
            )
          ) : comparisonsState.error ? (
            <Alert
              variant="error"
              title="Não foi possível carregar as comparações"
              onRetry={comparisonsState.retry}
            >
              {comparisonsState.error.detail}
            </Alert>
          ) : comparisonsState.data &&
            comparisonsState.data.items.length === 0 ? (
            <ComparisonEmptyState
              hasActiveFilters={hasActiveFilters}
              onClearFilters={handleClearFilters}
            />
          ) : comparisonsState.data ? (
            <>
              {viewMode === "list" ? (
                <div className="space-y-3">
                  {comparisonsState.data.items.map((comparison) => (
                    <ComparisonListItem
                      key={`${comparison.ean ?? comparison.name}-${comparison.offers[0]?.product_id ?? "none"}`}
                      comparison={comparison}
                    />
                  ))}
                </div>
              ) : (
                <div className="grid grid-cols-1 gap-5 xl:grid-cols-2">
                  {comparisonsState.data.items.map((comparison) => (
                    <ComparisonCard
                      key={`${comparison.ean ?? comparison.name}-${comparison.offers[0]?.product_id ?? "none"}`}
                      comparison={comparison}
                    />
                  ))}
                </div>
              )}

              <Pagination
                total={comparisonsState.data.total}
                limit={comparisonsState.data.limit}
                offset={comparisonsState.data.offset}
                onPageChange={(nextOffset) =>
                  updateFilters({ offset: nextOffset })
                }
              />
            </>
          ) : null}
        </section>
      </div>
    </div>
  );
}
