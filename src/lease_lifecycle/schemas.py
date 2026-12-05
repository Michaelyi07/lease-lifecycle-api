"""Pydantic request/response schemas."""
from __future__ import annotations

import uuid
from datetime import date
from typing import Optional

from pydantic import BaseModel, Field


class RenewalRequest(BaseModel):
    # optional overrides; omitted => commercial terms are copied from the
    # original lease by the rule function
    monthly_rent_cents: Optional[int] = Field(default=None, ge=0)
    term_months: Optional[int] = Field(default=None, ge=1)


class RenewalResponse(BaseModel):
    original_lease_id: uuid.UUID
    new_lease_id: uuid.UUID
    start_date: date
    end_date: date
    monthly_rent_cents: int


class ChangeRequest(BaseModel):
    workstations_added: list[uuid.UUID] = Field(default_factory=list)
    workstations_removed: list[uuid.UUID] = Field(default_factory=list)


class ChangeResponse(BaseModel):
    lease_id: uuid.UUID
    change_type: str
    workstations_added: list[str]
    workstations_removed: list[str]
    workstations_before: int
    workstations_after: int
    amount_delta_cents: int


class TerminationRequest(BaseModel):
    termination_date: date
    reason: str = Field(min_length=1, max_length=2000)


class TerminationResponse(BaseModel):
    lease_id: uuid.UUID
    status: str
    termination_date: date
    days_of_use_in_termination_month: int
    workstations_release_from: date


class WorkstationStatusResponse(BaseModel):
    workstation_id: uuid.UUID
    on: date
    status: str
