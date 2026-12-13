// Pure helpers for the agent's Server-Sent Events stream. No React, no fetch:
// that makes them easy to unit-test (see sse.test.ts).

import type { AgentEvent } from "./types";

/**
 * Split buffered stream text into complete SSE messages.
 *
 * SSE wire format: each message is one or more "data: <json>" lines followed by a
 * blank line ("\n\n"). A network chunk can contain several messages, or half of
 * one, so we return the complete ones and keep the unfinished tail in `rest`.
 * A malformed message is skipped (reported via onBadLine) instead of killing the
 * whole stream.
 */
export function parseSSE(buffer: string, onBadLine?: (line: string) => void): { events: AgentEvent[]; rest: string } {
  const events: AgentEvent[] = [];
  const normalized = buffer.replace(/\r\n/g, "\n");
  const parts = normalized.split("\n\n");
  const rest = parts.pop() ?? ""; // last part has no terminating blank line yet
  for (const raw of parts) {
    for (const line of raw.split("\n")) {
      if (!line.startsWith("data:")) continue; // comments / keep-alives / other fields
      const payload = line.slice(5).trimStart();
      try {
        events.push(JSON.parse(payload) as AgentEvent);
      } catch {
        onBadLine?.(line);
      }
    }
  }
  return { events, rest };
}

/** Consecutive "thought" tokens are merged into one block of text, so the UI
 *  renders a paragraph instead of thousands of one-word events. */
export function mergeEvent(prev: AgentEvent[], e: AgentEvent): AgentEvent[] {
  const last = prev[prev.length - 1];
  if (e.type === "thought" && last?.type === "thought") {
    return [...prev.slice(0, -1), { type: "thought", text: last.text + e.text }];
  }
  return [...prev, e];
}

export type StreamOutcome =
  | { phase: "completed" | "awaiting_approval" }
  | { phase: "error"; message: string; retryable: boolean };

/**
 * Decide how a stream ended from the events it delivered.
 *
 * The server always finishes with a `done` (or `error`) event. If the connection
 * closes WITHOUT one, the server crashed, restarted or a proxy cut the connection:
 * that is an error, never "completed". (Defaulting to success is a classic bug.)
 */
export function outcomeOf(events: AgentEvent[]): StreamOutcome {
  for (let i = events.length - 1; i >= 0; i--) {
    const e = events[i];
    if (e.type === "error") return { phase: "error", message: e.message, retryable: e.retryable };
    if (e.type === "done") return { phase: e.status === "awaiting_approval" ? "awaiting_approval" : "completed" };
  }
  return {
    phase: "error",
    message: "Connection to the agent was lost before it finished. The backend may have restarted.",
    retryable: true,
  };
}
