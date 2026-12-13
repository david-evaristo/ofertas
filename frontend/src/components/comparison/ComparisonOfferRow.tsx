import { Link } from "react-router-dom";

import type { ComparisonOfferOut } from "../../api/types";
import {
  formatCurrencyBrl,
  formatDiscountPct,
  formatTimestampSp,
  parseDecimal,
} from "../../utils/format";
import { Badge } from "../ui/Badge";

export interface ComparisonOfferRowProps {
  offer: ComparisonOfferOut;
  isBest: boolean;
}

/**
 * Supermarket price row inside a comparison card, highlighting the cheapest offer.
 */
export function ComparisonOfferRow({ offer, isBest }: ComparisonOfferRowProps) {
  const discountLabel = formatDiscountPct(offer.discount_pct);
  const displayedPrice = offer.effective_price ?? offer.current_price;
  const previousPrice = parseDecimal(offer.previous_price);
  const currentPrice = parseDecimal(displayedPrice);
  const showPreviousPrice =
    previousPrice !== null && currentPrice !== null && previousPrice > currentPrice;
  const unitPriceLabel =
    offer.unit_price && offer.base_unit
      ? `${formatCurrencyBrl(offer.unit_price)}/${offer.base_unit}`
      : null;

  return (
    <li
      className={`rounded-md border p-3 ${
        isBest
          ? "border-success/40 bg-success-container"
          : "border-outline-variant bg-surface-container-low"
      }`}
    >
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0 space-y-1">
          <div className="flex flex-wrap items-center gap-1.5">
            <Badge variant={isBest ? "success" : "status"}>
              {offer.supermarket_name}
            </Badge>
            {isBest ? <Badge variant="dot">Menor preço</Badge> : null}
            {offer.price_is_club ? <Badge variant="status">Clube</Badge> : null}
            {discountLabel ? (
              <Badge variant="discount">{discountLabel}</Badge>
            ) : null}
          </div>

          <p className="text-xs font-medium text-on-surface">
            {offer.product_name}
            {offer.unit ? ` · ${offer.unit}` : ""}
          </p>

          <p className="text-xs text-on-surface-variant">
            Coletado em {formatTimestampSp(offer.collected_at)}
            {offer.valid_until
              ? ` · Válido até ${formatTimestampSp(offer.valid_until)}`
              : ""}
          </p>
        </div>

        <div className="text-right">
          <div className="flex flex-wrap items-baseline justify-end gap-2">
            <span
              className={`font-mono-tabular text-xl font-bold ${
                isBest ? "text-success" : "text-on-surface"
              }`}
            >
              {formatCurrencyBrl(displayedPrice)}
            </span>
            {showPreviousPrice ? (
              <span className="font-mono-tabular text-xs text-on-surface-variant line-through">
                {formatCurrencyBrl(offer.previous_price)}
              </span>
            ) : null}
          </div>
          {unitPriceLabel ? (
            <p className="font-mono-tabular text-xs font-bold text-on-surface-variant">
              {unitPriceLabel}
            </p>
          ) : null}
        </div>
      </div>

      <div className="mt-2 flex flex-wrap items-center justify-between gap-2 text-xs font-bold">
        <Link
          to={`/produtos/${offer.product_id}`}
          className="inline-flex items-center gap-1 rounded-sm text-primary hover:underline"
        >
          <span>Ver produto</span>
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
    </li>
  );
}
