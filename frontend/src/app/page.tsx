"use client";

// The single page of the app: dashboard on the left, agent on the right.
//
// Data flow:
//   - Dashboard data: polled from GET /api/dashboard every 4 seconds.
//   - Agent: streamed over SSE by the useInvestigation hook.

import { useCallback, useEffect, useState } from "react";
import { AlertList, ChaosPanel, ServiceCard } from "@/components/dashboard";
import { IncidentHistory } from "@/components/IncidentHistory";
import { InvestigationPanel } from "@/components/InvestigationPanel";
import { useInvestigation } from "@/hooks/useInvestigation";
import { api, API_URL } from "@/lib/api";
import type { Dashboard, IncidentRecord } from "@/lib/types";

const POLL_MS = 4000;

export default function Home() {
  const [data, setData] = useState<Dashboard | null>(null);
  const [incidents, setIncidents] = useState<IncidentRecord[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const inv = useInvestigation();

  const refresh = useCallback(async () => {
    // Two independent requests, run in parallel. Each updates the screen as soon as it
    // lands, so the service cards never wait for the incident list (or the other way round).
    const dash = api.dashboard().then((d) => {
      setData(d);
      setLoadError(null);
    });
    const inc = api.incidents().then((r) => setIncidents(r.incidents));
    const [dashResult] = await Promise.allSettled([dash, inc]);
    if (dashResult.status === "rejected") {
      const e = dashResult.reason;
      setLoadError(e instanceof Error ? e.message : "Backend unreachable");
    }
  }, []);

  // Free hosts put an idle backend to sleep; the first request then takes up to a minute.
  // Say so after a few seconds instead of showing a silent skeleton.
  const [slow, setSlow] = useState(false);
  useEffect(() => {
    if (data) return;
    const id = setTimeout(() => setSlow(true), 4000);
    return () => clearTimeout(id);
  }, [data]);

  useEffect(() => {
    // Load once immediately, then poll. The cleanup stops polling when the page unmounts.
    const first = setTimeout(refresh, 0);
    const id = setInterval(refresh, POLL_MS);
    return () => {
      clearTimeout(first);
      clearInterval(id);
    };
  }, [refresh]);

  // After the user decides on a fix (e.g. a rollback ran), refresh as soon as the stream
  // ends instead of waiting for the next poll. decide() resolves when the stream closes.
  const decideAndRefresh = (approved: boolean, comment?: string) =>
    inv.decide(approved, comment)?.then(refresh);

  const act = async (fn: () => Promise<unknown>) => {
    setBusy(true);
    setActionError(null);
    try {
      await fn();
      await refresh();
    } catch (e) {
      setActionError(e instanceof Error ? e.message : "Action failed");
    } finally {
      setBusy(false);
    }
  };

  const agentBusy = inv.phase === "running" || inv.phase === "awaiting_approval";

  return (
    <main className="mx-auto flex min-h-screen max-w-7xl flex-col gap-4 p-4 md:p-6">
      <header>
        <h1 className="text-lg font-semibold text-neutral-100">AI On-Call Agent</h1>
        <p className="text-sm text-neutral-400">
          Investigates production incidents across logs, metrics and deploys, then proposes a fix that runs only after
          you approve it.
        </p>
      </header>

      {!data && !loadError && slow && (
        <p className="text-sm text-neutral-400" role="status">
          Waking up the backend. On a free host the first load can take up to a minute…
        </p>
      )}

      {loadError && (
        <div className="rounded-md border border-neutral-700 bg-[#191919] px-4 py-3 text-sm text-neutral-200">
          <span className="text-[#dc3c3d]" aria-hidden>■ </span>
          Can&apos;t reach the backend at <code className="font-mono">{API_URL}</code> ({loadError}). If it&apos;s on a
          free host it may be waking up; this can take up to a minute.{" "}
          <button onClick={refresh} className="ml-1 rounded bg-neutral-700 px-2 py-0.5 text-neutral-100">Retry now</button>
        </div>
      )}

      {!data && !loadError && <DashboardSkeleton />}

      {data && (
        <div className="grid flex-1 gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.1fr)]">
          <div className="space-y-4">
            <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
              {data.services.map((s) => <ServiceCard key={s.name} svc={s} />)}
            </div>
            {actionError && <p className="text-xs text-[#f18a59]">{actionError}</p>}
            <div className="grid gap-4 sm:grid-cols-2">
              <ChaosPanel scenarios={data.scenarios} busy={busy || agentBusy}
                          onInject={(id) => act(() => api.inject(id))} onReset={() => act(api.reset)} />
              <AlertList alerts={data.alerts} selectedId={inv.alertId} busy={agentBusy}
                         onInvestigate={(id, note) => inv.start(id, note)} />
            </div>
            <IncidentHistory incidents={incidents} />
          </div>
          <div className="min-h-[500px] lg:h-[calc(100vh-7rem)]">
            <InvestigationPanel phase={inv.phase} events={inv.events} error={inv.error} alertId={inv.alertId}
                                onStop={inv.stop} onRetry={inv.retry} onDecide={decideAndRefresh} />
          </div>
        </div>
      )}
    </main>
  );
}

/** Placeholder with the same shape as the real dashboard, shown until the first response. */
function DashboardSkeleton() {
  const block = "animate-pulse rounded-lg border border-neutral-800 bg-[#191919]";
  return (
    <div className="grid flex-1 gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.1fr)]" aria-busy="true" aria-label="Loading services">
      <div className="space-y-4">
        <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
          {[0, 1, 2].map((i) => <div key={i} className={`${block} h-56`} />)}
        </div>
        <div className="grid gap-4 sm:grid-cols-2">
          <div className={`${block} h-64`} />
          <div className={`${block} h-64`} />
        </div>
        <div className={`${block} h-24`} />
      </div>
      <div className={`${block} min-h-[500px] lg:h-[calc(100vh-7rem)]`} />
    </div>
  );
}
