// The CONTRACT between frontend and backend.
// These types mirror the JSON the FastAPI backend sends (backend/app/ops_tools.py,
// backend/app/agent/schemas.py, and the events in backend/app/agent/graph.py).
// If you change a field on one side, change it here too.

export type HealthStatus = "healthy" | "degraded" | "down";

export interface LiveMetrics {
  error_rate: number;
  p95_latency_ms: number;
  cpu_pct: number;
  requests_per_min: number;
  db_pool_in_use: number;
}

export interface ServiceInfo {
  name: string;
  description: string;
  version: string;
  replicas: number;
  depends_on: string[];
  status: HealthStatus;
  live_metrics: LiveMetrics;
  history: { t: string; error_rate: number; p95_latency_ms: number }[];
}

export interface AlertInfo {
  id: number;
  service: string;
  title: string;
  severity: string;
  status: "firing" | "resolved";
  fired_at: string;
}

export interface Scenario {
  id: string;
  service: string;
  title: string;
  description: string;
  active: boolean;
}

export interface Dashboard {
  services: ServiceInfo[];
  alerts: AlertInfo[];
  scenarios: Scenario[];
}

// ---- Structured LLM outputs (Pydantic models on the backend) -------------
export interface RemediationPlan {
  action: "rollback_deploy" | "restart_service" | "scale_service";
  service: string;
  target_version: string | null;
  replicas: number | null;
  rationale: string;
  risk: string;
}

export interface Diagnosis {
  summary: string;
  root_cause: string;
  root_cause_service: string;
  affected_services: string[];
  evidence: string[];
  confidence: "low" | "medium" | "high";
  confidence_rationale?: string;
  remediation: RemediationPlan | null;
}

// Narrative fields come from the LLM; the rest are computed by backend code.
export interface IncidentReport {
  title: string;
  severity: string;
  summary: string;
  timeline: { time: string; event: string }[];
  remaining_risks: string[];
  follow_ups: string[];
  status: "resolved" | "mitigated" | "unresolved";
  root_cause: string;
  root_cause_service: string;
  affected_services: string[];
  evidence: string[];
  confidence: string;
  proposed_action: string;
  human_decision: string;
  remediation_taken: string;
  recovery_status: Record<string, HealthStatus | "unknown">;
}

export interface IncidentRecord {
  id: number;
  alert_id: number;
  service: string;
  title: string;
  status: IncidentReport["status"];
  root_cause: string;
  created_at: string;
  report: IncidentReport;
}

// ---- Server-Sent Events from the agent --------------------------------------
export type AgentEvent =
  | { type: "run_started"; thread_id: string }
  | { type: "step"; node: string; step?: number; max_steps?: number }
  | { type: "thought"; text: string }
  | { type: "llm_call"; node: string; latency_ms: number; usage?: { input_tokens?: number; output_tokens?: number } }
  | { type: "tool_call"; id: string; name: string; args: Record<string, unknown> }
  | { type: "tool_result"; id: string; name: string; ok: boolean; duration_ms: number; output: string }
  | { type: "step_limit_reached"; max_steps: number }
  | { type: "plan_rejected"; reason: string; plan: RemediationPlan }
  | { type: "diagnosis"; diagnosis: Diagnosis }
  | { type: "approval_required"; plan: RemediationPlan; summary: string; expires_at?: string }
  | {
      type: "remediation_result";
      ok: boolean;
      executed: boolean; // false = blocked by the last safety check (stale/expired)
      blocked_reason: string | null;
      result: Record<string, unknown>;
      health_after: { status: HealthStatus | "unknown" };
    }
  | { type: "report"; report: IncidentReport }
  | { type: "error"; message: string; retryable: boolean }
  | { type: "done"; status: "awaiting_approval" | "completed" };
