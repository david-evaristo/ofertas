import type { ReactNode } from "react";

import { Button } from "./Button";

export interface AlertProps {
  variant?: "info" | "error";
  title?: string;
  children: ReactNode;
  onRetry?: () => void;
  retryLabel?: string;
  className?: string;
}

/**
 * Editorial Sharp alert banner for informational notices and API error states.
 */
export function Alert({
  variant = "info",
  title,
  children,
  onRetry,
  retryLabel = "Tentar novamente",
  className = "",
}: AlertProps) {
  const isError = variant === "error";
  const containerStyles = isError
    ? "bg-error-container text-on-error-container border-error/40"
    : "bg-surface-container-default text-on-surface border-outline-variant";
  const iconName = isError ? "error" : "info";

  return (
    <div
      role={isError ? "alert" : "status"}
      className={`flex flex-col gap-3 rounded-md border p-4 sm:flex-row sm:items-center sm:justify-between ${containerStyles} ${className}`}
    >
      <div className="flex items-start gap-3">
        <span
          className={`material-symbols-outlined mt-0.5 text-[20px] ${
            isError ? "text-error" : "text-tertiary"
          }`}
          aria-hidden="true"
        >
          {iconName}
        </span>
        <div className="space-y-1 text-sm leading-relaxed">
          {title ? <p className="font-bold">{title}</p> : null}
          <div>{children}</div>
        </div>
      </div>

      {onRetry ? (
        <div className="shrink-0">
          <Button type="button" variant="secondary" onClick={onRetry}>
            {retryLabel}
          </Button>
        </div>
      ) : null}
    </div>
  );
}
