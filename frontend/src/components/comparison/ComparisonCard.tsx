import { useEffect, useState } from "react";
import { Link } from "react-router-dom";

import type { ProductComparisonOut } from "../../api/types";
import { formatCurrencyBrl, parseDecimal } from "../../utils/format";
import { Badge } from "../ui/Badge";
import { ComparisonOfferRow } from "./ComparisonOfferRow";

export interface ComparisonCardProps {
  comparison: ProductComparisonOut;
}

/**
 * Cross-supermarket comparison card showing product metadata, savings, and offer rows.
 */
export function ComparisonCard({ comparison }: ComparisonCardProps) {
  const [imageFailed, setImageFailed] = useState(false);
  const bestOffer =
    comparison.offers.find(
      (offer) => offer.supermarket_slug === comparison.best_supermarket_slug,
    ) ?? comparison.offers[0];
  const bestProductId = bestOffer?.product_id;
  const hasMatches = comparison.supermarket_count > 1;
  const savingsPct = parseDecimal(comparison.savings_pct);
  const hasImage = Boolean(comparison.image_url) && !imageFailed;
  const unitSuffix = comparison.comparison_unit ? `/${comparison.comparison_unit}` : "";
  const matchLevel = comparison.match_level ?? "exact";

  const matchBadge = comparison.ean ? (
    <Badge variant="numeric">EAN {comparison.ean}</Badge>
  ) : matchLevel === "exact" ? (
    <Badge variant="numeric">Produto exato</Badge>
  ) : matchLevel === "same_brand" ? (
    <Badge variant="status">
      Mesma marca{comparison.comparison_unit ? ` · por ${comparison.comparison_unit}` : ""}
    </Badge>
  ) : (
    <Badge variant="dot">Equivalente · marcas diferentes</Badge>
  );

  useEffect(() => {
    setImageFailed(false);
  }, [comparison.image_url]);

  return (
    <article
      aria-label={`Comparação de preços de ${comparison.name}`}
      className="rounded-md border border-outline-variant bg-surface-container-lowest p-4 transition-colors duration-100 ease-out hover:border-outline"
    >
      <div className="flex flex-col gap-4 sm:flex-row">
        <div className="w-full shrink-0 overflow-hidden rounded-md border border-outline-variant bg-surface-container-low sm:w-36">
          {hasImage ? (
            <img
              src={comparison.image_url!}
              alt={comparison.name}
              loading="lazy"
              onError={() => setImageFailed(true)}
              className="aspect-square w-full bg-surface-container-lowest object-contain p-2"
            />
          ) : (
            <div
              className="flex aspect-square w-full items-center justify-center text-outline"
              aria-hidden="true"
            >
              <span className="material-symbols-outlined text-[44px]">
                shopping_basket
              </span>
            </div>
          )}
        </div>

        <div className="min-w-0 flex-1 space-y-2">
          <div className="flex flex-wrap items-center gap-1.5">
            <Badge variant="success">
              {comparison.supermarket_count} supermercados
            </Badge>
            {matchBadge}
            {comparison.category ? (
              <Badge variant="status">{comparison.category.name}</Badge>
            ) : null}
          </div>

          <p className="text-xs font-bold tracking-wide text-on-surface-variant uppercase">
            {[comparison.brand, comparison.unit].filter(Boolean).join(" · ")}
          </p>

          <h2 className="text-lg leading-snug font-bold text-on-surface">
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

          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-sm text-on-surface-variant">
            <span>
              Faixa de preço:{" "}
              <span className="font-mono-tabular font-bold text-on-surface">
                {formatCurrencyBrl(comparison.min_price)}
                {unitSuffix}
              </span>{" "}
              a{" "}
              <span className="font-mono-tabular font-bold text-on-surface">
                {formatCurrencyBrl(comparison.max_price)}
                {unitSuffix}
              </span>
            </span>
          </div>

          {hasMatches ? (
            <div className="flex flex-wrap items-baseline gap-2 rounded-md border border-success/30 bg-success-container px-3 py-2">
              <span className="text-xs font-bold tracking-wide text-on-success-container uppercase">
                Economia
              </span>
              <span className="font-mono-tabular text-lg font-bold text-success">
                {formatCurrencyBrl(comparison.savings_amount)}
                {unitSuffix}
              </span>
              {savingsPct !== null && savingsPct > 0 ? (
                <span className="font-mono-tabular text-sm font-bold text-success">
                  ({Math.round(savingsPct)}%)
                </span>
              ) : null}
            </div>
          ) : (
            <p className="rounded-md border border-outline-variant bg-surface-container-low px-3 py-2 text-xs text-on-surface-variant">
              Este produto não possui correspondência pelo EAN em outro supermercado.
            </p>
          )}
        </div>
      </div>

      <div className="mt-4 border-t border-outline-variant pt-3">
        <h3 className="mb-2 text-xs font-bold tracking-wide text-on-surface-variant uppercase">
          Ofertas por supermercado
        </h3>
        <ul className="space-y-2">
          {comparison.offers.map((offer) => (
            <ComparisonOfferRow
              key={`${offer.supermarket_slug}-${offer.product_id}`}
              offer={offer}
              isBest={hasMatches && offer.supermarket_slug === comparison.best_supermarket_slug}
            />
          ))}
        </ul>
      </div>
    </article>
  );
}
