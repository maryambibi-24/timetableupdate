
"""Schemas for timetable clash detection API."""

from datetime import datetime

from pydantic import BaseModel, Field


class ClashDetectionRequest(BaseModel):
    version_ids: list[str] = Field(min_length=1)
    name: str | None = Field(default=None, max_length=200)


class ClashDetectionResponse(BaseModel):
    session_id: str
    name: str | None
    status: str
    created_at: datetime


class ClashParticipantResponse(BaseModel):
    timetable_id: str
    baseline_version_id: str
    academic_term_id: str
    inclusion_type: str
    modifiable: bool


class ClashConflictEntryResponse(BaseModel):
    timetable_id: str
    version_id: str
    entry_id: str


class ClashConflictResponse(BaseModel):
    conflict_id: str
    conflict_key: str
    conflict_type: str
    resource_type: str
    resource_id: str
    status: str
    day_of_week: str | None
    start_minute: int | None
    end_minute: int | None
    severity: str | None
    description: str | None
    entries: list[ClashConflictEntryResponse]


class ClashDetectionReportResponse(BaseModel):
    session_id: str
    name: str | None
    status: str
    created_at: datetime
    participants: list[ClashParticipantResponse]
    conflicts: list[ClashConflictResponse]
