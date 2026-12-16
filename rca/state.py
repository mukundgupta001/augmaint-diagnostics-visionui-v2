"""Graph state and the schema the AI must return."""

from __future__ import annotations

import operator
from typing import Annotated, Any, Literal, Optional, TypedDict, Union

from pydantic import BaseModel, Field, field_validator

Badge = Literal["KB-BACKED", "CHART ONLY", "NO EVIDENCE", "NEEDS REVIEW", "FACTS ONLY"]


class CaseState(TypedDict, total=False):
    """One alarm case. Checkpointed under thread_id = 'case:<case_id>'."""

    # input
    case_id: str
    mode: Literal["grounded", "legacy"]
    request: dict                    # {inferenceid} or {alarm: {...row...}}
    triggered_by: dict               # user / batch (filled by the API layer in P2)

    # loaded facts
    alarm: dict                      # ml.mlinference row (+ machine hierarchy)
    usecase: dict                    # {code, display_name, pipeline, kb_status, routed_by}
    chart: dict                      # {found, uri, sha256, name, reason}  (bytes kept out of the checkpoint)
    kb: dict                         # model facts, checks, causes, masters section, status
    context: dict                    # cross alarms, downtime, history
    evidence: list                   # [{id, kind, text, numbers}]
    evidence_hash: str

    # decisions
    gates: dict                      # {g1_chart, g2_kb, route}
    rules: dict                      # {severity, priority_score, downtime_hours, reasons, rules_version}
    llm_raw: str
    llm: dict                        # validated LLMDiagnosis
    validation: dict                 # {ok, errors, attempts}
    attempts: int
    badge: Badge
    card: dict
    cached: bool

    errors: Annotated[list, operator.add]
    timings: Annotated[list, operator.add]


class ChartObservations(BaseModel):
    what_is_plotted: str = Field(description="Title, axes and lines/dots on the chart, in plain words")
    abnormal_part: str = Field(description="Which part of the chart is abnormal")
    when: str = Field("", description="Time span of the abnormal part as read from the chart")
    values_read: list[float] = Field(default_factory=list, description="Numbers read off the chart")
    matches_alarm_rule: Literal["yes", "no", "unclear"]


class Claim(BaseModel):
    text: str
    evidence_ids: list[str] = Field(min_length=1)


class LLMDiagnosis(BaseModel):
    chart_observations: ChartObservations
    quoted_threshold: Optional[float] = Field(None, description="The alarm limit exactly as stated in E-KB-RULE")
    cause_id: Union[int, str] = Field(description="id of the most likely KB cause; UNKNOWN only when there is no KB cause list")
    alternative_cause_ids: list[int] = Field(default_factory=list, description="up to 2 next most likely KB cause ids")
    cause_reason: str
    claims: list[Claim] = Field(min_length=1)
    recommended_steps: list[int] = Field(default_factory=list, description="KB check step numbers to do first")
    for_management_summary: str
    what_happened: str
    why_alarm_raised: str
    what_went_wrong: str
    chart_explanation: str
    what_happens_if_not_fixed: str
    cross_alarm_note: str
    failure_mode: str

    @field_validator("cause_id", mode="before")
    @classmethod
    def _norm_cause(cls, v: Any):
        if isinstance(v, str):
            s = v.strip()
            if s.upper() in ("UNKNOWN", "NONE", ""):
                return "UNKNOWN"
            if s.isdigit():
                return int(s)
        return v
