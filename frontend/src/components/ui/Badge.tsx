import type { ReactNode } from "react";

export type BadgeVariant =
  | "numeric"
  | "discount"
  | "status"
  | "success"
  | "error"
  | "dot";

export interface BadgeProps {
  variant?: BadgeVariant;
  children: ReactNode;
  className?: string;
}

const VARIANT_CLASSES: Record<BadgeVariant, string> = {
  numeric:
    "bg-surface-container-high text-on-surface border-outline-variant font-mono-tabular text-xs font-bold px-2 py-0.5 rounded-[4px]",
  discount:
    "bg-primary-container text-on-primary-container border-primary/30 font-mono-tabular text-xs font-bold px-2 py-0.5 rounded-[4px]",
  status:
    "bg-secondary-container text-on-secondary-container border-secondary/20 text-xs font-bold px-2.5 py-0.5 rounded-[4px]",
  success:
    "bg-success-container text-on-success-container border-success/25 text-xs font-bold px-2.5 py-0.5 rounded-[4px]",
  error:
    "bg-error-container text-on-error-container border-error/25 text-xs font-bold px-2.5 py-0.5 rounded-[4px]",
  dot: "bg-surface-container-low text-on-surface-variant border-outline-variant text-xs font-medium px-2.5 py-0.5 rounded-[4px]",
};

/**
 * Compact badge component for counts, discounts, supermarket tags, and health status.
 */
export function Badge({
  variant = "status",
  children,
  className = "",
}: BadgeProps) {
  return (
    <span
      className={`inline-flex items-center gap-1.5 border leading-tight ${VARIANT_CLASSES[variant]} ${className}`}
    >
      {children}
    </span>
  );
}
