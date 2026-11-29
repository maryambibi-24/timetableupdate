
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
