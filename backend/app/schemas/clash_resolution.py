
"""Request and response schemas for clash resolution suggestions."""

from beanie import PydanticObjectId
from pydantic import BaseModel, ConfigDict, Field


class ClashResolutionSchema(BaseModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True)


class ClashResolutionRequest(ClashResolutionSchema):
    timetable_id: PydanticObjectId
    max_suggestions: int = Field(default=5, ge=1, le=20)


class ClashResolutionSuggestionResponse(ClashResolutionSchema):
    session_id: PydanticObjectId
    timetable_id: PydanticObjectId
    suggestions_created: int = Field(ge=0)


class ClashResolutionOptionChangeResponse(ClashResolutionSchema):
    change_id: PydanticObjectId
    source_entry_id: PydanticObjectId
    operation: str
    new_day_of_week: str | None
    new_start_minute: int | None
    new_end_minute: int | None
    new_room_id: PydanticObjectId | None


class ClashResolutionOptionResponse(ClashResolutionSchema):
    option_id: PydanticObjectId
    timetable_id: PydanticObjectId
    baseline_version_id: PydanticObjectId
    option_number: int
    status: str
    explanation: str | None
    conflict_ids: list[PydanticObjectId]
    changes: list[ClashResolutionOptionChangeResponse]


class ClashResolutionOptionSelectionRequest(ClashResolutionSchema):
    pass


class ClashResolutionApplicationResponse(ClashResolutionSchema):
    session_id: PydanticObjectId
    timetable_id: PydanticObjectId
    option_id: PydanticObjectId
    plan_id: PydanticObjectId
    timetable_version_id: PydanticObjectId
    timetable_version_number: int
    status: str
