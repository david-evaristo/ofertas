import type { ViewMode } from "../../hooks/useViewMode";

export interface ViewModeToggleProps {
  value: ViewMode;
  onChange: (mode: ViewMode) => void;
  className?: string;
}

const OPTIONS: ReadonlyArray<{
  mode: ViewMode;
  label: string;
  icon: string;
}> = [
  { mode: "grid", label: "Grade", icon: "grid_view" },
  { mode: "list", label: "Lista", icon: "view_list" },
];

/**
 * Segmented control for switching between grid and list layouts.
 */
export function ViewModeToggle({
  value,
  onChange,
  className = "",
}: ViewModeToggleProps) {
  return (
    <div
      role="group"
      aria-label="Modo de visualização"
      className={`inline-flex rounded-md border border-outline-variant bg-surface-container-lowest p-0.5 ${className}`}
    >
      {OPTIONS.map((option) => {
        const isActive = value === option.mode;
        return (
          <button
            key={option.mode}
            type="button"
            aria-pressed={isActive}
            onClick={() => onChange(option.mode)}
            className={`inline-flex min-h-9 cursor-pointer items-center gap-1.5 rounded-[4px] px-2.5 py-1 text-xs font-bold transition-colors duration-100 ease-out ${
              isActive
                ? "bg-primary text-on-primary"
                : "text-on-surface-variant hover:bg-surface-container-low hover:text-on-surface"
            }`}
          >
            <span
              className="material-symbols-outlined text-[18px]"
              aria-hidden="true"
            >
              {option.icon}
            </span>
            <span>{option.label}</span>
          </button>
        );
      })}
    </div>
  );
}
