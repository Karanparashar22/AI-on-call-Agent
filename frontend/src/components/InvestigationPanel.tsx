"use client";

// Renders the agent's event stream as a timeline of UI components
// ("generative UI"): tool calls become expandable cards, the diagnosis and
// report become structured cards, and the fix becomes an approval form.

import { useEffect, useRef, useState } from "react";
import type { Phase } from "@/hooks/useInvestigation";
import type { AgentEvent, Diagnosis, IncidentReport, RemediationPlan } from "@/lib/types";
import { StatusBadge } from "./dashboard";

type ToolResult = Extract<AgentEvent, { type: "tool_result" }>;

interface Props {
  phase: Phase;
  events: AgentEvent[];
  error: { message: string; retryable: boolean } | null;
  alertId: number | null;
  onStop: () => void;
  onRetry: () => void;
  onDecide: (approved: boolean, comment?: string) => void;
}

export function InvestigationPanel({ phase, events, error, alertId, onStop, onRetry, onDecide }: Props) {
  const bottom = useRef<HTMLDivElement>(null);
  // Keep the newest event in view. The braces matter: an arrow function without them
  // *returns* scrollIntoView's result, and React treats any value an effect returns as
  // its cleanup function. Newer browsers return a Promise from scrollIntoView(), which
  // React later tries to call as destroy() -> "destroy is not a function".
  useEffect(() => {
    bottom.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }, [events.length]);

  // Pair every tool_result with its tool_call (same id).
  const results = new Map<string, ToolResult>();
  for (const e of events) if (e.type === "tool_result") results.set(e.id, e);

  if (phase === "idle") {
    return (
      <Panel phase={phase}>
        <p className="text-sm text-neutral-400">
          Inject a failure on the left, then press <b className="text-neutral-200">Investigate with agent</b> on the alert.
          The agent&apos;s steps, tool calls and findings stream here live.
        </p>
      </Panel>
    );
  }

  return (
    <Panel phase={phase} alertId={alertId} onStop={onStop}>
      <ol className="space-y-3">
        {events.map((e, i) => (
          <li key={i}>
            <EventView event={e} result={e.type === "tool_call" ? results.get(e.id) : undefined}
                       phase={phase} onDecide={onDecide} />
          </li>
        ))}
      </ol>

      {phase === "running" && (
        <p className="mt-4 flex items-center gap-2 text-xs text-neutral-400">
          <span className="h-2 w-2 animate-pulse rounded-full bg-[#338ced]" /> Agent is working…
        </p>
      )}
      {phase === "stopped" && (
        <Notice tone="warn">
          Stopped. The request was cancelled on the server as well.{" "}
          <button onClick={onRetry} className="underline">Start again</button>
        </Notice>
      )}
      {phase === "error" && error && (
        <Notice tone="error">
          {error.message}{" "}
          {error.retryable && <button onClick={onRetry} className="ml-1 rounded bg-neutral-700 px-2 py-0.5 text-neutral-100">Retry</button>}
        </Notice>
      )}
      <div ref={bottom} />
    </Panel>
  );
}

function Panel({ phase, alertId, onStop, children }: { phase: Phase; alertId?: number | null; onStop?: () => void; children: React.ReactNode }) {
  const label: Record<Phase, string> = {
    idle: "Idle", running: "Investigating", awaiting_approval: "Waiting for your approval",
    completed: "Completed", error: "Failed", stopped: "Stopped",
  };
  return (
    <section className="flex h-full flex-col rounded-lg border border-neutral-800 bg-[#191919]">
      <header className="flex items-center justify-between border-b border-neutral-800 px-4 py-3">
        <div>
          <h2 className="text-sm font-semibold text-neutral-100">On-call agent</h2>
          <p className="text-xs text-neutral-400">{alertId ? `Alert #${alertId} · ` : ""}{label[phase]}</p>
        </div>
        {phase === "running" && onStop && (
          <button onClick={onStop} className="rounded-md border border-neutral-600 px-3 py-1 text-xs text-neutral-100 hover:border-neutral-400">
            ■ Stop
          </button>
        )}
      </header>
      <div className="flex-1 overflow-y-auto p-4">{children}</div>
    </section>
  );
}

function EventView({ event: e, result, phase, onDecide }: {
  event: AgentEvent; result?: ToolResult; phase: Phase; onDecide: Props["onDecide"];
}) {
  switch (e.type) {
    case "step":
      if (e.node === "triage") return <Divider>Automatic triage · code runs 4 checks in parallel</Divider>;
      if (e.node === "investigate") return <Divider>Step {e.step} of max {e.max_steps}</Divider>;
      if (e.node === "approved") return <Divider>✔ You approved the fix</Divider>;
      if (e.node === "rejected") return <Divider>✘ You rejected the fix</Divider>;
      return <Divider>{e.node}</Divider>;
    case "thought":
      return <p className="text-sm leading-relaxed text-neutral-300">{e.text}</p>;
    case "tool_call":
      return <ToolCard name={e.name} args={e.args} result={result} />;
    case "llm_call":
      return (
        <p className="font-mono text-[11px] text-neutral-500">
          LLM · {e.node} · {(e.latency_ms / 1000).toFixed(1)}s
          {e.usage?.input_tokens != null && ` · ${e.usage.input_tokens} in / ${e.usage.output_tokens} out tokens`}
        </p>
      );
    case "step_limit_reached":
      return <Notice tone="warn">Step limit ({e.max_steps}) reached. Diagnosing with the evidence gathered so far.</Notice>;
    case "plan_rejected":
      return <Notice tone="warn">Guardrail blocked the proposed fix ({e.plan.action} on {e.plan.service}): {e.reason}</Notice>;
    case "diagnosis":
      return <DiagnosisCard d={e.diagnosis} />;
    case "approval_required":
      return <ApprovalCard plan={e.plan} expiresAt={e.expires_at} active={phase === "awaiting_approval"} onDecide={onDecide} />;
    case "remediation_result":
      if (!e.executed) {
        return (
          <Notice tone="warn">
            <b>Fix not executed: safety check blocked it.</b> {e.blocked_reason}. Nothing in production was changed.
          </Notice>
        );
      }
      return (
        <Card title={e.ok ? "Fix executed" : "Fix failed"}>
          <pre className="whitespace-pre-wrap font-mono text-xs text-neutral-300">{JSON.stringify(e.result, null, 2)}</pre>
          <p className="mt-2 flex items-center gap-2 text-xs text-neutral-400">Health after fix: <StatusBadge status={e.health_after.status} /></p>
        </Card>
      );
    case "report":
      return <ReportCard r={e.report} />;
    default:
      return null; // run_started, done, error are shown elsewhere
  }
}

function ToolCard({ name, args, result }: { name: string; args: Record<string, unknown>; result?: ToolResult }) {
  const argText = Object.entries(args).map(([k, v]) => `${k}=${JSON.stringify(v)}`).join(", ");
  return (
    <details className="group rounded-md border border-neutral-800 bg-neutral-900/60">
      <summary className="flex cursor-pointer list-none items-center justify-between gap-2 px-3 py-2">
        <span className="truncate font-mono text-xs text-neutral-200">
          <span className="text-[#338ced]">⚙ {name}</span>({argText})
        </span>
        <span className="shrink-0 font-mono text-[11px] text-neutral-400">
          {!result ? "running…" : result.ok ? `✓ ${result.duration_ms}ms` : "✗ failed"}
        </span>
      </summary>
      {result && (
        <pre className="max-h-64 overflow-auto border-t border-neutral-800 px-3 py-2 font-mono text-[11px] whitespace-pre-wrap text-neutral-400">
          {prettyJson(result.output)}
        </pre>
      )}
    </details>
  );
}

function DiagnosisCard({ d }: { d: Diagnosis }) {
  return (
    <Card title="Diagnosis">
      <p className="text-sm text-neutral-200">{d.summary}</p>
      <dl className="mt-3 grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-xs">
        <dt className="text-neutral-500">Root cause</dt><dd className="text-neutral-200">{d.root_cause}</dd>
        <dt className="text-neutral-500">Origin</dt><dd className="font-mono text-neutral-200">{d.root_cause_service}</dd>
        <dt className="text-neutral-500">Affected</dt><dd className="font-mono text-neutral-200">{d.affected_services.join(", ")}</dd>
        <dt className="text-neutral-500">Confidence</dt>
        <dd className="text-neutral-200">{d.confidence}{d.confidence_rationale && <span className="text-neutral-400"> · {d.confidence_rationale}</span>}</dd>
      </dl>
      <p className="mt-3 text-xs text-neutral-500">Evidence</p>
      <ul className="mt-1 list-disc space-y-1 pl-4 text-xs text-neutral-300">
        {d.evidence.map((ev, i) => <li key={i}>{ev}</li>)}
      </ul>
      {!d.remediation && <p className="mt-3 text-xs text-neutral-400">No automatic fix proposed.</p>}
    </Card>
  );
}

function ApprovalCard({ plan, expiresAt, active, onDecide }: {
  plan: RemediationPlan; expiresAt?: string; active: boolean; onDecide: Props["onDecide"];
}) {
  const [comment, setComment] = useState("");
  const [sent, setSent] = useState(false); // disable the buttons after one click (no double submit)
  const decide = (approved: boolean) => {
    setSent(true);
    onDecide(approved, comment);
  };
  const what =
    plan.action === "rollback_deploy" ? `Roll back ${plan.service} to v${plan.target_version}`
    : plan.action === "scale_service" ? `Scale ${plan.service} to ${plan.replicas} replicas`
    : `Restart ${plan.service}`;
  return (
    <div className="rounded-md border-2 border-[#fbb315]/70 bg-neutral-900 p-4">
      <p className="text-xs font-semibold uppercase tracking-wide text-[#fbb315]">▲ Approval required: changes production</p>
      <p className="mt-2 font-mono text-sm text-neutral-100">{what}</p>
      <p className="mt-2 text-xs text-neutral-300"><span className="text-neutral-500">Why: </span>{plan.rationale}</p>
      <p className="mt-1 text-xs text-neutral-300"><span className="text-neutral-500">Risk: </span>{plan.risk}</p>
      {expiresAt && (
        <p className="mt-1 text-[11px] text-neutral-500">
          Approval valid until {new Date(expiresAt).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}.
          The plan is re-checked against live state right before it runs.
        </p>
      )}
      {active ? (
        <div className="mt-3 space-y-2">
          <input value={comment} onChange={(e) => setComment(e.target.value)} maxLength={500}
                 placeholder="Optional comment for the incident log" aria-label="Comment for the incident log"
                 className="w-full rounded border border-neutral-700 bg-neutral-950 px-2 py-1 text-xs text-neutral-100" />
          <div className="flex flex-wrap gap-2">
            <button onClick={() => decide(true)} disabled={sent}
                    className="rounded bg-[#0aac23] px-3 py-1 text-xs font-semibold text-white hover:brightness-110 disabled:opacity-50">Approve &amp; execute</button>
            <button onClick={() => decide(false)} disabled={sent}
                    className="rounded border border-neutral-600 px-3 py-1 text-xs text-neutral-100 hover:border-neutral-400 disabled:opacity-50">Reject</button>
          </div>
        </div>
      ) : (
        <p className="mt-3 text-[11px] text-neutral-500">Decision recorded.</p>
      )}
    </div>
  );
}

export function ReportCard({ r }: { r: IncidentReport }) {
  const resolved = r.status === "resolved";
  return (
    <Card title="Incident report">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm font-semibold text-neutral-100">{r.title}</p>
        <span className="text-xs text-neutral-200">
          <span style={{ color: resolved ? "#0aac23" : "#dc3c3d" }} aria-hidden>{resolved ? "● " : "■ "}</span>
          {r.status} · {r.severity}
        </span>
      </div>
      <p className="mt-1 text-xs text-neutral-300">{r.summary}</p>

      <dl className="mt-3 grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-xs">
        <dt className="text-neutral-500">Root cause</dt><dd className="text-neutral-200">{r.root_cause}</dd>
        <dt className="text-neutral-500">Origin</dt><dd className="font-mono text-neutral-200">{r.root_cause_service}</dd>
        <dt className="text-neutral-500">Affected</dt><dd className="font-mono text-neutral-200">{(r.affected_services ?? []).join(", ") || "-"}</dd>
        <dt className="text-neutral-500">Proposed</dt><dd className="text-neutral-200">{r.proposed_action}</dd>
        <dt className="text-neutral-500">Decision</dt><dd className="text-neutral-200">{r.human_decision}</dd>
        <dt className="text-neutral-500">Result</dt><dd className="text-neutral-200">{r.remediation_taken}</dd>
        <dt className="text-neutral-500">Recovery</dt>
        <dd className="flex flex-wrap gap-x-3">
          {Object.entries(r.recovery_status ?? {}).map(([svc, st]) => (
            <span key={svc} className="inline-flex items-center gap-1"><span className="font-mono text-neutral-300">{svc}</span><StatusBadge status={st} /></span>
          ))}
        </dd>
      </dl>

      {r.timeline?.length > 0 && (
        <>
          <p className="mt-3 text-xs text-neutral-500">Timeline (UTC)</p>
          <table className="mt-1 w-full text-xs">
            <tbody>
              {r.timeline.map((t, i) => (
                <tr key={i} className="border-t border-neutral-800">
                  <td className="py-1 pr-3 align-top font-mono text-neutral-500">{t.time}</td>
                  <td className="py-1 text-neutral-300">{t.event}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
      <List title="Evidence" items={r.evidence} />
      <List title="Remaining risks" items={r.remaining_risks} />
      <List title="Follow-ups" items={r.follow_ups} />
    </Card>
  );
}

function List({ title, items }: { title: string; items: string[] }) {
  if (!items?.length) return null;
  return (
    <>
      <p className="mt-3 text-xs text-neutral-500">{title}</p>
      <ul className="mt-1 list-disc space-y-1 pl-4 text-xs text-neutral-300">
        {items.map((x, i) => <li key={i}>{x}</li>)}
      </ul>
    </>
  );
}

function Card({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div className="rounded-md border border-neutral-700 bg-neutral-900 p-4">
      <p className="mb-2 text-xs font-semibold uppercase tracking-wide text-neutral-400">{title}</p>
      {children}
    </div>
  );
}

function Divider({ children }: { children: React.ReactNode }) {
  return (
    <div className="flex items-center gap-2 pt-1 text-[11px] uppercase tracking-wide text-neutral-500">
      <span className="h-px flex-1 bg-neutral-800" />{children}<span className="h-px flex-1 bg-neutral-800" />
    </div>
  );
}

function Notice({ tone, children }: { tone: "warn" | "error"; children: React.ReactNode }) {
  const icon = tone === "error" ? "■" : "▲";
  const color = tone === "error" ? "#dc3c3d" : "#fbb315";
  return (
    <div className="mt-3 rounded-md border border-neutral-700 bg-neutral-900 px-3 py-2 text-xs text-neutral-200">
      <span style={{ color }} aria-hidden>{icon} </span>{children}
    </div>
  );
}

function prettyJson(text: string): string {
  try {
    return JSON.stringify(JSON.parse(text), null, 2);
  } catch {
    return text;
  }
}
