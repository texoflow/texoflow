/** Requests to the Studio's own API, and the errors it answers with. */

import type { Diagnostic } from "./types";

/** The session address, `/s/<token>`: every request goes below it. */
export const BASE = /^\/s\/[^/]+/.exec(window.location.pathname)?.[0] ?? "";

export class ApiError extends Error {
  readonly fix: string;
  readonly status: number;
  readonly diagnostics: Diagnostic[];

  constructor(message: string, fix: string, status: number, diagnostics: Diagnostic[] = []) {
    super(message);
    this.fix = fix;
    this.status = status;
    this.diagnostics = diagnostics;
  }
}

interface ErrorBody {
  error?: { message?: string; fix?: string; diagnostics?: Diagnostic[] };
}

async function request<T>(method: "GET" | "POST" | "PUT", path: string, body?: object): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${BASE}/api/${path}`, {
      method,
      ...(body === undefined
        ? {}
        : {
            body: JSON.stringify(body),
            headers: { "Content-Type": "application/json" },
          }),
    });
  } catch {
    throw new ApiError(
      "The Studio is not answering.",
      "Check that texo studio is still running in your terminal.",
      0,
    );
  }
  const data: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    const error = (data as ErrorBody | null)?.error;
    throw new ApiError(
      error?.message ?? `The Studio answered with status ${String(response.status)}.`,
      error?.fix ?? "Reload the page.",
      response.status,
      error?.diagnostics,
    );
  }
  return data as T;
}

export const get = <T>(path: string) => request<T>("GET", path);
export const post = <T>(path: string, body: object = {}) => request<T>("POST", path, body);
export const put = <T>(path: string, body: object) => request<T>("PUT", path, body);

export function asApiError(error: unknown): ApiError {
  return error instanceof ApiError
    ? error
    : new ApiError("Something went wrong in the page.", "Reload the page and try again.", 0);
}
