import { useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";

import { fetchProductComparison, fetchProductDetail } from "../api/endpoints";
import type { ProductComparisonOut } from "../api/types";
import { ComparisonCard } from "../components/comparison/ComparisonCard";
import { ComparisonListSkeleton } from "../components/comparison/ComparisonSkeleton";
import { PriceHistoryChart } from "../components/product/PriceHistoryChart";
import { ProductMetadata } from "../components/product/ProductMetadata";
import { Alert } from "../components/ui/Alert";
import { Badge } from "../components/ui/Badge";
import { ProductDetailSkeleton } from "../components/ui/Skeleton";
import { useAsyncData } from "../hooks/useAsyncData";
import {
  formatCurrencyBrl,
  formatDiscountPct,
  formatTimestampSp,
  parseDecimal,
} from "../utils/format";

/**
 * Product detail page (`/produtos/:id`) showing active offer, metadata, and price history chart.
 */
export function ProductDetailPage() {
  const { id } = useParams<{ id: string }>();
  const [imageFailed, setImageFailed] = useState(false);

  const { data: product, loading, error, retry } = useAsyncData(
    (signal) => fetchProductDetail(id ?? "", signal),
    [id],
  );

  const comparisonState = useAsyncData<ProductComparisonOut | null>(
    (signal) => {
      if (!product || !product.active_offer) {
        return Promise.resolve(null);
      }
      return fetchProductComparison(id ?? "", signal);
    },
    [id, product?.active_offer?.id],
  );

  useEffect(() => {
    setImageFailed(false);
  }, [id]);

  useEffect(() => {
    if (product) {
      document.title = `${product.name} | Se Ta Caro Não Compra`;
    } else if (error?.status === 404) {
      document.title = "Produto não encontrado | Se Ta Caro Não Compra";
    } else {
      document.title = "Detalhe do Produto | Se Ta Caro Não Compra";
    }
  }, [product, error]);

  return (
    <div className="space-y-6">
      <nav aria-label="Breadcrumb">
        <Link
          to="/"
          className="inline-flex items-center gap-1.5 text-sm font-bold text-primary hover:underline"
        >
          <span className="material-symbols-outlined text-[18px]" aria-hidden="true">
            arrow_back
          </span>
          <span>Voltar para ofertas</span>
        </Link>
      </nav>

      {loading ? (
        <ProductDetailSkeleton />
      ) : error?.status === 404 ? (
        <div className="space-y-4 rounded-md border border-outline-variant bg-surface-container-low p-6">
          <Alert variant="error" title="Produto não encontrado (HTTP 404)">
            O produto solicitado não foi localizado no catálogo. Ele pode ter sido removido ou o
            endereço está incorreto.
          </Alert>
          <Link
            to="/"
            className="inline-flex min-h-10 items-center gap-2 rounded-md border border-primary bg-primary px-4 py-2 text-sm font-bold text-on-primary"
          >
            Voltar para o catálogo
          </Link>
        </div>
      ) : error ? (
        <Alert
          variant="error"
          title="Erro ao carregar produto"
          onRetry={retry}
        >
          {error.detail}
        </Alert>
      ) : product ? (
        <>
          <section className="grid grid-cols-1 gap-6 rounded-md border border-outline-variant bg-surface-container-lowest p-4 sm:p-6 lg:grid-cols-12">
            <div className="lg:col-span-5">
              <div className="overflow-hidden rounded-md border border-outline-variant bg-surface-container-low">
                {product.image_url && !imageFailed ? (
                  <img
                    src={product.image_url}
                    alt={product.name}
                    onError={() => setImageFailed(true)}
                    className="aspect-square w-full bg-surface-container-lowest object-contain p-4"
                  />
                ) : (
                  <div
                    className="flex aspect-square w-full items-center justify-center text-outline"
                    aria-hidden="true"
                  >
                    <span className="material-symbols-outlined text-[64px]">
                      shopping_basket
                    </span>
                  </div>
                )}
              </div>
            </div>

            <div className="flex flex-col justify-between gap-6 lg:col-span-7">
              <div className="space-y-4">
                <div className="flex flex-wrap items-center gap-2">
                  <Badge variant="status">{product.supermarket_name}</Badge>
                  {product.category ? (
                    <Link to={`/?category=${encodeURIComponent(product.category.slug)}`}>
                      <Badge variant="dot">{product.category.name}</Badge>
                    </Link>
                  ) : null}
                </div>

                <div>
                  <p className="text-xs font-bold tracking-wide text-on-surface-variant uppercase">
                    {[product.brand, product.unit].filter(Boolean).join(" · ")}
                  </p>
                  <h1 className="font-display mt-1 text-2xl leading-tight text-on-surface sm:text-[32px]">
                    {product.name}
                  </h1>
                </div>

                {product.description ? (
                  <p className="text-sm leading-relaxed text-on-surface-variant">
                    {product.description}
                  </p>
                ) : null}

                {product.active_offer ? (
                  <div className="space-y-3 rounded-md border border-outline-variant bg-surface-container-low p-4">
                    <div className="flex flex-wrap items-center gap-3">
                      <span className="font-mono-tabular text-3xl font-bold text-on-surface">
                        {formatCurrencyBrl(product.active_offer.current_price)}
                      </span>
                      {(() => {
                        const prev = parseDecimal(product.active_offer.previous_price);
                        const curr = parseDecimal(product.active_offer.current_price);
                        if (prev !== null && curr !== null && prev > curr) {
                          return (
                            <span className="font-mono-tabular text-base text-on-surface-variant line-through">
                              {formatCurrencyBrl(product.active_offer.previous_price)}
                            </span>
                          );
                        }
                        return null;
                      })()}
                      {formatDiscountPct(product.active_offer.discount_pct) ? (
                        <Badge variant="discount">
                          {formatDiscountPct(product.active_offer.discount_pct)}
                        </Badge>
                      ) : null}
                    </div>

                    <div className="flex flex-wrap items-center justify-between gap-3 text-xs text-on-surface-variant">
                      <span>
                        Coletado em {formatTimestampSp(product.active_offer.collected_at)}
                        {product.active_offer.valid_until
                          ? ` · Válido até ${formatTimestampSp(product.active_offer.valid_until)}`
                          : ""}
                      </span>

                      <a
                        href={product.active_offer.source_url}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="inline-flex min-h-10 items-center gap-1.5 rounded-md border border-primary bg-primary px-4 py-2 text-sm font-bold text-on-primary transition-colors duration-100 ease-out hover:bg-[#524D00]"
                      >
                        <span>Ver no site original</span>
                        <span className="material-symbols-outlined text-[18px]" aria-hidden="true">
                          open_in_new
                        </span>
                      </a>
                    </div>
                  </div>
                ) : (
                  <Alert variant="info">
                    Este produto não possui oferta ativa no momento.
                  </Alert>
                )}
              </div>

              <ProductMetadata product={product} />
            </div>
          </section>

          <PriceHistoryChart history={product.price_history} productName={product.name} />

          {product.active_offer ? (
            <section
              aria-label="Comparação de preços entre supermercados"
              className="space-y-4"
            >
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-outline-variant pb-3">
                <div>
                  <h2 className="font-display text-2xl text-on-surface">
                    Comparar preços
                  </h2>
                  <p className="mt-1 text-sm text-on-surface-variant">
                    Preços do mesmo EAN em outros supermercados.
                  </p>
                </div>
                <Badge variant="success">
                  <span
                    className="material-symbols-outlined text-[16px]"
                    aria-hidden="true"
                  >
                    join_inner
                  </span>
                  <span>Correspondência por EAN</span>
                </Badge>
              </div>

              {comparisonState.loading ? (
                <ComparisonListSkeleton count={1} />
              ) : comparisonState.error ? (
                <Alert
                  variant="error"
                  title="Não foi possível carregar a comparação"
                  onRetry={comparisonState.retry}
                >
                  {comparisonState.error.detail}
                </Alert>
              ) : comparisonState.data ? (
                comparisonState.data.supermarket_count > 1 ? (
                  <ComparisonCard comparison={comparisonState.data} />
                ) : (
                  <Alert
                    variant="info"
                    title="Sem correspondência em outros supermercados"
                  >
                    Não encontramos este produto pelo EAN em outra rede. A
                    comparação depende do mesmo código de barras em pelo menos
                    dois supermercados.
                  </Alert>
                )
              ) : null}
            </section>
          ) : null}
        </>
      ) : null}
    </div>
  );
}
