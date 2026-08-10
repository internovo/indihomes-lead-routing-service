"""Pydantic models for POST /api/v1/leads/save-and-route.

Field names match the canonical contract in section 5 of
Indihomes_WATI_Salesperson_Routing_Implementation_Plan.docx exactly, so
both chatbot backends can send the same body shape they already build.
"""
from typing import Optional

from pydantic import BaseModel, Field, field_validator


class SaveAndRouteRequest(BaseModel):
    source: str  # "direct_website" | "meta_ads" | any future source
    phone: str
    name: Optional[str] = ""
    location: Optional[str] = ""
    budget: Optional[str] = ""
    configuration: Optional[str] = ""
    possession_pref: Optional[str] = ""
    purpose: Optional[str] = ""
    amenities: Optional[str] = ""

    # Canonical field is project_codes (array). project_code (singular)
    # is also accepted for convenience - a caller that only has one
    # value shouldn't have to remember to wrap it in a list.
    project_codes: list[str] = Field(default_factory=list)
    project_code: Optional[str] = None

    recommendations: Optional[str] = ""
    outcome: Optional[str] = "details_shared"
    source_lead_id: Optional[str] = None

    model_config = {"extra": "ignore"}

    @field_validator("project_codes", mode="before")
    @classmethod
    def _coerce_codes(cls, v):
        if v is None:
            return []
        if isinstance(v, str):
            return [v] if v.strip() else []
        return v

    def all_project_codes(self) -> list[str]:
        """Merges project_codes and the singular project_code, dedupes
        while preserving first-seen order, drops blanks. This is the
        list every downstream step (resolver, notification loop) should
        actually iterate."""
        codes = list(self.project_codes or [])
        if self.project_code and self.project_code.strip():
            codes.append(self.project_code.strip())
        seen = set()
        ordered = []
        for c in codes:
            c = (c or "").strip()
            if c and c not in seen:
                seen.add(c)
                ordered.append(c)
        return ordered


class NotificationResult(BaseModel):
    project_code: str
    property_name: str = ""
    sales_person: str = ""
    sales_person_number: str = ""
    status: str  # "sent" | "failed" | "not_found" | "needs_assignment" | "skipped_duplicate"
    wati_message_id: Optional[str] = None
    error: Optional[str] = None


class SaveAndRouteResponse(BaseModel):
    success: bool
    lead_id: str
    notifications: list[NotificationResult] = Field(default_factory=list)
