/**
 * Skeleton placeholders matching the comparison page layout to prevent CLS.
 */

export function ComparisonCardSkeleton() {
  return (
    <div
      aria-hidden="true"
      className="animate-pulse rounded-md border border-outline-variant bg-surface-container-lowest p-4"
    >
      <div className="flex flex-col gap-4 sm:flex-row">
        <div className="aspect-square w-full shrink-0 rounded-md bg-surface-container-low sm:w-36" />
        <div className="flex-1 space-y-3">
          <div className="flex gap-2">
            <div className="h-5 w-28 rounded-[4px] bg-surface-container-high" />
            <div className="h-5 w-32 rounded-[4px] bg-surface-container-high" />
          </div>
          <div className="h-3 w-24 rounded bg-surface-container-low" />
          <div className="h-6 w-3/4 rounded bg-surface-container-high" />
          <div className="h-4 w-52 rounded bg-surface-container-low" />
          <div className="h-10 w-full rounded-md bg-surface-container-low" />
        </div>
      </div>
      <div className="mt-4 space-y-2 border-t border-outline-variant pt-3">
        <div className="h-3 w-40 rounded bg-surface-container-low" />
        <div className="h-16 w-full rounded-md bg-surface-container-low" />
        <div className="h-16 w-full rounded-md bg-surface-container-low" />
      </div>
    </div>
  );
}

export function ComparisonListSkeleton({ count = 4 }: { count?: number }) {
  return (
    <div aria-label="Carregando comparações" className="space-y-4">
      {Array.from({ length: count }).map((_, index) => (
        <ComparisonCardSkeleton key={index} />
      ))}
    </div>
  );
}

export function ComparisonFiltersSkeleton() {
  return (
    <div
      aria-hidden="true"
      className="space-y-3 rounded-md border border-outline-variant bg-surface-container-low p-4 lg:w-[280px]"
    >
      <div className="h-6 w-20 rounded bg-surface-container-high" />
      <div className="h-10 w-full rounded-md bg-surface-container-lowest" />
      <div className="h-10 w-full rounded-md bg-surface-container-lowest" />
      <div className="h-10 w-full rounded-md bg-surface-container-lowest" />
      <div className="h-10 w-full rounded-md bg-surface-container-lowest" />
    </div>
  );
}
