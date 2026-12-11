import type { ProductDetailOut } from "../../api/types";
import { formatTimestampSp } from "../../utils/format";

export interface ProductMetadataProps {
  product: ProductDetailOut;
}

/**
 * Structured metadata definition list for product identifiers, timestamps, and source link.
 */
export function ProductMetadata({ product }: ProductMetadataProps) {
  const rows: Array<{ label: string; value: string; mono?: boolean }> = [
    { label: "Supermercado", value: product.supermarket_name },
    { label: "Unidade", value: product.unit },
  ];

  if (product.brand) {
    rows.push({ label: "Marca", value: product.brand });
  }
  if (product.category) {
    rows.push({ label: "Categoria", value: product.category.name });
  }
  if (product.ean) {
    rows.push({ label: "EAN", value: product.ean, mono: true });
  }
  if (product.sku_id) {
    rows.push({ label: "SKU", value: product.sku_id, mono: true });
  }
  if (product.active_offer?.valid_until) {
    rows.push({
      label: "Validade da oferta",
      value: formatTimestampSp(product.active_offer.valid_until),
      mono: true,
    });
  }
  rows.push({
    label: "Atualizado em",
    value: formatTimestampSp(product.active_offer?.collected_at ?? product.updated_at),
    mono: true,
  });

  return (
    <dl className="grid grid-cols-1 gap-3 rounded-md border border-outline-variant bg-surface-container-low p-4 sm:grid-cols-2">
      {rows.map((row) => (
        <div key={row.label} className="space-y-0.5">
          <dt className="text-xs font-bold tracking-wide text-on-surface-variant uppercase">
            {row.label}
          </dt>
          <dd
            className={`text-sm font-medium text-on-surface ${
              row.mono ? "font-mono-tabular" : ""
            }`}
          >
            {row.value}
          </dd>
        </div>
      ))}
    </dl>
  );
}
