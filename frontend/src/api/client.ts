/**
 * Typed HTTP client wrapper for the read-only FastAPI backend.
 */

const DEFAULT_BASE_URL = "/api";

/**
 * Structured error thrown when an API request fails at the network or HTTP layer.
 */
export class ApiError extends Error {
  readonly status: number;
  readonly detail: string;
  readonly isNetworkError: boolean;

  /**
   * Create an ApiError instance.
   */
  constructor(status: number, detail: string, isNetworkError = false) {
    super(detail);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
    this.isNetworkError = isNetworkError;
  }
}

/**
 * Resolve the configured API base URL without a trailing slash.
 */
export function getApiBaseUrl(): string {
  const configured = import.meta.env.VITE_API_BASE_URL as string | undefined;
  const raw = configured && configured.trim().length > 0 ? configured.trim() : DEFAULT_BASE_URL;
  return raw.endsWith("/") ? raw.slice(0, -1) : raw;
}

/** Scalar or repeated query parameter values accepted by the client. */
export type QueryParamValue =
  | string
  | number
  | boolean
  | readonly string[]
  | null
  | undefined;

/**
 * Build a full URL with optional query parameters, omitting empty values.
 * Array values are appended repeatedly, matching FastAPI list query parameters.
 */
export function buildApiUrl(
  path: string,
  params?: Record<string, QueryParamValue>,
): string {
  const normalizedPath = path.startsWith("/") ? path : `/${path}`;
  const base = getApiBaseUrl();
  const search = new URLSearchParams();

  if (params) {
    for (const [key, value] of Object.entries(params)) {
      if (Array.isArray(value)) {
        for (const item of value) {
          if (String(item).trim() !== "") {
            search.append(key, String(item));
          }
        }
        continue;
      }
      if (value !== undefined && value !== null && String(value).trim() !== "") {
        search.set(key, String(value));
      }
    }
  }

  const query = search.toString();
  return query ? `${base}${normalizedPath}?${query}` : `${base}${normalizedPath}`;
}

interface ValidationErrorItem {
  loc?: Array<string | number>;
  msg?: string;
}

/**
 * Extract a human-readable detail message from FastAPI JSON error payloads.
 */
function extractErrorDetail(payload: unknown, status: number): string {
  if (payload && typeof payload === "object" && "detail" in payload) {
    const detail = (payload as { detail: unknown }).detail;
    if (typeof detail === "string" && detail.trim().length > 0) {
      return detail;
    }
    if (Array.isArray(detail)) {
      const messages = detail
        .map((item) => {
          if (typeof item === "string") {
            return item;
          }
          if (item && typeof item === "object") {
            const entry = item as ValidationErrorItem;
            const field = Array.isArray(entry.loc) ? entry.loc[entry.loc.length - 1] : undefined;
            if (entry.msg && field !== undefined) {
              return `${String(field)}: ${entry.msg}`;
            }
            if (entry.msg) {
              return entry.msg;
            }
          }
          return null;
        })
        .filter((msg): msg is string => msg !== null);

      if (messages.length > 0) {
        return messages.join("; ");
      }
    }
  }

  if (status === 404) {
    return "Recurso não encontrado.";
  }
  if (status === 422) {
    return "Parâmetros de consulta inválidos.";
  }
  if (status >= 500) {
    return "Erro interno no servidor da API.";
  }
  return `Erro inesperado na requisição (HTTP ${status}).`;
}

/**
 * Execute a GET request against the API and parse JSON with typed error handling.
 */
export async function apiGet<T>(
  path: string,
  options?: {
    params?: Record<string, QueryParamValue>;
    signal?: AbortSignal;
  },
): Promise<T> {
  const url = buildApiUrl(path, options?.params);

  let response: Response;
  try {
    response = await fetch(url, {
      method: "GET",
      headers: {
        Accept: "application/json",
      },
      signal: options?.signal,
    });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") {
      throw error;
    }
    throw new ApiError(
      0,
      "Não foi possível conectar à API. Verifique se o servidor está ativo.",
      true,
    );
  }

  if (!response.ok) {
    let payload: unknown = null;
    try {
      payload = await response.json();
    } catch {
      payload = null;
    }
    throw new ApiError(response.status, extractErrorDetail(payload, response.status));
  }

  return (await response.json()) as T;
}
