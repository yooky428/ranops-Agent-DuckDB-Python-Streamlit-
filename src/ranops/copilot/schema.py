"""AgentOps Copilot 最终输出 Schema（与需求字段严格一致，禁止额外字段）。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class Fact(BaseModel):
    model_config = ConfigDict(extra="forbid")
    statement: str
    evidence_ids: list[str] = Field(default_factory=list)


class AnomalyItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    case_id: str
    cell_id: str
    start_time: str
    end_time: str
    duration_hours: int
    anomaly_hours: int
    anomaly_share: float
    peak_metric: str
    peak_value: float | None = None
    peak_abs_z: float
    peak_time: str
    metric_count: int
    impact_scope: dict[str, Any] = Field(default_factory=dict)
    evidence_ids: list[str] = Field(default_factory=list)


class Hypothesis(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rule_id: str
    cause: str
    supporting: list[str] = Field(default_factory=list)
    against: list[str] = Field(default_factory=list)
    confidence: float = Field(ge=0.0, le=1.0)


class Recommendation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: str
    validation: str
    risk: str
    requires_approval: bool = True


class CopilotResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    summary: str
    status: Literal["answered", "insufficient_evidence", "out_of_scope", "data_quality_issue"]
    scope: dict[str, Any] = Field(default_factory=dict)
    facts: list[Fact] = Field(default_factory=list)
    anomalies: list[AnomalyItem] = Field(default_factory=list)
    hypotheses: list[Hypothesis] = Field(default_factory=list)
    recommendations: list[Recommendation] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)

    def evidence_union(self) -> set[str]:
        ids: set[str] = set(self.evidence_ids)
        for f in self.facts:
            ids.update(f.evidence_ids)
        for a in self.anomalies:
            ids.update(a.evidence_ids)
        return ids
