"""Structured-output schemas.

When we call `llm.with_structured_output(Diagnosis)`, LangChain sends this schema
to the model (as a tool/JSON schema) and parses the reply back into a validated
`Diagnosis` object. If the model returns something that doesn't fit (missing field,
wrong type, failed validator), we get an exception instead of silently bad data.

The `description=` texts are read by the LLM - they are part of the prompt.
"""

from typing import Literal

from pydantic import BaseModel, Field, model_validator


class RemediationPlan(BaseModel):
    action: Literal["rollback_deploy", "restart_service", "scale_service"] = Field(
        description="rollback_deploy: bad deploy/config change. restart_service: stuck process, leaked "
                    "connections, runaway job. scale_service: load/CPU saturation from more traffic.")
    service: str = Field(description="Service to act on (must be the service that is the root cause).")
    target_version: str | None = Field(None, description="Only for rollback_deploy: the last known-good version.")
    replicas: int | None = Field(None, ge=1, le=10, description="Only for scale_service: new replica count (1-10).")
    rationale: str = Field(description="Why this action fixes the root cause, citing evidence.")
    risk: str = Field(description="What could go wrong when doing this.")

    @model_validator(mode="after")
    def check_params(self):
        if self.action == "rollback_deploy" and not self.target_version:
            raise ValueError("rollback_deploy requires target_version")
        if self.action == "scale_service" and not self.replicas:
            raise ValueError("scale_service requires replicas")
        return self


class Diagnosis(BaseModel):
    summary: str = Field(description="One or two sentences: what is happening and the impact.")
    root_cause: str = Field(description="The underlying cause, not just the symptom.")
    root_cause_service: str = Field(description="The service where the problem originates.")
    affected_services: list[str] = Field(description="All services showing symptoms.")
    evidence: list[str] = Field(description="3-6 concrete facts copied from tool results, each naming its source "
                                            "tool (times, numbers, log lines, versions).",
                                min_length=1, max_length=8)
    confidence: Literal["low", "medium", "high"]
    confidence_rationale: str = Field(
        "", description="One sentence: why this confidence level (what is proven, what is still uncertain).")
    remediation: RemediationPlan | None = Field(
        None, description="The single best fix. null if no safe fix is available or evidence is insufficient.")


class TimelineEvent(BaseModel):
    time: str = Field(description="HH:MM UTC, copied from the facts")
    event: str


class ReportNarrative(BaseModel):
    """The parts of the incident report an LLM is good at: wording and judgement.
    Everything factual (status, what ran, recovery) is filled in by code instead,
    so the report can never claim e.g. 'resolved' when the service is still down."""
    title: str
    severity: Literal["critical", "high", "medium", "low"]
    summary: str = Field(description="2-3 sentences: what happened, impact, and how it ended.")
    timeline: list[TimelineEvent] = Field(description="Key events in order, using ONLY times present in the facts.")
    remaining_risks: list[str] = Field(description="1-3 risks that remain after this incident.")
    follow_ups: list[str] = Field(description="2-4 concrete actions to prevent recurrence.")


class IncidentReport(ReportNarrative):
    """The final report: LLM narrative + facts computed in code."""
    status: Literal["resolved", "mitigated", "unresolved"]
    root_cause: str
    root_cause_service: str
    affected_services: list[str]
    evidence: list[str]
    confidence: str
    proposed_action: str
    human_decision: str
    remediation_taken: str
    recovery_status: dict[str, str]
