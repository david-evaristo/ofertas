import type { ButtonHTMLAttributes, ReactNode } from "react";

export type ButtonVariant = "primary" | "secondary" | "ghost";

export interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: ButtonVariant;
  icon?: string;
  children?: ReactNode;
}

const VARIANT_CLASSES: Record<ButtonVariant, string> = {
  primary:
    "bg-primary text-on-primary border-primary hover:bg-[#524D00] active:bg-[#3F3B00]",
  secondary:
    "bg-surface-container-lowest text-on-surface border-outline-variant hover:bg-surface-container-high active:bg-surface-container-highest",
  ghost:
    "bg-transparent text-on-surface-variant border-transparent hover:bg-surface-container-high hover:text-on-surface",
};

/**
 * Editorial Sharp button supporting primary, secondary, ghost, and icon-prefixed variants.
 */
export function Button({
  variant = "primary",
  icon,
  children,
  className = "",
  disabled,
  ...rest
}: ButtonProps) {
  return (
    <button
      disabled={disabled}
      className={`inline-flex min-h-10 cursor-pointer items-center justify-center gap-2 rounded-md border px-3.5 py-2 text-sm font-bold transition-colors duration-100 ease-out disabled:cursor-not-allowed disabled:opacity-50 ${VARIANT_CLASSES[variant]} ${className}`}
      {...rest}
    >
      {icon ? (
        <span className="material-symbols-outlined text-[18px]" aria-hidden="true">
          {icon}
        </span>
      ) : null}
      {children}
    </button>
  );
}
