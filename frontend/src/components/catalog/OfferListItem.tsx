import { useEffect, useState } from "react";
import { Link } from "react-router-dom";

import type { OfferOut } from "../../api/types";
import {
  formatCurrencyBrl,
  formatDiscountPct,
  formatTimestampSp,
  parseDecimal,
} from "../../utils/format";
import { Badge } from "../ui/Badge";

export interface OfferListItemProps {
  offer: OfferOut;
}

/**
 * Compact horizontal offer row for list view with aligned pricing and mobile two-band layout.
 */
export function OfferListItem({ offer }: OfferListItemProps) {
  const [imageFailed, setImageFailed] = useState(false);

  useEffect(() => {
    setImageFailed(false);
  }, [offer.image_url]);

  const discountLabel = formatDiscountPct(offer.discount_pct);
  const currentPrice = formatCurrencyBrl(offer.current_price);
  const previousNum = parseDecimal(offer.previous_price);
  const currentNum = parseDecimal(offer.current_price);
  const showPreviousPrice =
    previousNum !== null && currentNum !== null && previousNum > currentNum;

  const hasImage = Boolean(offer.image_url) && !imageFailed;
  const brandUnit = [offer.brand, offer.unit].filter(Boolean).join(" · ");

  return (
    <article className="rounded-md border border-outline-variant bg-surface-container-lowest p-3 transition-colors duration-100 ease-out hover:border-outline hover:bg-surface-container-low/40 sm:p-3.5">
      <div className="flex flex-col sm:flex-row sm:items-center sm:gap-4">
        <div className="flex min-w-0 flex-1 items-start gap-3 sm:items-center sm:gap-4">
          <Link
            to={`/produtos/${offer.product_id}`}
            className="h-14 w-14 shrink-0 overflow-hidden rounded-md border border-outline-variant bg-surface-container-low sm:h-[72px] sm:w-[72px]"
          >
            {hasImage ? (
              <img
                src={offer.image_url!}
                alt={offer.product_name}
                loading="lazy"
                onError={() => setImageFailed(true)}
                className="h-full w-full bg-surface-container-lowest object-contain p-1.5"
              />
            ) : (
              <div
                className="flex h-full w-full items-center justify-center text-outline"
                aria-hidden="true"
              >
                <span className="material-symbols-outlined text-[28px] sm:text-[32px]">
                  shopping_basket
                </span>
              </div>
            )}
          </Link>

          <div className="min-w-0 flex-1">
            <div className="mb-1 flex flex-wrap items-center gap-2">
              <Badge variant="status">{offer.supermarket_name}</Badge>
              {offer.category_name ? (
                <span className="text-xs font-medium text-on-surface-variant">
                  {offer.category_name}
                </span>
              ) : null}
            </div>

            <h2 className="text-sm leading-snug font-bold text-on-surface sm:text-base">
              <Link
                to={`/produtos/${offer.product_id}`}
                className="line-clamp-2 hover:text-primary hover:underline"
              >
                {offer.product_name}
              </Link>
            </h2>

            <p className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-xs text-on-surface-variant">
              {brandUnit ? (
                <span className="font-bold tracking-wide uppercase">
                  {brandUnit}
                </span>
              ) : null}
              <span>
                Coletado em {formatTimestampSp(offer.collected_at)}
                {offer.valid_until
                  ? ` · Válido até ${formatTimestampSp(offer.valid_until)}`
                  : ""}
              </span>
            </p>
          </div>
        </div>

        <div className="mt-2.5 flex items-center justify-between gap-3 border-t border-outline-variant/60 pt-2.5 sm:mt-0 sm:w-[220px] sm:shrink-0 sm:flex-col sm:items-end sm:justify-center sm:gap-1 sm:border-t-0 sm:pt-0 sm:text-right">
          <div className="flex flex-wrap items-baseline gap-2 sm:justify-end">
            {discountLabel ? (
              <Badge variant="discount">{discountLabel}</Badge>
            ) : null}
            <span className="font-mono-tabular text-xl font-bold text-on-surface sm:text-2xl">
              {currentPrice}
            </span>
            {showPreviousPrice ? (
              <span className="font-mono-tabular text-xs text-on-surface-variant line-through sm:text-sm">
                {formatCurrencyBrl(offer.previous_price)}
              </span>
            ) : null}
          </div>

          <div className="flex shrink-0 items-center gap-3 text-xs font-bold sm:mt-1">
            <Link
              to={`/produtos/${offer.product_id}`}
              className="inline-flex items-center gap-1 rounded-sm text-primary hover:underline"
            >
              <span>Ver detalhes</span>
              <span
                className="material-symbols-outlined text-[16px]"
                aria-hidden="true"
              >
                arrow_forward
              </span>
            </Link>

            <a
              href={offer.source_url}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center gap-1 rounded-sm text-on-surface-variant hover:text-on-surface hover:underline"
            >
              <span>Site original</span>
              <span
                className="material-symbols-outlined text-[15px]"
                aria-hidden="true"
              >
                open_in_new
              </span>
            </a>
          </div>
        </div>
      </div>
    </article>
  );
}
