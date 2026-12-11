import { useState } from "react";

import type { CategoryWithCountOut, OfferSortOption, SupermarketOut } from "../../api/types";
import type { CatalogFilterState } from "../../utils/queryParams";
import { hasActiveCatalogFilters } from "../../utils/queryParams";
import { Button } from "../ui/Button";
import { InputField } from "../ui/InputField";
import { SelectField } from "../ui/SelectField";

export interface FilterBarProps {
  searchInput: string;
  onSearchInputChange: (value: string) => void;
  filters: CatalogFilterState;
  categories: CategoryWithCountOut[];
  supermarkets: SupermarketOut[];
  onFilterChange: (patch: Partial<CatalogFilterState>) => void;
  onClearFilters: () => void;
}

const SORT_OPTIONS = [
  { value: "discount_desc", label: "Maior desconto" },
  { value: "price_asc", label: "Menor preço" },
];

/**
 * Sticky desktop sidebar and collapsible mobile filter bar wrapped in a semantic <search> landmark.
 */
export function FilterBar({
  searchInput,
  onSearchInputChange,
  filters,
  categories,
  supermarkets,
  onFilterChange,
  onClearFilters,
}: FilterBarProps) {
  const [mobileOpen, setMobileOpen] = useState(false);
  const hasActive = hasActiveCatalogFilters({ ...filters, q: searchInput });

  const categoryOptions = categories.map((cat) => ({
    value: cat.slug,
    label: `${cat.name} (${cat.offer_count})`,
  }));

  const supermarketOptions = supermarkets.map((market) => ({
    value: market.slug,
    label: market.name,
  }));

  return (
    <aside className="lg:sticky lg:top-20 lg:w-[280px] lg:shrink-0">
      <div
        role="search"
        aria-label="Filtrar ofertas"
        className="rounded-md border border-outline-variant bg-surface-container-low p-4"
      >
        <div className="mb-3 flex items-center justify-between gap-2 lg:mb-4">
          <h2 className="font-display text-lg text-on-surface">Filtros</h2>

          <div className="flex items-center gap-2">
            {hasActive ? (
              <button
                type="button"
                onClick={onClearFilters}
                className="cursor-pointer text-xs font-bold text-primary hover:underline"
              >
                Limpar
              </button>
            ) : null}

            <button
              type="button"
              aria-expanded={mobileOpen}
              aria-controls="catalog-filter-controls"
              onClick={() => setMobileOpen((open) => !open)}
              className="inline-flex min-h-9 cursor-pointer items-center gap-1 rounded-md border border-outline-variant bg-surface-container-lowest px-2.5 py-1 text-xs font-bold text-on-surface lg:hidden"
            >
              <span className="material-symbols-outlined text-[16px]" aria-hidden="true">
                tune
              </span>
              <span>{mobileOpen ? "Ocultar" : "Mais filtros"}</span>
            </button>
          </div>
        </div>

        <form
          onSubmit={(event) => event.preventDefault()}
          className="space-y-4"
        >
          <InputField
            label="Buscar produto"
            icon="search"
            type="search"
            value={searchInput}
            onChange={(event) => onSearchInputChange(event.target.value)}
            placeholder="Ex: café, arroz, Pilão"
          />

          <div
            id="catalog-filter-controls"
            className={`${mobileOpen ? "block" : "hidden"} space-y-4 lg:block`}
          >
            <SelectField
              label="Categoria"
              value={filters.category}
              placeholderOption="Todas as categorias"
              options={categoryOptions}
              onChange={(event) =>
                onFilterChange({ category: event.target.value, offset: 0 })
              }
            />

            <SelectField
              label="Supermercado"
              value={filters.supermarket}
              placeholderOption="Todos os supermercados"
              options={supermarketOptions}
              onChange={(event) =>
                onFilterChange({ supermarket: event.target.value, offset: 0 })
              }
            />

            <div className="grid grid-cols-2 gap-3">
              <InputField
                label="Preço mín."
                type="number"
                step="0.01"
                min="0"
                placeholder="0,00"
                value={filters.minPrice}
                onChange={(event) =>
                  onFilterChange({ minPrice: event.target.value, offset: 0 })
                }
              />

              <InputField
                label="Preço máx."
                type="number"
                step="0.01"
                min="0"
                placeholder="100,00"
                value={filters.maxPrice}
                onChange={(event) =>
                  onFilterChange({ maxPrice: event.target.value, offset: 0 })
                }
              />
            </div>

            <SelectField
              label="Ordenação"
              value={filters.sort}
              options={SORT_OPTIONS}
              onChange={(event) =>
                onFilterChange({
                  sort: event.target.value as OfferSortOption,
                  offset: 0,
                })
              }
            />

            <Button
              type="button"
              variant="secondary"
              icon="filter_alt_off"
              onClick={onClearFilters}
              disabled={!hasActive}
              className="w-full"
            >
              Limpar filtros
            </Button>
          </div>
        </form>
      </div>
    </aside>
  );
}
