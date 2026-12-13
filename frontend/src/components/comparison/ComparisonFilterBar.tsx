import type {
  CategoryWithCountOut,
  ComparisonSort,
  MatchLevelFilter,
  OfferChannel,
  PriceMode,
  SupermarketOut,
} from "../../api/types";
import type {
  ComparisonFilterState,
  ComparisonMinSupermarkets,
} from "../../utils/queryParams";
import { hasActiveComparisonFilters } from "../../utils/queryParams";
import { Button } from "../ui/Button";
import { InputField } from "../ui/InputField";
import { SelectField } from "../ui/SelectField";

export interface ComparisonFilterBarProps {
  searchInput: string;
  onSearchInputChange: (value: string) => void;
  filters: ComparisonFilterState;
  categories: CategoryWithCountOut[];
  supermarkets: SupermarketOut[];
  onFilterChange: (patch: Partial<ComparisonFilterState>) => void;
  onClearFilters: () => void;
}

const SORT_OPTIONS: Array<{ value: ComparisonSort; label: string }> = [
  { value: "savings_pct_desc", label: "Maior economia (%)" },
  { value: "savings_desc", label: "Maior economia (R$)" },
  { value: "min_price_asc", label: "Menor preço" },
];

const MIN_SUPERMARKETS_OPTIONS = [
  { value: "2", label: "2 ou mais" },
  { value: "3", label: "3 ou mais" },
];

const PRICE_MODE_OPTIONS: Array<{ value: PriceMode; label: string }> = [
  { value: "best", label: "Com clube (menor preço)" },
  { value: "regular", label: "Sem clube (preço normal)" },
];

const MATCH_LEVEL_OPTIONS: Array<{ value: MatchLevelFilter; label: string }> = [
  { value: "all", label: "Todos os tipos" },
  { value: "exact", label: "Produto exato" },
  { value: "same_brand", label: "Mesma marca (por kg/L)" },
  { value: "equivalent", label: "Equivalentes (outras marcas)" },
];

const CHANNEL_OPTIONS: Array<{ value: OfferChannel; label: string }> = [
  { value: "physical", label: "Loja física (encartes)" },
  { value: "online", label: "Loja online" },
];

/**
 * Sticky desktop sidebar and compact scrollable mobile bar for comparison filters.
 */
export function ComparisonFilterBar({
  searchInput,
  onSearchInputChange,
  filters,
  categories,
  supermarkets,
  onFilterChange,
  onClearFilters,
}: ComparisonFilterBarProps) {
  const hasActive = hasActiveComparisonFilters({ ...filters, q: searchInput });

  const categoryOptions = categories.map((category) => ({
    value: category.slug,
    label: `${category.name} (${category.offer_count})`,
  }));

  const toggleSupermarket = (slug: string) => {
    const selected = filters.supermarkets.includes(slug);
    onFilterChange({
      supermarkets: selected
        ? filters.supermarkets.filter((item) => item !== slug)
        : [...filters.supermarkets, slug],
    });
  };

  return (
    <aside className="lg:sticky lg:top-20 lg:w-[280px] lg:shrink-0">
      <div
        role="search"
        aria-label="Filtrar comparações de preços"
        className="rounded-md border border-outline-variant bg-surface-container-low p-4"
      >
        <div className="mb-3 flex items-center justify-between gap-2 lg:mb-4">
          <h2 className="font-display text-lg text-on-surface">Filtros</h2>
          {hasActive ? (
            <button
              type="button"
              onClick={onClearFilters}
              className="cursor-pointer text-xs font-bold text-primary hover:underline"
            >
              Limpar
            </button>
          ) : null}
        </div>

        <form onSubmit={(event) => event.preventDefault()} className="space-y-4">
          <InputField
            label="Buscar produto"
            icon="search"
            type="search"
            value={searchInput}
            onChange={(event) => onSearchInputChange(event.target.value)}
            placeholder="Ex: café, arroz ou EAN"
          />

          <div className="hidden space-y-4 lg:block">
            <SelectField
              label="Modo de preço"
              value={filters.priceMode}
              options={PRICE_MODE_OPTIONS}
              onChange={(event) =>
                onFilterChange({ priceMode: event.target.value as PriceMode })
              }
            />

            <SelectField
              label="Tipo de comparação"
              value={filters.matchLevel}
              options={MATCH_LEVEL_OPTIONS}
              onChange={(event) =>
                onFilterChange({
                  matchLevel: event.target.value as MatchLevelFilter,
                })
              }
            />

            <SelectField
              label="Canal"
              value={filters.channel}
              placeholderOption="Todos os canais"
              options={CHANNEL_OPTIONS}
              onChange={(event) =>
                onFilterChange({
                  channel: event.target.value as OfferChannel | "",
                })
              }
            />

            <SelectField
              label="Categoria"
              value={filters.category}
              placeholderOption="Todas as categorias"
              options={categoryOptions}
              onChange={(event) =>
                onFilterChange({ category: event.target.value })
              }
            />

            <fieldset className="space-y-2">
              <legend className="text-xs font-bold tracking-wide text-on-surface-variant uppercase">
                Supermercados
              </legend>
              {supermarkets.length === 0 ? (
                <p className="text-xs text-on-surface-variant">
                  Nenhum supermercado disponível.
                </p>
              ) : (
                <div className="space-y-1.5">
                  {supermarkets.map((market) => (
                    <label
                      key={market.slug}
                      className="flex cursor-pointer items-center gap-2 text-sm text-on-surface"
                    >
                      <input
                        type="checkbox"
                        checked={filters.supermarkets.includes(market.slug)}
                        onChange={() => toggleSupermarket(market.slug)}
                        className="h-4 w-4 rounded-sm border-outline-variant accent-primary"
                      />
                      <span>{market.name}</span>
                    </label>
                  ))}
                </div>
              )}
            </fieldset>

            <SelectField
              label="Mínimo de supermercados"
              value={String(filters.minSupermarkets)}
              options={MIN_SUPERMARKETS_OPTIONS}
              onChange={(event) =>
                onFilterChange({
                  minSupermarkets: Number.parseInt(
                    event.target.value,
                    10,
                  ) as ComparisonMinSupermarkets,
                })
              }
            />

            <SelectField
              label="Ordenação"
              value={filters.sort}
              options={SORT_OPTIONS}
              onChange={(event) =>
                onFilterChange({
                  sort: event.target.value as ComparisonSort,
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

          <div className="space-y-3 lg:hidden">
            <div
              className="flex gap-2 overflow-x-auto pb-1"
              aria-label="Supermercados"
            >
              {supermarkets.map((market) => {
                const selected = filters.supermarkets.includes(market.slug);
                return (
                  <button
                    key={market.slug}
                    type="button"
                    aria-pressed={selected}
                    onClick={() => toggleSupermarket(market.slug)}
                    className={`shrink-0 cursor-pointer rounded-[4px] border px-2.5 py-1 text-xs font-bold whitespace-nowrap transition-colors duration-100 ease-out ${
                      selected
                        ? "border-primary bg-primary text-on-primary"
                        : "border-outline-variant bg-surface-container-lowest text-on-surface"
                    }`}
                  >
                    {market.name}
                  </button>
                );
              })}
            </div>

            <div className="grid grid-cols-2 gap-3">
              <SelectField
                label="Modo de preço"
                value={filters.priceMode}
                options={PRICE_MODE_OPTIONS}
                onChange={(event) =>
                  onFilterChange({ priceMode: event.target.value as PriceMode })
                }
              />

              <SelectField
                label="Tipo"
                value={filters.matchLevel}
                options={MATCH_LEVEL_OPTIONS}
                onChange={(event) =>
                  onFilterChange({
                    matchLevel: event.target.value as MatchLevelFilter,
                  })
                }
              />
            </div>

            <div className="grid grid-cols-2 gap-3">
              <SelectField
                label="Categoria"
                value={filters.category}
                placeholderOption="Todas"
                options={categoryOptions}
                onChange={(event) =>
                  onFilterChange({ category: event.target.value })
                }
              />

              <SelectField
                label="Mínimo redes"
                value={String(filters.minSupermarkets)}
                options={MIN_SUPERMARKETS_OPTIONS}
                onChange={(event) =>
                  onFilterChange({
                    minSupermarkets: Number.parseInt(
                      event.target.value,
                      10,
                    ) as ComparisonMinSupermarkets,
                  })
                }
              />
            </div>

            <SelectField
              label="Ordenação"
              value={filters.sort}
              options={SORT_OPTIONS}
              onChange={(event) =>
                onFilterChange({
                  sort: event.target.value as ComparisonSort,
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
