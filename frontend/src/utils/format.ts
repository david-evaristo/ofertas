/**
 * Formatting helpers for pt-BR currency, discounts, decimal parsing, and Sao Paulo timestamps.
 */

import type { DecimalValue } from "../api/types";

const BRL_FORMATTER = new Intl.NumberFormat("pt-BR", {
  style: "currency",
  currency: "BRL",
});

const SP_DATETIME_FORMATTER = new Intl.DateTimeFormat("pt-BR", {
  timeZone: "America/Sao_Paulo",
  day: "2-digit",
  month: "2-digit",
  year: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
});

const SP_SHORT_DATE_FORMATTER = new Intl.DateTimeFormat("pt-BR", {
  timeZone: "America/Sao_Paulo",
  day: "2-digit",
  month: "2-digit",
});

/**
 * Safely parse a backend Decimal string or number into a finite number.
 */
export function parseDecimal(value: DecimalValue | null | undefined): number | null {
  if (value === null || value === undefined) {
    return null;
  }
  if (typeof value === "number") {
    return Number.isFinite(value) ? value : null;
  }
  const normalized = value.trim().replace(",", ".");
  if (!normalized) {
    return null;
  }
  const parsed = Number(normalized);
  return Number.isFinite(parsed) ? parsed : null;
}

/**
 * Format a decimal price in Brazilian Real (e.g., `R$ 12,99`).
 */
export function formatCurrencyBrl(value: DecimalValue | null | undefined): string {
  const numeric = parseDecimal(value);
  if (numeric === null) {
    return "—";
  }
  return BRL_FORMATTER.format(numeric).replace(/\u00a0/g, " ");
}

/**
 * Format a positive discount percentage as `-28%`, returning null when absent or zero.
 */
export function formatDiscountPct(value: DecimalValue | null | undefined): string | null {
  const numeric = parseDecimal(value);
  if (numeric === null || numeric <= 0) {
    return null;
  }
  return `-${Math.round(numeric)}%`;
}

/**
 * Format an ISO-8601 timestamp into `dd/MM/yyyy HH:mm` in `America/Sao_Paulo`.
 */
export function formatTimestampSp(isoString: string | null | undefined): string {
  if (!isoString) {
    return "—";
  }
  const date = new Date(isoString);
  if (Number.isNaN(date.getTime())) {
    return "—";
  }
  return SP_DATETIME_FORMATTER.format(date).replace(",", "");
}

/**
 * Format an ISO-8601 timestamp into short `dd/MM` in `America/Sao_Paulo` for chart axes.
 */
export function formatShortDateSp(isoString: string | null | undefined): string {
  if (!isoString) {
    return "—";
  }
  const date = new Date(isoString);
  if (Number.isNaN(date.getTime())) {
    return "—";
  }
  return SP_SHORT_DATE_FORMATTER.format(date);
}
