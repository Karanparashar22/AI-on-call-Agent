// Unit tests for the stream helpers. Run: npm test
import { describe, expect, it, vi } from "vitest";
import { mergeEvent, outcomeOf, parseSSE } from "./sse";
import type { AgentEvent } from "./types";

describe("parseSSE", () => {
  it("parses complete messages and keeps a half-received one for later", () => {
    const { events, rest } = parseSSE('data: {"type":"thought","text":"a"}\n\ndata: {"type":"thou');
    expect(events).toEqual([{ type: "thought", text: "a" }]);
    expect(rest).toBe('data: {"type":"thou');

    // the next network chunk completes it
    const next = parseSSE(rest + 'ght","text":"b"}\n\n');
    expect(next.events).toEqual([{ type: "thought", text: "b" }]);
    expect(next.rest).toBe("");
  });

  it("handles several messages in one chunk and Windows line endings", () => {
    const { events } = parseSSE('data: {"type":"done","status":"completed"}\r\n\r\ndata: {"type":"run_started","thread_id":"t"}\n\n');
    expect(events.map((e) => e.type)).toEqual(["done", "run_started"]);
  });

  it("skips a malformed message instead of crashing the stream", () => {
    const bad = vi.fn();
    const { events } = parseSSE('data: {not json}\n\ndata: {"type":"thought","text":"ok"}\n\n', bad);
    expect(events).toEqual([{ type: "thought", text: "ok" }]);
    expect(bad).toHaveBeenCalledOnce();
  });

  it("ignores SSE comments / keep-alive lines", () => {
    expect(parseSSE(": ping\n\n").events).toEqual([]);
  });
});

describe("mergeEvent", () => {
  it("joins consecutive thought tokens into one paragraph", () => {
    let list: AgentEvent[] = [];
    for (const t of ["Check", "ing ", "payments"]) list = mergeEvent(list, { type: "thought", text: t });
    expect(list).toEqual([{ type: "thought", text: "Checking payments" }]);
  });

  it("does not merge across other events", () => {
    let list: AgentEvent[] = [{ type: "thought", text: "a" }];
    list = mergeEvent(list, { type: "step", node: "investigate", step: 2, max_steps: 8 });
    list = mergeEvent(list, { type: "thought", text: "b" });
    expect(list).toHaveLength(3);
  });
});

describe("outcomeOf", () => {
  it("is completed / awaiting_approval only when the server said so", () => {
    expect(outcomeOf([{ type: "done", status: "completed" }])).toEqual({ phase: "completed" });
    expect(outcomeOf([{ type: "done", status: "awaiting_approval" }])).toEqual({ phase: "awaiting_approval" });
  });

  it("reports server errors with their retryable flag", () => {
    const out = outcomeOf([{ type: "error", message: "GROQ_API_KEY is not set", retryable: false }]);
    expect(out).toEqual({ phase: "error", message: "GROQ_API_KEY is not set", retryable: false });
  });

  it("treats a stream that ends without `done` as a lost connection, not success", () => {
    const out = outcomeOf([{ type: "run_started", thread_id: "t" }, { type: "thought", text: "Checking" }]);
    expect(out.phase).toBe("error");
    if (out.phase === "error") expect(out.retryable).toBe(true);
  });
});
