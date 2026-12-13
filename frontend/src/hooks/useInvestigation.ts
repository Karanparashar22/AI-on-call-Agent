"use client";

// All the state of one agent investigation, as a small state machine:
//
//   idle ──start()──▶ running ──(approval_required)──▶ awaiting_approval
//                       │  ▲                                │ decide()
//                       │  └────────────────────────────────┘
//                       ├──(done)──▶ completed
//                       ├──(error, or stream ended without done)─▶ error ──retry()──▶ running
//                       └──stop()──▶ stopped
//
// Components only read `phase`/`events` and call the actions; they never deal
// with fetch, streams or AbortControllers.

import { useCallback, useRef, useState } from "react";
import { ApiError, postSSE } from "@/lib/api";
import { mergeEvent, outcomeOf } from "@/lib/sse";
import type { AgentEvent } from "@/lib/types";

export type Phase = "idle" | "running" | "awaiting_approval" | "completed" | "error" | "stopped";

export function useInvestigation() {
  const [phase, setPhase] = useState<Phase>("idle");
  const [events, setEvents] = useState<AgentEvent[]>([]);
  const [error, setError] = useState<{ message: string; retryable: boolean } | null>(null);
  const [alertId, setAlertId] = useState<number | null>(null);
  const threadId = useRef<string | null>(null);
  const note = useRef<string | undefined>(undefined);
  const controller = useRef<AbortController | null>(null);

  const run = useCallback(async (path: string, body: unknown) => {
    controller.current?.abort();
    const ctrl = new AbortController();
    controller.current = ctrl;
    setPhase("running");
    setError(null);
    const received: AgentEvent[] = []; // this request's events, to decide how it ended
    try {
      await postSSE(
        path,
        body,
        (e) => {
          received.push(e);
          if (e.type === "run_started") threadId.current = e.thread_id;
          setEvents((prev) => mergeEvent(prev, e));
        },
        ctrl.signal,
      );
      const outcome = outcomeOf(received);
      if (outcome.phase === "error") setError({ message: outcome.message, retryable: outcome.retryable });
      setPhase(outcome.phase);
    } catch (err) {
      if (ctrl.signal.aborted) {
        setPhase("stopped"); // user pressed Stop - not an error
        return;
      }
      let message = err instanceof Error ? err.message : "Connection failed";
      if (err instanceof ApiError && err.status === 409) message += " Start a new investigation to continue.";
      // 400 = our input was rejected (e.g. the note guardrail): retrying the same input won't help.
      setError({ message, retryable: !(err instanceof ApiError && err.status === 400) });
      setPhase("error");
    }
  }, []);

  const start = useCallback(
    (id: number, userNote?: string) => {
      setAlertId(id);
      setEvents([]);
      threadId.current = null;
      note.current = userNote?.trim() || undefined;
      return run("/api/investigations", { alert_id: id, note: note.current ?? null });
    },
    [run],
  );

  const decide = useCallback(
    (approved: boolean, comment?: string) => {
      if (!threadId.current) return;
      setEvents((prev) => [...prev, { type: "step", node: approved ? "approved" : "rejected" }]);
      return run(`/api/investigations/${threadId.current}/decision`, { approved, comment: comment || null });
    },
    [run],
  );

  const stop = useCallback(() => controller.current?.abort(), []);

  const retry = useCallback(() => {
    if (alertId !== null) return start(alertId, note.current);
  }, [alertId, start]);

  return { phase, events, error, alertId, start, decide, stop, retry };
}
