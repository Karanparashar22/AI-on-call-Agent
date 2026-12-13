# Frontend: AI On-Call Agent

Next.js 16 (App Router) + React 19 + TypeScript + Tailwind 4. See the [root README](../README.md) for the full project.

```bash
cp .env.example .env.local   # NEXT_PUBLIC_API_URL=http://localhost:8000
npm install
npm run dev                  # http://localhost:3000
npm test                     # Vitest unit tests (SSE parsing, stream outcome)
npm run lint && npx tsc --noEmit && npm run build
```

| Path | Purpose |
|---|---|
| `src/app/page.tsx` | The single page: polls the dashboard, wires components to the hook |
| `src/hooks/useInvestigation.ts` | Investigation state machine (idle → running → awaiting_approval → …) |
| `src/lib/api.ts` | REST calls + `postSSE()` (fetch + stream reader, supports POST and Stop) |
| `src/lib/sse.ts` | Pure stream helpers: `parseSSE`, `mergeEvent`, `outcomeOf` (unit-tested) |
| `src/lib/types.ts` | The API contract (mirrors the backend's JSON and SSE events) |
| `src/components/InvestigationPanel.tsx` | Live timeline: tool cards, diagnosis, approval, result, report |
| `src/components/dashboard.tsx` | Service cards + sparkline, chaos panel, alerts (+ note for the agent) |
| `src/components/IncidentHistory.tsx` | Past incident reports |
