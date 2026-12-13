import { useEffect, useState } from "react";
import { Link } from "react-router-dom";

import type { ProductComparisonOut } from "../../api/types";
import {
  formatCurrencyBrl,
  formatDiscountPct,
  parseDecimal,
} from "../../utils/format";
import { Badge } from "../ui/Badge";

export interface ComparisonListItemProps {
  comparison: ProductComparisonOut;
}

/**
 * Compact cross-supermarket comparison row with horizontal store price matrix.
 */
export function ComparisonListItem({ comparison }: ComparisonListItemProps) {
  const [imageFailed, setImageFailed] = useState(false);

  useEffect(() => {
    setImageFailed(false);
  }, [comparison.image_url]);

  const bestOffer =
    comparison.offers.find(
      (offer) => offer.supermarket_slug === comparison.best_supermarket_slug,
    ) ?? comparison.offers[0];
  const bestProductId = bestOffer?.product_id;
  const hasMatches = comparison.supermarket_count > 1;
  const savingsPct = parseDecimal(comparison.savings_pct);
  const hasImage = Boolean(comparison.image_url) && !imageFailed;
  const brandUnit = [comparison.brand, comparison.unit].filter(Boolean).join(" · ");
  const unitSuffix = comparison.comparison_unit ? `/${comparison.comparison_unit}` : "";
  const matchLevel = comparison.match_level ?? "exact";

  return (
    <article
      aria-label={`Comparação de preços de ${comparison.name}`}
      className="rounded-md border border-outline-variant bg-surface-container-lowest p-3 transition-colors duration-100 ease-out hover:border-outline hover:bg-surface-container-low/40 sm:p-4"
    >
      <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between lg:gap-4">
        <div className="flex min-w-0 items-start justify-between gap-2.5 lg:w-[36%] lg:shrink-0">
          <div className="flex min-w-0 flex-1 items-start gap-3">
            <div className="h-12 w-12 shrink-0 overflow-hidden rounded-md border border-outline-variant bg-surface-container-low sm:h-16 sm:w-16">
              {hasImage ? (
                <img
                  src={comparison.image_url!}
                  alt={comparison.name}
                  loading="lazy"
                  onError={() => setImageFailed(true)}
                  className="h-full w-full bg-surface-container-lowest object-contain p-1.5"
                />
              ) : (
                <div
                  className="flex h-full w-full items-center justify-center text-outline"
                  aria-hidden="true"
                >
                  <span className="material-symbols-outlined text-[24px] sm:text-[28px]">
                    shopping_basket
                  </span>
                </div>
              )}
            </div>

            <div className="min-w-0 flex-1">
              <h2 className="text-sm leading-snug font-bold text-on-surface sm:text-[15px]">
                {bestProductId ? (
                  <Link
                    to={`/produtos/${bestProductId}`}
                    className="line-clamp-2 hover:text-primary hover:underline"
                  >
                    {comparison.name}
                  </Link>
                ) : (
                  comparison.name
                )}
              </h2>

              {brandUnit ? (
                <p className="mt-0.5 text-xs font-bold tracking-wide text-on-surface-variant uppercase">
                  {brandUnit}
                </p>
              ) : null}

              <div className="mt-1.5 hidden flex-wrap items-center gap-1.5 sm:flex">
                {comparison.ean ? (
                  <Badge variant="numeric">EAN {comparison.ean}</Badge>
                ) : matchLevel === "exact" ? (
                  <Badge variant="numeric">Produto exato</Badge>
                ) : matchLevel === "same_brand" ? (
                  <Badge variant="status">
                    Mesma marca{comparison.comparison_unit ? ` · ${comparison.comparison_unit}` : ""}
                  </Badge>
                ) : (
                  <Badge variant="dot">Equivalente</Badge>
                )}
                {comparison.category ? (
                  <Badge variant="status">{comparison.category.name}</Badge>
                ) : null}
              </div>
            </div>
          </div>

          {hasMatches ? (
            <div className="shrink-0 rounded-md border border-success/30 bg-success-container px-2 py-1 text-right lg:hidden">
              <p className="text-[10px] font-bold tracking-wide text-on-success-container uppercase">
                Economia
              </p>
              <p className="font-mono-tabular text-sm font-bold text-success">
                {formatCurrencyBrl(comparison.savings_amount)}
                {unitSuffix}
              </p>
              {savingsPct !== null && savingsPct > 0 ? (
                <p className="font-mono-tabular text-[11px] font-bold text-success">
                  (-{Math.round(savingsPct)}%)
                </p>
              ) : null}
            </div>
          ) : null}
        </div>

        <ul
          aria-label="Preços por supermercado"
          className="grid grid-cols-2 gap-1.5 sm:grid-cols-3 lg:flex lg:min-w-0 lg:flex-1 lg:flex-wrap lg:items-stretch lg:gap-2"
        >
          {comparison.offers.map((offer) => {
            const isBest =
              hasMatches &&
              offer.supermarket_slug === comparison.best_supermarket_slug;
            const discountLabel = formatDiscountPct(offer.discount_pct);

            return (
              <li
                key={`${offer.supermarket_slug}-${offer.product_id}`}
                className={`min-w-0 rounded-md border px-2.5 py-1.5 lg:min-w-[116px] ${
                  isBest
                    ? "border-success/40 bg-success-container"
                    : "border-outline-variant bg-surface-container-low"
                }`}
              >
                <div className="flex items-center justify-between gap-1">
                  <span className="truncate text-[11px] font-bold text-on-surface-variant">
                    {offer.supermarket_name}
                  </span>
                  {isBest ? (
                    <span className="shrink-0 text-[10px] font-bold text-success uppercase">
                      Menor
                    </span>
                  ) : null}
                </div>

                <div className="mt-0.5 flex flex-wrap items-baseline gap-1.5">
                  <Link
                    to={`/produtos/${offer.product_id}`}
                    className={`font-mono-tabular text-sm font-bold hover:underline sm:text-base ${
                      isBest ? "text-success" : "text-on-surface"
                    }`}
                  >
                    {formatCurrencyBrl(offer.effective_price ?? offer.current_price)}
                  </Link>
                  {offer.unit_price && offer.base_unit ? (
                    <span className="font-mono-tabular text-[11px] text-on-surface-variant">
                      ({formatCurrencyBrl(offer.unit_price)}/{offer.base_unit})
                    </span>
                  ) : null}
                  {offer.price_is_club ? (
                    <span className="text-[10px] font-bold text-primary uppercase">
                      Clube
                    </span>
                  ) : null}
                  {discountLabel ? (
                    <span className="font-mono-tabular rounded-[4px] bg-primary-container px-1 py-0.5 text-[10px] font-bold text-on-primary-container">
                      {discountLabel}
                    </span>
                  ) : null}
                </div>
              </li>
            );
          })}
        </ul>

        <div className="flex items-center justify-between gap-2 border-t border-outline-variant/60 pt-2 text-xs lg:w-[170px] lg:shrink-0 lg:flex-col lg:items-end lg:justify-center lg:gap-1 lg:border-t-0 lg:pt-0 lg:text-right">
          <div className="hidden lg:block">
            {hasMatches ? (
              <div className="inline-flex flex-col items-end rounded-md border border-success/30 bg-success-container px-2.5 py-1.5">
                <span className="text-[10px] font-bold tracking-wide text-on-success-container uppercase">
                  Economia
                </span>
                <div className="flex items-baseline gap-1">
                  <span className="font-mono-tabular text-base font-bold text-success">
                    {formatCurrencyBrl(comparison.savings_amount)}
                    {unitSuffix}
                  </span>
                  {savingsPct !== null && savingsPct > 0 ? (
                    <span className="font-mono-tabular text-xs font-bold text-success">
                      (-{Math.round(savingsPct)}%)
                    </span>
                  ) : null}
                </div>
              </div>
            ) : (
              <span className="text-xs text-on-surface-variant">
                Oferta única
              </span>
            )}
          </div>

          <span className="font-mono-tabular text-[11px] text-on-surface-variant lg:hidden">
            {comparison.ean ? `EAN ${comparison.ean}` : "Sem EAN"}
          </span>

          <span className="hidden text-[11px] text-on-surface-variant lg:block">
            Faixa:{" "}
            <span className="font-mono-tabular font-bold text-on-surface">
              {formatCurrencyBrl(comparison.min_price)}
              {unitSuffix}
            </span>{" "}
            –{" "}
            <span className="font-mono-tabular font-bold text-on-surface">
              {formatCurrencyBrl(comparison.max_price)}
              {unitSuffix}
            </span>
          </span>

          {bestProductId ? (
            <Link
              to={`/produtos/${bestProductId}`}
              className="inline-flex items-center gap-1 font-bold text-primary hover:underline"
            >
              <span>Ver ofertas</span>
              <span
                className="material-symbols-outlined text-[15px]"
                aria-hidden="true"
              >
                arrow_forward
              </span>
            </Link>
          ) : null}
        </div>
      </div>
    </article>
  );
}
