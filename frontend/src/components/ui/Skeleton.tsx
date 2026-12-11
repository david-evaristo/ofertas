/**
 * Skeleton placeholders matching Editorial Sharp card and detail layouts to prevent CLS.
 */

export function OfferCardSkeleton() {
  return (
    <div
      aria-hidden="true"
      className="flex animate-pulse flex-col justify-between rounded-md border border-outline-variant bg-surface-container-lowest p-4"
    >
      <div>
        <div className="mb-3 flex items-center justify-between">
          <div className="h-5 w-24 rounded-[4px] bg-surface-container-high" />
          <div className="h-5 w-12 rounded-[4px] bg-surface-container-high" />
        </div>
        <div className="mb-3 aspect-[4/3] w-full rounded-md bg-surface-container-low" />
        <div className="mb-2 h-3 w-28 rounded bg-surface-container-high" />
        <div className="mb-1.5 h-5 w-full rounded bg-surface-container-high" />
        <div className="h-5 w-3/4 rounded bg-surface-container-high" />
      </div>
      <div className="mt-4 border-t border-outline-variant pt-3">
        <div className="mb-2 h-7 w-28 rounded bg-surface-container-high" />
        <div className="h-3 w-40 rounded bg-surface-container-low" />
      </div>
    </div>
  );
}

export function CatalogGridSkeleton({ count = 6 }: { count?: number }) {
  return (
    <div
      aria-label="Carregando ofertas"
      className="grid grid-cols-1 gap-5 sm:grid-cols-2 lg:grid-cols-3"
    >
      {Array.from({ length: count }).map((_, index) => (
        <OfferCardSkeleton key={index} />
      ))}
    </div>
  );
}

export function CardListSkeleton({ count = 6 }: { count?: number }) {
  return (
    <div
      aria-label="Carregando itens"
      className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3"
    >
      {Array.from({ length: count }).map((_, index) => (
        <div
          key={index}
          aria-hidden="true"
          className="h-28 animate-pulse rounded-md border border-outline-variant bg-surface-container-lowest p-4"
        >
          <div className="mb-3 flex items-center justify-between">
            <div className="h-5 w-36 rounded bg-surface-container-high" />
            <div className="h-5 w-12 rounded bg-surface-container-high" />
          </div>
          <div className="h-4 w-44 rounded bg-surface-container-low" />
        </div>
      ))}
    </div>
  );
}

export function ProductDetailSkeleton() {
  return (
    <div aria-label="Carregando detalhes do produto" className="animate-pulse space-y-6">
      <div className="h-5 w-40 rounded bg-surface-container-high" />
      <div className="grid grid-cols-1 gap-6 rounded-md border border-outline-variant bg-surface-container-lowest p-6 lg:grid-cols-12">
        <div className="aspect-square rounded-md bg-surface-container-low lg:col-span-5" />
        <div className="space-y-4 lg:col-span-7">
          <div className="h-6 w-32 rounded bg-surface-container-high" />
          <div className="h-8 w-3/4 rounded bg-surface-container-high" />
          <div className="h-10 w-40 rounded bg-surface-container-high" />
          <div className="h-24 w-full rounded bg-surface-container-low" />
        </div>
      </div>
    </div>
  );
}
