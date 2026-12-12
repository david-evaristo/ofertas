import { useCallback, useState } from "react";

/** Supported layout modes for catalog and comparison result lists. */
export type ViewMode = "grid" | "list";

function readStoredViewMode(storageKey: string, fallback: ViewMode): ViewMode {
  try {
    const stored = window.localStorage.getItem(storageKey);
    if (stored === "grid" || stored === "list") {
      return stored;
    }
  } catch {
    // Ignore storage access errors in restricted browser contexts.
  }
  return fallback;
}

/**
 * Manage a persisted `"grid" | "list"` view mode preference in `localStorage`.
 */
export function useViewMode(
  storageKey: string,
  defaultMode: ViewMode = "grid",
): readonly [ViewMode, (nextMode: ViewMode) => void] {
  const [viewMode, setViewModeState] = useState<ViewMode>(() =>
    readStoredViewMode(storageKey, defaultMode),
  );

  const setViewMode = useCallback(
    (nextMode: ViewMode) => {
      setViewModeState(nextMode);
      try {
        window.localStorage.setItem(storageKey, nextMode);
      } catch {
        // Ignore storage write errors in restricted browser contexts.
      }
    },
    [storageKey],
  );

  return [viewMode, setViewMode] as const;
}
