import { useCallback, useEffect, useState } from "react";

import { fetchHealth } from "../api/endpoints";

export type HealthStatus = "checking" | "online" | "offline";

/**
 * Poll `GET /health` on mount and at a fixed interval to report API availability.
 */
export function useApiHealth(pollIntervalMs = 30_000): {
  status: HealthStatus;
  refresh: () => void;
} {
  const [status, setStatus] = useState<HealthStatus>("checking");
  const [tick, setTick] = useState(0);

  const refresh = useCallback(() => {
    setTick((current) => current + 1);
  }, []);

  useEffect(() => {
    const controller = new AbortController();

    fetchHealth(controller.signal)
      .then((result) => {
        if (result.status === "ok" && result.database === "ok") {
          setStatus("online");
        } else {
          setStatus("offline");
        }
      })
      .catch((error) => {
        if (error instanceof DOMException && error.name === "AbortError") {
          return;
        }
        setStatus("offline");
      });

    return () => {
      controller.abort();
    };
  }, [tick]);

  useEffect(() => {
    const intervalId = window.setInterval(() => {
      setTick((current) => current + 1);
    }, pollIntervalMs);

    return () => {
      window.clearInterval(intervalId);
    };
  }, [pollIntervalMs]);

  return { status, refresh };
}
