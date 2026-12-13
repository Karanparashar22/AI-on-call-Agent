// How the frontend talks to the backend.
//
// NEXT_PUBLIC_API_URL is baked into the browser bundle at BUILD time
// (set it in frontend/.env.local locally, and in Vercel's env settings in production).
// Never put secrets in a NEXT_PUBLIC_ variable - every visitor can read it.

import { parseSSE } from "./sse";
import type { AgentEvent, Dashboard, IncidentRecord } from "./types";

export const API_URL = (process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000").replace(/\/$/, "");

/** An HTTP error with the status code, so callers can react to e.g. 409 differently. */
export class ApiError extends Error {
  constructor(message: string, public status: number) {
    super(message);
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_URL}${path}`, init);
  if (!res.ok) throw new ApiError(await errorMessage(res), res.status);
  return res.json() as Promise<T>;
}

async function errorMessage(res: Response): Promise<string> {
  try {
    const body = await res.json();
    if (typeof body.detail === "string") return body.detail;
  } catch {}
  return `Request failed (${res.status})`;
}

export const api = {
  dashboard: () => request<Dashboard>("/api/dashboard", { cache: "no-store" }),
  incidents: () => request<{ incidents: IncidentRecord[] }>("/api/incidents", { cache: "no-store" }),
  inject: (scenario: string) => request(`/api/chaos/${scenario}`, { method: "POST" }),
  reset: () => request("/api/chaos/reset", { method: "POST" }),
};

/**
 * POST a JSON body and read the response as a Server-Sent Events stream.
 *
 * Why not the browser's built-in EventSource? It only supports GET requests and
 * can't be aborted per request as cleanly. fetch() + a stream reader supports
 * POST bodies and AbortController (our Stop button).
 */
export async function postSSE(
  path: string,
  body: unknown,
  onEvent: (e: AgentEvent) => void,
  signal: AbortSignal,
): Promise<void> {
  const res = await fetch(`${API_URL}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal,
  });
  if (!res.ok || !res.body) throw new ApiError(await errorMessage(res), res.status);

  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  const warn = (line: string) => console.warn("Skipping malformed SSE line:", line.slice(0, 200));
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    const { events, rest } = parseSSE(buffer + value, warn);
    buffer = rest;
    events.forEach(onEvent);
  }
  // The stream may end without a final blank line: process what's left.
  if (buffer.trim()) parseSSE(buffer + "\n\n", warn).events.forEach(onEvent);
}
