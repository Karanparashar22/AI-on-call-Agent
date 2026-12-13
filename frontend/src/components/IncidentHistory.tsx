"use client";

// Past incident reports, saved by the agent's report node (GET /api/incidents).

import { useState } from "react";
import type { IncidentRecord } from "@/lib/types";
import { ReportCard } from "./InvestigationPanel";

export function IncidentHistory({ incidents }: { incidents: IncidentRecord[] | null }) {
  const [openId, setOpenId] = useState<number | null>(null);
  return (
    <section className="rounded-lg border border-neutral-800 bg-[#191919] p-4">
      <h2 className="text-sm font-semibold text-neutral-100">Incident reports</h2>
      {incidents === null && <p className="mt-2 text-xs text-neutral-500">Loading…</p>}
      {incidents?.length === 0 && (
        <p className="mt-2 text-xs text-neutral-500">No reports yet. They appear here after the agent finishes an investigation.</p>
      )}
      <ul className="mt-2 space-y-2">
        {incidents?.map((i) => (
          <li key={i.id} className="rounded-md border border-neutral-800">
            <button onClick={() => setOpenId(openId === i.id ? null : i.id)} aria-expanded={openId === i.id}
                    className="flex w-full items-center justify-between gap-2 px-3 py-2 text-left">
              <span className="text-xs text-neutral-100">
                <span className="font-mono text-neutral-500">{new Date(i.created_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}</span>{" "}
                {i.title}
              </span>
              <span className="shrink-0 text-[11px] text-neutral-300">
                <span style={{ color: i.status === "resolved" ? "#0aac23" : "#dc3c3d" }} aria-hidden>{i.status === "resolved" ? "● " : "■ "}</span>
                {i.status}
              </span>
            </button>
            {openId === i.id && <div className="border-t border-neutral-800 p-2"><ReportCard r={i.report} /></div>}
          </li>
        ))}
      </ul>
    </section>
  );
}
