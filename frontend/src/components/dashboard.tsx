"use client";

import { useState } from "react";
import type { AlertInfo, HealthStatus, Scenario, ServiceInfo } from "@/lib/types";

// Status colors are reserved for health and always paired with an icon + label,
// so color never carries meaning alone (color-blind safe).
const STATUS: Record<HealthStatus, { color: string; icon: string; label: string }> = {
  healthy: { color: "#0aac23", icon: "●", label: "Healthy" },
  degraded: { color: "#fbb315", icon: "▲", label: "Degraded" },
  down: { color: "#dc3c3d", icon: "■", label: "Down" },
};

export function StatusBadge({ status }: { status: HealthStatus | "unknown" }) {
  const s = status === "unknown" ? { color: "#8a8a8a", icon: "?", label: "Unknown" } : STATUS[status];
  return (
    <span className="inline-flex shrink-0 items-center gap-1.5 text-xs font-medium text-neutral-200">
      <span style={{ color: s.color }} aria-hidden>{s.icon}</span>
      {s.label}
    </span>
  );
}

/** Single-series sparkline of error rate with a hover crosshair + tooltip. */
function Sparkline({ points }: { points: ServiceInfo["history"] }) {
  const [hover, setHover] = useState<number | null>(null);
  if (points.length < 2) return <div className="h-14" />;
  const W = 240, H = 56, PAD = 4;
  const values = points.map((p) => p.error_rate * 100);
  const max = Math.max(5, ...values); // floor of 5% so healthy noise stays flat
  const x = (i: number) => (i / (points.length - 1)) * W;
  const y = (v: number) => H - PAD - (v / max) * (H - 2 * PAD);
  const d = values.map((v, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(" ");

  return (
    <div className="relative">
      <svg
        viewBox={`0 0 ${W} ${H}`}
        className="h-14 w-full overflow-visible"
        role="img"
        aria-label={`Error rate over the last ${points.length} minutes, latest ${values.at(-1)?.toFixed(1)}%`}
        onMouseMove={(e) => {
          const r = e.currentTarget.getBoundingClientRect();
          setHover(Math.round(((e.clientX - r.left) / r.width) * (points.length - 1)));
        }}
        onMouseLeave={() => setHover(null)}
      >
        <line x1={0} x2={W} y1={H - PAD} y2={H - PAD} stroke="#383838" strokeWidth={1} />
        <path d={d} fill="none" stroke="#338ced" strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" />
        {hover !== null && (
          <>
            <line x1={x(hover)} x2={x(hover)} y1={0} y2={H} stroke="#6b6b6b" strokeWidth={1} />
            <circle cx={x(hover)} cy={y(values[hover])} r={4} fill="#338ced" stroke="#191919" strokeWidth={2} />
          </>
        )}
      </svg>
      {hover !== null && (
        <div className="pointer-events-none absolute -top-7 rounded bg-neutral-800 px-2 py-0.5 text-[11px] text-neutral-100 shadow"
             style={{ left: `${(hover / (points.length - 1)) * 100}%`, transform: "translateX(-50%)" }}>
          {points[hover].t} UTC · {values[hover].toFixed(1)}% errors
        </div>
      )}
    </div>
  );
}

export function ServiceCard({ svc }: { svc: ServiceInfo }) {
  const m = svc.live_metrics;
  return (
    <div className="@container rounded-lg border border-neutral-800 bg-[#191919] p-4">
      <div className="flex items-start justify-between gap-2">
        <div>
          <h3 className="font-mono text-sm font-semibold text-neutral-100">{svc.name}</h3>
          <p className="text-xs text-neutral-400">{svc.description}</p>
        </div>
        <StatusBadge status={svc.status} />
      </div>
      <dl className="mt-3 grid grid-cols-2 gap-2 text-xs @[13rem]:grid-cols-4">
        <Metric label="errors" value={`${(m.error_rate * 100).toFixed(1)}%`} />
        <Metric label="p95" value={`${Math.round(m.p95_latency_ms)}ms`} />
        <Metric label="cpu" value={`${Math.round(m.cpu_pct)}%`} />
        <Metric label="version" value={`v${svc.version}`} />
      </dl>
      <div className="mt-3">
        <p className="mb-1 text-[11px] text-neutral-500">Error rate · last 30 min</p>
        <Sparkline points={svc.history} />
      </div>
      <p className="mt-2 text-[11px] text-neutral-500">
        {svc.replicas} replicas{svc.depends_on.length > 0 && ` · calls ${svc.depends_on.join(", ")}`}
      </p>
    </div>
  );
}

function Metric({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <dt className="text-neutral-500">{label}</dt>
      <dd className="font-mono text-neutral-100">{value}</dd>
    </div>
  );
}

export function ChaosPanel({ scenarios, busy, onInject, onReset }: {
  scenarios: Scenario[]; busy: boolean; onInject: (id: string) => void; onReset: () => void;
}) {
  return (
    <section className="rounded-lg border border-neutral-800 bg-[#191919] p-4">
      <div className="flex items-center justify-between">
        <h2 className="text-sm font-semibold text-neutral-100">Break something</h2>
        <button onClick={onReset} disabled={busy}
                className="text-xs text-neutral-400 underline-offset-2 hover:text-neutral-100 hover:underline disabled:opacity-50">
          Reset world
        </button>
      </div>
      <p className="mt-1 text-xs text-neutral-400">Inject a production failure, then let the agent find it.</p>
      <div className="mt-3 space-y-2">
        {scenarios.map((s) => (
          <button key={s.id} onClick={() => onInject(s.id)} disabled={busy || s.active}
                  className="w-full rounded-md border border-neutral-700 px-3 py-2 text-left hover:border-neutral-500 disabled:cursor-not-allowed disabled:opacity-50">
            <span className="block font-mono text-xs text-neutral-100">
              {s.id} <span className="text-neutral-500">→ {s.service}</span>
              {s.active && <span className="ml-2 text-[#fbb315]">active</span>}
            </span>
            <span className="block text-[11px] text-neutral-400">{s.title}</span>
          </button>
        ))}
      </div>
    </section>
  );
}

export function AlertList({ alerts, selectedId, busy, onInvestigate }: {
  alerts: AlertInfo[]; selectedId: number | null; busy: boolean; onInvestigate: (id: number, note?: string) => void;
}) {
  const [note, setNote] = useState("");
  const firing = alerts.some((a) => a.status === "firing");
  return (
    <section className="rounded-lg border border-neutral-800 bg-[#191919] p-4">
      <h2 className="text-sm font-semibold text-neutral-100">Alerts</h2>
      {alerts.length === 0 && <p className="mt-2 text-xs text-neutral-500">No alerts. All quiet.</p>}
      {firing && (
        // Free text from a user is untrusted input: the backend screens it (length +
        // prompt-injection patterns) before it reaches the LLM.
        <textarea value={note} onChange={(e) => setNote(e.target.value)} maxLength={500} rows={2}
                  aria-label="Optional context for the agent"
                  placeholder="Optional context for the agent, e.g. 'a marketing campaign started at 10:00'"
                  className="mt-2 w-full resize-none rounded border border-neutral-700 bg-neutral-950 px-2 py-1 text-xs text-neutral-100" />
      )}
      <ul className="mt-2 space-y-2">
        {alerts.map((a) => (
          <li key={a.id} className={`rounded-md border px-3 py-2 ${a.id === selectedId ? "border-[#338ced]" : "border-neutral-800"}`}>
            <div className="flex items-center justify-between gap-2">
              <span className="text-xs text-neutral-100">
                <span className="font-mono text-neutral-500">#{a.id}</span> {a.title}
              </span>
              {a.status === "firing" ? (
                <span className="shrink-0 text-[11px] text-neutral-200"><span className="text-[#dc3c3d]" aria-hidden>■ </span>{a.severity}</span>
              ) : (
                <span className="shrink-0 text-[11px] text-neutral-400"><span className="text-[#0aac23]" aria-hidden>● </span>resolved</span>
              )}
            </div>
            {a.status === "firing" && (
              <button onClick={() => onInvestigate(a.id, note)} disabled={busy}
                      className="mt-2 rounded bg-[#338ced] px-2.5 py-1 text-xs font-medium text-white hover:bg-[#257de0] disabled:opacity-50">
                Investigate with agent
              </button>
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}
