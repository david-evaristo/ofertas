import { Button } from "../ui/Button";

export interface ComparisonEmptyStateProps {
  hasActiveFilters: boolean;
  onClearFilters: () => void;
}

/**
 * Empty state explaining that comparison requires the same EAN at two or more chains.
 */
export function ComparisonEmptyState({
  hasActiveFilters,
  onClearFilters,
}: ComparisonEmptyStateProps) {
  return (
    <div className="flex flex-col items-center justify-center gap-3 rounded-md border border-outline-variant bg-surface-container-low px-6 py-12 text-center">
      <span
        className="material-symbols-outlined text-[40px] text-outline"
        aria-hidden="true"
      >
        compare_arrows
      </span>
      <h2 className="font-display text-xl text-on-surface">
        Nenhum produto com correspondência
      </h2>
      <p className="max-w-lg text-sm text-on-surface-variant">
        A comparação usa o mesmo código EAN para encontrar produtos equivalentes
        em pelo menos dois supermercados. Produtos sem EAN ou presentes em apenas
        uma rede não aparecem aqui.
      </p>
      {hasActiveFilters ? (
        <Button
          type="button"
          variant="secondary"
          icon="filter_alt_off"
          onClick={onClearFilters}
        >
          Limpar filtros
        </Button>
      ) : null}
    </div>
  );
}
