import { useCallback, useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";

import { fetchCategories, fetchOffers, fetchSupermarkets } from "../api/endpoints";
import { FilterBar } from "../components/catalog/FilterBar";
import { OfferCard } from "../components/catalog/OfferCard";
import { OfferListItem } from "../components/catalog/OfferListItem";
import { Alert } from "../components/ui/Alert";
import { Button } from "../components/ui/Button";
import { Pagination } from "../components/ui/Pagination";
import {
  CatalogGridSkeleton,
  CatalogListSkeleton,
} from "../components/ui/Skeleton";
import { ViewModeToggle } from "../components/ui/ViewModeToggle";
import { useAsyncData } from "../hooks/useAsyncData";
import { useDebouncedValue } from "../hooks/useDebouncedValue";
import { useViewMode } from "../hooks/useViewMode";
import {
  type CatalogFilterState,
  getDefaultCatalogFilters,
  parseCatalogFilters,
  serializeCatalogFilters,
} from "../utils/queryParams";

/**
 * Active offers catalog page (`/`) with URL-synced filters, debounced search, and pagination.
 */
export function CatalogPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const filters = useMemo(() => parseCatalogFilters(searchParams), [searchParams]);
  const [searchInput, setSearchInput] = useState(filters.q);
  const debouncedSearch = useDebouncedValue(searchInput, 300);
  const [viewMode, setViewMode] = useViewMode(
    "ofertas:catalog_view_mode",
    "grid",
  );

  useEffect(() => {
    document.title = "Se Ta Caro Não Compra | Catálogo de Ofertas";
  }, []);

  useEffect(() => {
    setSearchInput(filters.q);
  }, [filters.q]);

  const updateFilters = useCallback(
    (patch: Partial<CatalogFilterState>) => {
      const next: CatalogFilterState = { ...filters, ...patch };
      setSearchParams(serializeCatalogFilters(next), { replace: true });
    },
    [filters, setSearchParams],
  );

  useEffect(() => {
    if (debouncedSearch !== searchInput) {
      return;
    }
    const trimmed = debouncedSearch.trim();
    if (trimmed !== filters.q) {
      updateFilters({ q: trimmed, offset: 0 });
    }
  }, [debouncedSearch, searchInput, filters.q, updateFilters]);

  const handleClearFilters = useCallback(() => {
    setSearchInput("");
    setSearchParams(serializeCatalogFilters(getDefaultCatalogFilters()), {
      replace: true,
    });
  }, [setSearchParams]);

  const categoriesState = useAsyncData(
    (signal) => fetchCategories({ limit: 100 }, signal),
    [],
  );

  const supermarketsState = useAsyncData(
    (signal) => fetchSupermarkets({ limit: 100 }, signal),
    [],
  );

  const offersState = useAsyncData(
    (signal) =>
      fetchOffers(
        {
          q: filters.q || undefined,
          category: filters.category || undefined,
          supermarket: filters.supermarket || undefined,
          min_price: filters.minPrice || undefined,
          max_price: filters.maxPrice || undefined,
          sort: filters.sort,
          limit: filters.limit,
          offset: filters.offset,
        },
        signal,
      ),
    [
      filters.q,
      filters.category,
      filters.supermarket,
      filters.minPrice,
      filters.maxPrice,
      filters.sort,
      filters.limit,
      filters.offset,
    ],
  );

  const categories = categoriesState.data?.items ?? [];
  const supermarkets = supermarketsState.data?.items ?? [];

  return (
    <div className="space-y-6">
      <div className="border-b border-outline-variant pb-4">
        <h1 className="font-display text-3xl leading-tight text-on-surface sm:text-[40px] sm:leading-[46px]">
          Se Ta Caro Não Compra
        </h1>
        <p className="mt-1 text-sm text-on-surface-variant sm:text-base">
          Compare promoções ativas coletadas dos supermercados locais.
        </p>
      </div>

      <div className="flex flex-col gap-6 lg:flex-row lg:items-start">
        <FilterBar
          searchInput={searchInput}
          onSearchInputChange={setSearchInput}
          filters={filters}
          categories={categories}
          supermarkets={supermarkets}
          onFilterChange={updateFilters}
          onClearFilters={handleClearFilters}
        />

        <section aria-label="Resultados de ofertas" className="min-w-0 flex-1 space-y-5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="text-sm font-medium text-on-surface-variant">
              {offersState.loading
                ? "Buscando ofertas..."
                : offersState.data
                  ? `${offersState.data.total} oferta${offersState.data.total === 1 ? "" : "s"} encontrada${offersState.data.total === 1 ? "" : "s"}`
                  : "Ofertas"}
            </p>

            <ViewModeToggle value={viewMode} onChange={setViewMode} />
          </div>

          {offersState.loading ? (
            viewMode === "list" ? (
              <CatalogListSkeleton count={6} />
            ) : (
              <CatalogGridSkeleton count={6} />
            )
          ) : offersState.error ? (
            <Alert
              variant="error"
              title="Não foi possível carregar as ofertas"
              onRetry={offersState.retry}
            >
              {offersState.error.detail}
            </Alert>
          ) : offersState.data && offersState.data.items.length === 0 ? (
            <div className="flex flex-col items-center justify-center gap-3 rounded-md border border-outline-variant bg-surface-container-low px-6 py-12 text-center">
              <span
                className="material-symbols-outlined text-[40px] text-outline"
                aria-hidden="true"
              >
                search_off
              </span>
              <h2 className="font-display text-xl text-on-surface">
                Nenhuma oferta encontrada
              </h2>
              <p className="max-w-md text-sm text-on-surface-variant">
                Tente ajustar os termos de busca ou remover alguns filtros para ver mais resultados.
              </p>
              <Button
                type="button"
                variant="secondary"
                icon="filter_alt_off"
                onClick={handleClearFilters}
              >
                Limpar filtros
              </Button>
            </div>
          ) : offersState.data ? (
            <>
              {viewMode === "list" ? (
                <div className="flex flex-col gap-3">
                  {offersState.data.items.map((offer) => (
                    <OfferListItem key={offer.id} offer={offer} />
                  ))}
                </div>
              ) : (
                <div className="grid grid-cols-1 gap-5 sm:grid-cols-2 lg:grid-cols-3">
                  {offersState.data.items.map((offer) => (
                    <OfferCard key={offer.id} offer={offer} />
                  ))}
                </div>
              )}

              <Pagination
                total={offersState.data.total}
                limit={offersState.data.limit}
                offset={offersState.data.offset}
                onPageChange={(nextOffset) => updateFilters({ offset: nextOffset })}
              />
            </>
          ) : null}
        </section>
      </div>
    </div>
  );
}
