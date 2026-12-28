import { getSession } from "next-auth/react";

type HttpMethod = "GET" | "POST" | "PUT" | "PATCH" | "DELETE";

let sessionPromise: Promise<any> | null = null;
let sessionCache: { value: any; expiresAt: number } | null = null;

// A short-lived session cache prevents every page query from independently
// calling /api/auth/session during navigation. Keep the window small so role
// and token changes are picked up promptly.
const SESSION_CACHE_TTL_MS = 5000;

async function getCachedSession() {
  if (sessionCache && Date.now() < sessionCache.expiresAt) {
    return sessionCache.value;
  }
  if (sessionPromise) return sessionPromise;

  sessionPromise = (async () => {
    for (let attempt = 0; attempt < 3; attempt++) {
      try {
        const session = await getSession();
        if (session) {
          sessionCache = {
            value: session,
            expiresAt: Date.now() + SESSION_CACHE_TTL_MS,
          };
          return session;
        }
      } catch {
        // transient fetch failure; retry below
      }
      if (attempt < 2) {
        await new Promise((resolve) => setTimeout(resolve, 250 * (attempt + 1)));
      }
    }
    return null;
  })();

  try {
    return await sessionPromise;
  } finally {
    sessionPromise = null;
  }
}

export interface ApiRequestOptions {
  params?: Record<string, string | number | boolean | undefined>;
  headers?: HeadersInit;
  body?: unknown;
  /** Optional per-request timeout override for long-running bulk workflows. */
  timeoutMs?: number;
}

function humanizeApiValidationError(fieldValue: unknown, messageValue: unknown): string {
  const field = String(fieldValue || "").split(".").pop()?.replace(/^\\w+\\[\\d+\\]$/, "") || "";
  const message = String(messageValue || "").toLowerCase();

  if (field === "deliveryAddress") {
    if (message.includes("at least") || message.includes("too short") || message.includes("string_too_short")) {
      return "Please enter the full customer delivery address, including the house number and street or area. A single digit or short name is not enough.";
    }
    return "Please check the customer delivery address and enter the complete address.";
  }
  if (field === "deliveryLocality") {
    return "Please enter a complete locality or city name.";
  }
  if (field === "deliveryDistrict") {
    return "Please enter a complete delivery district.";
  }
  return "Some delivery details are incomplete or invalid. Please check the customer address, locality and district, then try again.";
}

function extractErrorMessage(text: string, fallback: string): string {
  if (!text) return fallback;
  try {
    const parsed = JSON.parse(text);
    const err = parsed?.error;
    const details = Array.isArray(err?.details)
      ? err.details
      : Array.isArray(parsed?.details)
        ? parsed.details
        : Array.isArray(parsed?.detail)
          ? parsed.detail
          : [];

    // Our FastAPI validation handler returns { error: { message, details } }.
    // Do not concatenate raw Pydantic messages into a toast: translate them
    // into clear instructions suitable for warehouse users.
    if (String(err?.code || "").toUpperCase() === "VALIDATION_ERROR" ||
        String(err?.message || "").toLowerCase() === "validation failed") {
      if (details.length) {
        const messages = details.map((item: any) =>
          humanizeApiValidationError(item?.field || item?.loc?.[item.loc.length - 1], item?.message || item?.msg)
        );
        return [...new Set(messages)].join(" ");
      }
      return "Some delivery details are incomplete or invalid. Please check the customer address, locality and district, then try again.";
    }

    if (err?.message) return String(err.message);
    if (typeof parsed?.detail === "string") return parsed.detail;
    if (parsed?.detail && typeof parsed.detail === "object" && parsed.detail.message) {
      return String(parsed.detail.message);
    }
    if (details.length) {
      const messages = details.map((item: any) =>
        humanizeApiValidationError(item?.field || item?.loc?.[item.loc.length - 1], item?.message || item?.msg)
      );
      return [...new Set(messages)].join(" ");
    }
    if (parsed?.message) return String(parsed.message);
  } catch {
    // not JSON — fall through to raw text
  }
  const normalizedText = text.toLowerCase();
  if (normalizedText.includes("validation failed") || normalizedText.includes("string should have at least 5 characters")) {
    return "Some delivery details are incomplete or invalid. Please check the customer address, locality and district, then try again.";
  }
  return text || fallback;
}

function buildUrl(path: string, params?: Record<string, string | number | boolean | undefined>) {
  const prefix = process.env.NEXT_PUBLIC_API_URL || process.env.API_URL || "http://localhost:8000/api/v1";
  const base = prefix
    ? prefix.endsWith("/api/v1") ? prefix : `${prefix.replace(/\/$/, "")}/api/v1`
    : "/api/v1";
  const normalizedPath = path.startsWith("/") ? path : `/${path}`;
  const url = new URL(`${base}${normalizedPath}`, window.location.origin);

  if (params) {
    Object.entries(params).forEach(([key, value]) => {
      if (value !== undefined) {
        url.searchParams.set(key, String(value));
      }
    });
  }

  return url.toString();
}

async function request<T = any>(method: HttpMethod, path: string, options: ApiRequestOptions = {}) {
  const headers = new Headers(options.headers || {});
  const accessToken = await getCachedSession();
  const bodyIsFormData = typeof FormData !== "undefined" && options.body instanceof FormData;

  if (accessToken?.accessToken && !headers.has("Authorization")) {
    headers.set("Authorization", `Bearer ${accessToken.accessToken}`);
  }

  if (options.body !== undefined && !bodyIsFormData && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  const url = buildUrl(path, options.params);

  let response: Response;
  try {
    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), Math.max(1000, options.timeoutMs ?? 15000));
    try {
      response = await fetch(url, {
        method,
        headers,
        credentials: "include",
        signal: controller.signal,
        body: options.body === undefined ? undefined : bodyIsFormData ? options.body as FormData : JSON.stringify(options.body),
      });
    } catch (firstError: any) {
      if (firstError?.name === "AbortError") {
        throw new Error(`Request timeout: ${method} ${url}`);
      }
      throw new Error(`Network error: ${method} ${url} (${firstError?.message || firstError})`);
    } finally {
      clearTimeout(timeoutId);
    }
  } catch (fetchError: any) {
    throw new Error(fetchError?.message || `Network error: ${method} ${url}`);
  }

  if (response.status === 401 && accessToken?.accessToken) {
    const { signOut } = await import("next-auth/react");
    const { clearTransientState } = await import("../store/clear-transient-state");
    clearTransientState();
    await signOut({ redirect: false });
    window.location.href = "/login?expired=true";
    throw new Error("Session expired. Please login again.");
  }

if (!response.ok) {
    const text = await response.text().catch(() => "");
    let responseData: any = null;
    try {
      responseData = text ? JSON.parse(text) : null;
    } catch {
      responseData = null;
    }
    const error = new Error(extractErrorMessage(text, `Request failed with status ${response.status}`));
    Object.assign(error, {
      status: response.status,
      responseData,
      detail: responseData?.detail,
      response: { status: response.status, data: responseData },
    });
    throw error;
  }

  if (response.status === 204) {
    return null as T;
  }

  const contentType = response.headers.get("content-type") || "";
  if (contentType.includes("application/json")) {
    // Some legacy endpoints incorrectly return an empty body with a JSON
    // content-type. Read as text first so that response.json() cannot throw
    // an opaque "Unexpected end of JSON input" runtime error.
    const responseText = await response.text();
    if (!responseText.trim()) {
      return null as T;
    }
    let payload: any;
    try {
      payload = JSON.parse(responseText);
    } catch {
      throw new Error(`Invalid JSON response from ${method} ${url}`);
    }

    // The backend historically exposes both direct payloads and `{ data: ... }`
    // envelopes. Keep the envelope for pages that use `response.data`, while
    // also exposing object fields at the top level so pages using
    // `response.stats`, `response.orders`, etc. continue to work.
    if (
      payload &&
      typeof payload === "object" &&
      !Array.isArray(payload) &&
      payload.data &&
      typeof payload.data === "object" &&
      !Array.isArray(payload.data)
    ) {
      return ({ ...payload.data, ...payload } as unknown) as T;
    }

    return payload as T;
  }

  return (await response.text()) as T;
}

async function requestBlob(path: string, options: ApiRequestOptions = {}): Promise<Blob> {
  const headers = new Headers(options.headers || {});
  const accessToken = await getCachedSession();

  if (accessToken?.accessToken && !headers.has("Authorization")) {
    headers.set("Authorization", `Bearer ${accessToken.accessToken}`);
  }

  const url = buildUrl(path, options.params);

  let response: Response;
  try {
    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), 30000);
    try {
      response = await fetch(url, {
        method: "GET",
        headers,
        credentials: "include",
        signal: controller.signal,
      });
    } catch (firstError: any) {
      if (firstError?.name === "AbortError") {
        throw new Error(`Request timeout: GET ${url}`);
      }
      try {
        response = await fetch(url, {
          method: "GET",
          headers,
          credentials: "include",
        });
      } catch {
        throw new Error(`Network error: GET ${url} (${firstError?.message || firstError})`);
      }
    } finally {
      clearTimeout(timeoutId);
    }
  } catch (fetchError: any) {
    throw new Error(fetchError?.message || `Network error: GET ${url}`);
  }

  if (response.status === 401 && accessToken?.accessToken) {
    const { signOut } = await import("next-auth/react");
    const { clearTransientState } = await import("../store/clear-transient-state");
    clearTransientState();
    await signOut({ redirect: false });
    window.location.href = "/login?expired=true";
    throw new Error("Session expired. Please login again.");
  }

  if (!response.ok) {
    const text = await response.text().catch(() => "");
    throw new Error(extractErrorMessage(text, `Request failed with status ${response.status}`));
  }

  return await response.blob();
}

async function uploadFile(path: string, file: File): Promise<any> {
  const headers = new Headers();
  const accessToken = await getCachedSession();

  if (accessToken?.accessToken && !headers.has("Authorization")) {
    headers.set("Authorization", `Bearer ${accessToken.accessToken}`);
  }

  const formData = new FormData();
  formData.append("file", file);

  const url = buildUrl(path);

  let response: Response;
  try {
    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), 30000);
    try {
      response = await fetch(url, {
        method: "POST",
        headers,
        credentials: "include",
        signal: controller.signal,
        body: formData,
      });
    } catch (firstError: any) {
      if (firstError?.name === "AbortError") {
        throw new Error(`Upload timeout: POST ${url}`);
      }
      try {
        response = await fetch(url, {
          method: "POST",
          headers,
          credentials: "include",
          body: formData,
        });
      } catch {
        throw new Error(`Network error: POST ${url} (${firstError?.message || firstError})`);
      }
    } finally {
      clearTimeout(timeoutId);
    }
  } catch (fetchError: any) {
    throw new Error(fetchError?.message || `Network error: POST ${url}`);
  }

  if (response.status === 401 && accessToken?.accessToken) {
    const { signOut } = await import("next-auth/react");
    const { clearTransientState } = await import("../store/clear-transient-state");
    clearTransientState();
    await signOut({ redirect: false });
    window.location.href = "/login?expired=true";
    throw new Error("Session expired. Please login again.");
  }

if (!response.ok) {
    const text = await response.text().catch(() => "");
    throw new Error(extractErrorMessage(text, `Request failed with status ${response.status}`));
  }

  return await response.json();
}

export const api = {
  get: <T = any>(path: string, options?: ApiRequestOptions) => request<T>("GET", path, options),
  post: <T = any>(path: string, body?: unknown, options?: Omit<ApiRequestOptions, "body">) =>
    request<T>("POST", path, { ...options, body }),
  put: <T = any>(path: string, body?: unknown, options?: Omit<ApiRequestOptions, "body">) =>
    request<T>("PUT", path, { ...options, body }),
  patch: <T = any>(path: string, body?: unknown, options?: Omit<ApiRequestOptions, "body">) =>
    request<T>("PATCH", path, { ...options, body }),
  delete: <T = any>(path: string, options?: ApiRequestOptions) => request<T>("DELETE", path, options),
  blob: (path: string, options?: ApiRequestOptions) => requestBlob(path, options),
  upload: (path: string, file: File) => uploadFile(path, file),
};
