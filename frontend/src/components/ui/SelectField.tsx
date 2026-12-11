import { useId } from "react";
import type { SelectHTMLAttributes } from "react";

export interface SelectOption {
  value: string;
  label: string;
}

export interface SelectFieldProps extends SelectHTMLAttributes<HTMLSelectElement> {
  label: string;
  options: SelectOption[];
  placeholderOption?: string;
  containerClassName?: string;
}

/**
 * Accessible styled native select control with explicit label association.
 */
export function SelectField({
  label,
  options,
  placeholderOption,
  id,
  containerClassName = "",
  className = "",
  ...rest
}: SelectFieldProps) {
  const generatedId = useId();
  const selectId = id ?? generatedId;

  return (
    <div className={`flex flex-col gap-1.5 ${containerClassName}`}>
      <label
        htmlFor={selectId}
        className="text-xs font-bold tracking-wide text-on-surface-variant uppercase"
      >
        {label}
      </label>

      <div className="relative">
        <select
          id={selectId}
          className={`min-h-10 w-full appearance-none rounded-md border border-outline-variant bg-surface-container-lowest py-2 pr-9 pl-3 text-sm text-on-surface transition-colors duration-100 ease-out focus:border-primary ${className}`}
          {...rest}
        >
          {placeholderOption !== undefined ? (
            <option value="">{placeholderOption}</option>
          ) : null}
          {options.map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}
            </option>
          ))}
        </select>
        <span
          className="material-symbols-outlined pointer-events-none absolute top-1/2 right-2.5 -translate-y-1/2 text-[18px] text-on-surface-variant"
          aria-hidden="true"
        >
          expand_more
        </span>
      </div>
    </div>
  );
}
