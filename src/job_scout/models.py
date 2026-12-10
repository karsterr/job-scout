from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, Field


@dataclass
class JobPosting:
    source: str                 # greenhouse | lever | ashby | workable | smartrecruiters | teamtailor | recruitee | jooble | arbeitnow | remotive | remoteok | jobicy | himalayas | workingnomads | rss:<slug> | email:<provider>
    external_id: str
    company: str
    title: str
    location: str
    url: str
    description: str
    published_at: Optional[datetime] = None
    is_remote: bool = False
    visa_sponsorship: bool = False
    tags: List[str] = field(default_factory=list)
    tier: str = ""
    pre_score: int = 0
    freshness_tag: str = ""     # "<24h" | "<48h" | "<7d" | "unknown"

    @property
    def job_key(self) -> str:
        return f"{self.source}:{self.company.lower().strip()}:{self.external_id}"


class JobEvaluation(BaseModel):
    job_key: str = Field(description="Exact job_key provided in the prompt.")
    score: int = Field(ge=0, le=100, description="Overall fit score 0-100 for this junior candidate.")
    tier: str = Field(description="Katman 1 (Global/EU Remote & Visa), Katman 2 (TR Remote), Katman 3 (TR Ofis/Hibrit), or Red.")
    junior_friendly: bool = Field(description="True if realistic for 0-2 years experience / new grad.")
    visa_or_relocation_signal: str = Field(description="Short note on visa/relocation or remote-to-relocation pathway.")
    match_reason: str = Field(description="1-2 concise Turkish sentences explaining why it fits.")
    gap_or_risk: str = Field(description="1 concise Turkish sentence noting the biggest gap or risk.")
    highlight_projects: List[str] = Field(description="Top 2 candidate projects to emphasize in CV.")
    followup_draft: str = Field(description="Short 2-3 sentence English or Turkish follow-up message to hiring manager.")


class BatchEvaluationResponse(BaseModel):
    evaluations: List[JobEvaluation]
