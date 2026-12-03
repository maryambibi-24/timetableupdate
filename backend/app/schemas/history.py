"""Schemas for timetable version history."""

from datetime import datetime
from pydantic import BaseModel, ConfigDict, Field


class HistorySchema(BaseModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True)


class HistoryEntryResponse(HistorySchema):
    entry_key: str
    course_offering_id: str
    section_id: str
    component_code: str
    semester_number: int | None = None
    meeting_index: int
    day_of_week: str
    start_minute: int
    end_minute: int
    faculty_ids: list[str]
    room_id: str | None = None
    other_resource_ids: list[str] = Field(default_factory=list)


class TimetableVersionResponse(HistorySchema):
    timetable_id: str
    version_id: str
    version_number: int
    change_type: str
    created_at: datetime
    created_by: dict[str, object]
    entry_count: int
    snapshot_hash: str
    parent_version_id: str | None = None
    source_version_id: str | None = None
    restored_from_version_number: int | None = None
    generation_run_id: str | None = None
    import_id: str | None = None
    resolution_plan_id: str | None = None
    entries: list[HistoryEntryResponse] = Field(default_factory=list)


class VersionChangeResponse(HistorySchema):
    change_type: str
    entry_key: str
    from_entry: HistoryEntryResponse | None = None
    to_entry: HistoryEntryResponse | None = None
    changed_fields: list[str] = Field(default_factory=list)


class VersionComparisonResponse(HistorySchema):
    timetable_id: str
    from_version_id: str
    to_version_id: str
    added: list[VersionChangeResponse]
    removed: list[VersionChangeResponse]
    modified: list[VersionChangeResponse]
    policy_added: list[dict[str, object]] = Field(default_factory=list)
    policy_removed: list[dict[str, object]] = Field(default_factory=list)
    policy_modified: list[dict[str, object]] = Field(default_factory=list)


class ProvenanceResponse(HistorySchema):
    timetable_id: str
    version_id: str
    version_number: int
    change_type: str
    parent_version_id: str | None = None
    source_version_id: str | None = None
    restored_from_version_number: int | None = None
    generation_run_id: str | None = None
    import_id: str | None = None
    resolution_plan_id: str | None = None
    edit_session_id: str | None = None
    validation_run_id: str | None = None
    audit_events: list[dict[str, object]]


class RestoreVersionResponse(HistorySchema):
    timetable_id: str
    source_version_id: str
    source_version_number: int
    restored_version_id: str
    restored_version_number: int
    status: str
