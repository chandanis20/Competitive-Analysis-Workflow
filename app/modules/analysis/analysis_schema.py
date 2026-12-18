from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, EmailStr, Field, field_validator


# The brief names "pricing, features, positioning or target customers" as example
# priorities. Those four are taken verbatim; go_to_market is added because the
# comparison table already renders that row, so omitting it would be arbitrary.
# A closed vocabulary rather than free text: these values steer the search query
# and the model prompt, and nothing a customer types should reach either as prose.
ALLOWED_PRIORITIES = ("pricing", "features", "positioning", "target_customers", "go_to_market")

MAX_PRIORITIES = 5


class CreateAnalysisRequest(BaseModel):
    company_name: str = Field(min_length=1, max_length=255)
    company_website: str | None = Field(default=None, max_length=500)
    competitor_1_name: str = Field(min_length=1, max_length=255)
    competitor_1_website: str | None = Field(default=None, max_length=500)
    competitor_2_name: str = Field(min_length=1, max_length=255)
    competitor_2_website: str | None = Field(default=None, max_length=500)
    recipient_email: EmailStr
    analysis_priorities: list[str] | None = None

    @field_validator("analysis_priorities")
    @classmethod
    def _check_priorities(cls, v: list[str] | None) -> list[str] | None:
        """Normalise and validate the focus list.

        Case and whitespace are forgiven and duplicates collapse, because those
        are typing accidents rather than requests. An unknown value is not: it
        would silently do nothing, so it is rejected with the allowed set named.
        """
        if v is None:
            return None
        cleaned: list[str] = []
        for raw in v:
            item = str(raw).strip().lower()
            if not item:
                continue
            if item not in ALLOWED_PRIORITIES:
                raise ValueError(
                    f"'{item}' is not a known priority. Allowed: {', '.join(ALLOWED_PRIORITIES)}"
                )
            if item not in cleaned:
                cleaned.append(item)
        if len(cleaned) > MAX_PRIORITIES:
            raise ValueError(f"At most {MAX_PRIORITIES} priorities may be given, got {len(cleaned)}")
        return cleaned


class ReportSummary(BaseModel):
    id: str
    email_status: str
    created_at: datetime


class AnalysisResponse(BaseModel):
    id: str
    company_name: str
    company_website: str | None
    competitor_1_name: str
    competitor_1_website: str | None
    competitor_2_name: str
    competitor_2_website: str | None
    recipient_email: str
    analysis_priorities: list[str] = Field(default_factory=list)
    status: str
    n8n_execution_id: str | None = None
    error_message: str | None
    report: ReportSummary | None
    created_at: datetime


class AnalysisListResponse(BaseModel):
    analyses: list[AnalysisResponse]
    total: int


class SourceItem(BaseModel):
    url: str
    title: str | None = None
    retrieved_at: str | None = None


class Claim(BaseModel):
    """A factual field plus how well the research actually supports it.

    'sourced' requires source_urls; 'not_found' means the research could not
    establish it, which must be stated rather than guessed or omitted.
    """

    value: str
    support: Literal["sourced", "inferred", "not_found"]
    source_urls: list[str] = Field(default_factory=list)


class CompanyComparison(BaseModel):
    name: str
    role: Literal["customer", "competitor"]
    profile: Claim
    target_customer: Claim
    key_features: list[Claim] = Field(default_factory=list)
    pricing: Claim
    positioning: Claim
    go_to_market: Claim
    # Interpretation, not fact: no source marker, because marking a judgment as
    # sourced is the dishonesty the assignment warns against.
    strengths: list[str] = Field(default_factory=list)
    weaknesses: list[str] = Field(default_factory=list)


class ReportPayload(BaseModel):
    report_json: dict
    report_html: str | None = None
    sources: list[SourceItem] | None = None


class N8nCallbackRequest(BaseModel):
    analysis_id: str
    status: Literal["completed", "failed"]
    report: ReportPayload | None = None
    error: str | None = None


class RunResponse(BaseModel):
    id: str
    status: str
    n8n_execution_id: str | None = None


class ReportResponse(BaseModel):
    id: str
    analysis_id: str
    report_json: dict
    report_html: str | None
    sources: list[dict]
    email_status: str
    email_error: str | None
    created_at: datetime


class SendReportResponse(BaseModel):
    """Delivery outcome for one report. Carries no credential of any kind."""

    analysis_id: str
    email_status: str
    sender_email: str | None = None
    recipient_email: str | None = None
    provider_message_id: str | None = None
    email_error: str | None = None
