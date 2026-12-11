import { Button } from "./Button";

export interface PaginationProps {
  total: number;
  limit: number;
  offset: number;
  onPageChange: (nextOffset: number) => void;
}

/**
 * Pagination bar computing current page and total pages from total, limit, and offset.
 */
export function Pagination({
  total,
  limit,
  offset,
  onPageChange,
}: PaginationProps) {
  if (total <= limit && offset === 0) {
    return null;
  }

  const safeLimit = Math.max(1, limit);
  const totalPages = Math.max(1, Math.ceil(total / safeLimit));
  const currentPage = Math.min(totalPages, Math.floor(offset / safeLimit) + 1);
  const hasPrev = offset > 0;
  const hasNext = offset + safeLimit < total;

  return (
    <nav
      aria-label="Paginação"
      className="flex flex-wrap items-center justify-between gap-3 rounded-md border border-outline-variant bg-surface-container-low px-4 py-3"
    >
      <p className="text-sm text-on-surface-variant">
        Página <span className="font-mono-tabular font-bold text-on-surface">{currentPage}</span> de{" "}
        <span className="font-mono-tabular font-bold text-on-surface">{totalPages}</span>{" "}
        <span className="text-xs">({total} itens)</span>
      </p>

      <div className="flex items-center gap-2">
        <Button
          type="button"
          variant="secondary"
          icon="chevron_left"
          disabled={!hasPrev}
          onClick={() => onPageChange(Math.max(0, offset - safeLimit))}
        >
          Anterior
        </Button>
        <Button
          type="button"
          variant="secondary"
          disabled={!hasNext}
          onClick={() => onPageChange(offset + safeLimit)}
        >
          Próxima
          <span className="material-symbols-outlined text-[18px]" aria-hidden="true">
            chevron_right
          </span>
        </Button>
      </div>
    </nav>
  );
}
