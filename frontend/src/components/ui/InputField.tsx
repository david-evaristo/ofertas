import { useId } from "react";
import type { InputHTMLAttributes } from "react";

export interface InputFieldProps extends InputHTMLAttributes<HTMLInputElement> {
  label: string;
  icon?: string;
  hint?: string;
  error?: string;
  containerClassName?: string;
}

/**
 * Accessible labeled input field with optional leading Material icon and hint/error text.
 */
export function InputField({
  label,
  icon,
  hint,
  error,
  id,
  containerClassName = "",
  className = "",
  ...rest
}: InputFieldProps) {
  const generatedId = useId();
  const inputId = id ?? generatedId;
  const descriptionId = hint || error ? `${inputId}-desc` : undefined;

  return (
    <div className={`flex flex-col gap-1.5 ${containerClassName}`}>
      <label
        htmlFor={inputId}
        className="text-xs font-bold tracking-wide text-on-surface-variant uppercase"
      >
        {label}
      </label>

      {hint && !error ? (
        <p id={descriptionId} className="text-xs text-on-surface-variant">
          {hint}
        </p>
      ) : null}

      <div className="relative flex items-center">
        {icon ? (
          <span
            className="material-symbols-outlined pointer-events-none absolute left-3 text-[18px] text-outline"
            aria-hidden="true"
          >
            {icon}
          </span>
        ) : null}
        <input
          id={inputId}
          aria-describedby={descriptionId}
          aria-invalid={error ? true : undefined}
          className={`min-h-10 w-full rounded-md border bg-surface-container-lowest py-2 pr-3 text-sm text-on-surface placeholder:text-outline transition-colors duration-100 ease-out ${
            icon ? "pl-9" : "pl-3"
          } ${
            error
              ? "border-error focus:border-error"
              : "border-outline-variant focus:border-primary"
          } ${className}`}
          {...rest}
        />
      </div>

      {error ? (
        <p id={descriptionId} className="text-xs font-medium text-error">
          {error}
        </p>
      ) : null}
    </div>
  );
}
