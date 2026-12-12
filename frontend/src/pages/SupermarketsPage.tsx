import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";

import { fetchSupermarkets, fetchSupermarketStores } from "../api/endpoints";
import { Alert } from "../components/ui/Alert";
import { Badge } from "../components/ui/Badge";
import { CardListSkeleton } from "../components/ui/Skeleton";
import { useAsyncData } from "../hooks/useAsyncData";

/**
 * Supermarkets directory page (`/supermercados`) with chain list and monitored stores panel.
 */
export function SupermarketsPage() {
  const [selectedSlug, setSelectedSlug] = useState<string | null>(null);

  useEffect(() => {
    document.title = "Supermercados | Se Ta Caro Não Compra";
  }, []);

  const supermarketsState = useAsyncData(
    (signal) => fetchSupermarkets({ limit: 100 }, signal),
    [],
  );

  const supermarkets = useMemo(
    () => supermarketsState.data?.items ?? [],
    [supermarketsState.data],
  );

  useEffect(() => {
    if (!selectedSlug && supermarkets.length > 0) {
      setSelectedSlug(supermarkets[0].slug);
    }
  }, [selectedSlug, supermarkets]);

  const activeSupermarket =
    supermarkets.find((item) => item.slug === selectedSlug) ?? supermarkets[0] ?? null;

  const storesState = useAsyncData(
    (signal) => {
      if (!activeSupermarket) {
        return Promise.resolve({ items: [], total: 0, limit: 100, offset: 0 });
      }
      return fetchSupermarketStores(activeSupermarket.slug, { limit: 100 }, signal);
    },
    [activeSupermarket?.slug],
  );

  return (
    <div className="space-y-6">
      <div className="border-b border-outline-variant pb-4">
        <h1 className="font-display text-3xl leading-tight text-on-surface sm:text-[40px] sm:leading-[46px]">
          Supermercados
        </h1>
        <p className="mt-1 text-sm text-on-surface-variant sm:text-base">
          Redes e lojas regionais monitoradas em São Carlos/SP.
        </p>
      </div>

      {supermarketsState.loading ? (
        <CardListSkeleton count={4} />
      ) : supermarketsState.error ? (
        <Alert
          variant="error"
          title="Não foi possível carregar os supermercados"
          onRetry={supermarketsState.retry}
        >
          {supermarketsState.error.detail}
        </Alert>
      ) : supermarkets.length === 0 ? (
        <Alert variant="info">Nenhum supermercado cadastrado no momento.</Alert>
      ) : (
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
          <section aria-label="Redes de supermercados" className="space-y-4 lg:col-span-7">
            <ul className="space-y-4">
              {supermarkets.map((market) => {
                const isSelected = activeSupermarket?.slug === market.slug;
                return (
                  <li key={market.id}>
                    <div
                      className={`rounded-md border p-5 transition-colors duration-100 ease-out ${
                        isSelected
                          ? "border-primary bg-surface-container-low"
                          : "border-outline-variant bg-surface-container-lowest"
                      }`}
                    >
                      <div className="flex flex-wrap items-start justify-between gap-3">
                        <div>
                          <div className="flex flex-wrap items-center gap-2">
                            <h2 className="font-display text-xl text-on-surface">
                              {market.name}
                            </h2>
                            <Badge variant="dot">{market.slug}</Badge>
                          </div>
                          <p className="mt-1 text-sm text-on-surface-variant">{market.city}</p>
                        </div>

                        <button
                          type="button"
                          onClick={() => setSelectedSlug(market.slug)}
                          aria-pressed={isSelected}
                          className={`min-h-9 cursor-pointer rounded-md border px-3 py-1.5 text-xs font-bold transition-colors duration-100 ease-out ${
                            isSelected
                              ? "border-primary bg-primary text-on-primary"
                              : "border-outline-variant bg-surface-container-lowest text-on-surface hover:bg-surface-container-high"
                          }`}
                        >
                          {isSelected ? "Selecionado" : "Ver lojas"}
                        </button>
                      </div>

                      <div className="mt-4 flex flex-wrap items-center gap-4 border-t border-outline-variant pt-3 text-xs font-bold">
                        <Link
                          to={`/?supermarket=${encodeURIComponent(market.slug)}`}
                          className="inline-flex items-center gap-1 text-primary hover:underline"
                        >
                          <span>Ver ofertas da rede</span>
                          <span className="material-symbols-outlined text-[16px]" aria-hidden="true">
                            arrow_forward
                          </span>
                        </Link>

                        <a
                          href={market.website}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="inline-flex items-center gap-1 text-on-surface-variant hover:text-on-surface hover:underline"
                        >
                          <span>Site oficial</span>
                          <span className="material-symbols-outlined text-[15px]" aria-hidden="true">
                            open_in_new
                          </span>
                        </a>
                      </div>
                    </div>
                  </li>
                );
              })}
            </ul>
          </section>

          <aside
            aria-label="Lojas monitoradas"
            className="rounded-md border border-outline-variant bg-surface-container-low p-5 lg:col-span-5"
          >
            <h2 className="font-display text-xl text-on-surface">Lojas monitoradas</h2>
            {activeSupermarket ? (
              <p className="mt-1 text-sm text-on-surface-variant">
                Unidades de <strong className="text-on-surface">{activeSupermarket.name}</strong>
              </p>
            ) : null}

            <div className="mt-4">
              {storesState.loading ? (
                <p className="text-sm text-on-surface-variant">Carregando lojas...</p>
              ) : storesState.error ? (
                <Alert
                  variant="error"
                  title="Erro ao carregar lojas"
                  onRetry={storesState.retry}
                >
                  {storesState.error.detail}
                </Alert>
              ) : storesState.data && storesState.data.items.length === 0 ? (
                <p className="text-sm text-on-surface-variant">
                  Nenhuma loja registrada para esta rede.
                </p>
              ) : storesState.data ? (
                <ul className="space-y-3">
                  {storesState.data.items.map((store) => (
                    <li
                      key={store.id}
                      className="rounded-md border border-outline-variant bg-surface-container-lowest p-3.5"
                    >
                      <p className="font-bold text-on-surface">{store.name}</p>
                      <div className="mt-1 flex flex-wrap items-center justify-between gap-2 text-xs text-on-surface-variant">
                        <span>{store.city}</span>
                        <Badge variant="numeric">CEP/Região: {store.region_key}</Badge>
                      </div>
                    </li>
                  ))}
                </ul>
              ) : null}
            </div>
          </aside>
        </div>
      )}
    </div>
  );
}
