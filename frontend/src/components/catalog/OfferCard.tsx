import { useState } from "react";
import { Link } from "react-router-dom";

import type { OfferOut } from "../../api/types";
import {
  formatCurrencyBrl,
  formatDiscountPct,
  formatTimestampSp,
  parseDecimal,
} from "../../utils/format";
import { Badge } from "../ui/Badge";

export interface OfferCardProps {
  offer: OfferOut;
}

/**
 * Editorial Sharp offer card with lazy product image, shopping_basket fallback, and tabular pricing.
 */
export function OfferCard({ offer }: OfferCardProps) {
  const [imageFailed, setImageFailed] = useState(false);

  const discountLabel = formatDiscountPct(offer.discount_pct);
  const currentPrice = formatCurrencyBrl(offer.current_price);
  const previousNum = parseDecimal(offer.previous_price);
  const currentNum = parseDecimal(offer.current_price);
  const showPreviousPrice =
    previousNum !== null && currentNum !== null && previousNum > currentNum;

  const hasImage = Boolean(offer.image_url) && !imageFailed;

  return (
    <article className="flex flex-col justify-between rounded-md border border-outline-variant bg-surface-container-lowest p-4 transition-colors duration-100 ease-out hover:border-outline">
      <div>
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <Badge variant="status">{offer.supermarket_name}</Badge>
          {discountLabel ? <Badge variant="discount">{discountLabel}</Badge> : null}
        </div>

        <Link
          to={`/produtos/${offer.product_id}`}
          className="mb-3 block overflow-hidden rounded-md border border-outline-variant bg-surface-container-low"
        >
          {hasImage ? (
            <img
              src={offer.image_url!}
              alt={offer.product_name}
              loading="lazy"
              onError={() => setImageFailed(true)}
              className="aspect-[4/3] w-full bg-surface-container-lowest object-contain p-2"
            />
          ) : (
            <div
              className="flex aspect-[4/3] w-full items-center justify-center text-outline"
              aria-hidden="true"
            >
              <span className="material-symbols-outlined text-[48px]">shopping_basket</span>
            </div>
          )}
        </Link>

        <p className="mb-1 text-xs font-bold tracking-wide text-on-surface-variant uppercase">
          {[offer.brand, offer.unit].filter(Boolean).join(" · ")}
        </p>

        <h2 className="text-base leading-snug font-bold text-on-surface">
          <Link
            to={`/produtos/${offer.product_id}`}
            className="line-clamp-2 hover:text-primary hover:underline"
          >
            {offer.product_name}
          </Link>
        </h2>
      </div>

      <div className="mt-4 border-t border-outline-variant pt-3">
        <div className="flex flex-wrap items-baseline gap-2">
          <span className="font-mono-tabular text-2xl font-bold text-on-surface">
            {currentPrice}
          </span>
          {showPreviousPrice ? (
            <span className="font-mono-tabular text-sm text-on-surface-variant line-through">
              {formatCurrencyBrl(offer.previous_price)}
            </span>
          ) : null}
        </div>

        <p className="mt-1 text-xs text-on-surface-variant">
          Coletado em {formatTimestampSp(offer.collected_at)}
        </p>

        <div className="mt-3 flex items-center justify-between gap-2 text-xs font-bold">
          <Link
            to={`/produtos/${offer.product_id}`}
            className="inline-flex items-center gap-1 rounded-sm text-primary hover:underline"
          >
            <span>Ver detalhes</span>
            <span className="material-symbols-outlined text-[16px]" aria-hidden="true">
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
            <span className="material-symbols-outlined text-[15px]" aria-hidden="true">
              open_in_new
            </span>
          </a>
        </div>
      </div>
    </article>
  );
}
