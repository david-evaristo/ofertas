import { useEffect, useState } from "react";
import { Link } from "react-router-dom";

import { fetchCategories } from "../api/endpoints";
import { Alert } from "../components/ui/Alert";
import { Badge } from "../components/ui/Badge";
import { Pagination } from "../components/ui/Pagination";
import { CardListSkeleton } from "../components/ui/Skeleton";
import { useAsyncData } from "../hooks/useAsyncData";

const PAGE_LIMIT = 24;

/**
 * Categories index page (`/categorias`) displaying active offer counts and filtered links.
 */
export function CategoriesPage() {
  const [offset, setOffset] = useState(0);

  useEffect(() => {
    document.title = "Categorias | Se Ta Caro Não Compra";
  }, []);

  const { data, loading, error, retry } = useAsyncData(
    (signal) => fetchCategories({ limit: PAGE_LIMIT, offset }, signal),
    [offset],
  );

  return (
    <div className="space-y-6">
      <div className="border-b border-outline-variant pb-4">
        <h1 className="font-display text-3xl leading-tight text-on-surface sm:text-[40px] sm:leading-[46px]">
          Categorias
        </h1>
        <p className="mt-1 text-sm text-on-surface-variant sm:text-base">
          Navegue pelas categorias monitoradas e filtre as ofertas ativas.
        </p>
      </div>

      {loading ? (
        <CardListSkeleton count={9} />
      ) : error ? (
        <Alert
          variant="error"
          title="Não foi possível carregar as categorias"
          onRetry={retry}
        >
          {error.detail}
        </Alert>
      ) : data && data.items.length === 0 ? (
        <Alert variant="info">Nenhuma categoria encontrada no momento.</Alert>
      ) : data ? (
        <>
          <ul className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
            {data.items.map((category) => (
              <li key={category.id}>
                <Link
                  to={`/?category=${encodeURIComponent(category.slug)}`}
                  className="flex h-full flex-col justify-between gap-4 rounded-md border border-outline-variant bg-surface-container-lowest p-5 transition-colors duration-100 ease-out hover:border-primary hover:bg-surface-container-low"
                >
                  <div className="flex items-start justify-between gap-3">
                    <h2 className="font-display text-lg text-on-surface">
                      {category.name}
                    </h2>
                    <Badge variant="numeric">{category.offer_count}</Badge>
                  </div>

                  <span className="inline-flex items-center gap-1 text-xs font-bold text-primary">
                    <span>Ver ofertas da categoria</span>
                    <span className="material-symbols-outlined text-[16px]" aria-hidden="true">
                      arrow_forward
                    </span>
                  </span>
                </Link>
              </li>
            ))}
          </ul>

          <Pagination
            total={data.total}
            limit={data.limit}
            offset={data.offset}
            onPageChange={setOffset}
          />
        </>
      ) : null}
    </div>
  );
}
