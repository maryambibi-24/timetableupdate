"""HTTP API for timetable version history."""

from fastapi import APIRouter, Depends, Request
from beanie import PydanticObjectId

from app.core.exceptions import GenerationServiceError
from app.schemas.history import (
    HistoryEntryResponse,
    ProvenanceResponse,
    RestoreVersionResponse,
    TimetableVersionResponse,
    VersionChangeResponse,
    VersionComparisonResponse,
)
from app.services.history import TimetableHistoryService


router = APIRouter(prefix="/timetables", tags=["timetable-history"])


def get_history_service(request: Request) -> TimetableHistoryService:
    service = getattr(request.app.state, "timetable_history_service", None)
    if service is None:
        raise GenerationServiceError(503, "The timetable history service is unavailable.")
    return service


def _entry_response(entry):
    return HistoryEntryResponse(
        entry_key=str(entry.entry_key),
        course_offering_id=str(entry.course_offering_id),
        section_id=str(entry.section_id),
        component_code=entry.component_code,
        semester_number=entry.semester_number,
        meeting_index=entry.meeting_index,
        day_of_week=entry.day_of_week.value,
        start_minute=entry.start_minute,
        end_minute=entry.end_minute,
        faculty_ids=[str(item) for item in entry.faculty_ids],
        room_id=str(entry.room_id) if entry.room_id is not None else None,
        other_resource_ids=[str(item) for item in entry.other_resource_ids],
    )


def _version_response(version, entries):
    return TimetableVersionResponse(
        timetable_id=str(version.timetable_id),
        version_id=str(version.id),
        version_number=version.version_number,
        change_type=version.change_type.value,
        created_at=version.created_at,
        created_by=version.created_by.model_dump(mode="json"),
        entry_count=version.entry_count,
        snapshot_hash=version.snapshot_hash,
        parent_version_id=(
            str(version.parent_version_id)
            if version.parent_version_id is not None
            else None
        ),
        source_version_id=(
            str(version.source_version_id)
            if version.source_version_id is not None
            else None
        ),
        restored_from_version_number=version.restored_from_version_number,
        generation_run_id=(
            str(version.generation_run_id)
            if version.generation_run_id is not None
            else None
        ),
        import_id=str(version.import_id) if version.import_id is not None else None,
        resolution_plan_id=(
            str(version.resolution_plan_id)
            if version.resolution_plan_id is not None
            else None
        ),
        entries=[_entry_response(entry) for entry in entries],
    )


@router.get(
    "/{timetable_id}/versions",
    response_model=list[TimetableVersionResponse],
    summary="List timetable versions",
)
async def list_timetable_versions(
    timetable_id: PydanticObjectId,
    service: TimetableHistoryService = Depends(get_history_service),
):
    try:
        records = await service.list_versions(timetable_id)
    except GenerationServiceError:
        raise
    return [_version_response(version, entries) for version, entries in records]


@router.get(
    "/{timetable_id}/versions/{version_id}",
    response_model=TimetableVersionResponse,
    summary="Retrieve a timetable version",
)
async def get_timetable_version(
    timetable_id: PydanticObjectId,
    version_id: PydanticObjectId,
    service: TimetableHistoryService = Depends(get_history_service),
):
    version, entries = await service.get_version(timetable_id, version_id)
    return _version_response(version, entries)


@router.get(
    "/{timetable_id}/versions/{from_version_id}/compare/{to_version_id}",
    response_model=VersionComparisonResponse,
    summary="Compare two timetable versions",
)
async def compare_timetable_versions(
    timetable_id: PydanticObjectId,
    from_version_id: PydanticObjectId,
    to_version_id: PydanticObjectId,
    service: TimetableHistoryService = Depends(get_history_service),
):
    added, removed, modified = await service.compare_versions(
        timetable_id,
        from_version_id,
        to_version_id,
    )
    policy_added, policy_removed, policy_modified = (
        await service.compare_policy_snapshots(
            from_version_id,
            to_version_id,
        )
    )

    def convert(change):
        return VersionChangeResponse(
            change_type=change.change_type,
            entry_key=change.entry_key,
            from_entry=(
                _entry_response(change.from_entry)
                if change.from_entry is not None
                else None
            ),
            to_entry=(
                _entry_response(change.to_entry)
                if change.to_entry is not None
                else None
            ),
            changed_fields=list(change.changed_fields),
        )

    return VersionComparisonResponse(
        timetable_id=str(timetable_id),
        from_version_id=str(from_version_id),
        to_version_id=str(to_version_id),
        added=[convert(change) for change in added],
        removed=[convert(change) for change in removed],
        modified=[convert(change) for change in modified],
        policy_added=policy_added,
        policy_removed=policy_removed,
        policy_modified=policy_modified,
    )


@router.get(
    "/{timetable_id}/versions/{version_id}/provenance",
    response_model=ProvenanceResponse,
    summary="Retrieve timetable version provenance",
)
async def get_timetable_provenance(
    timetable_id: PydanticObjectId,
    version_id: PydanticObjectId,
    service: TimetableHistoryService = Depends(get_history_service),
):
    version, events = await service.get_provenance(timetable_id, version_id)
    return ProvenanceResponse(
        timetable_id=str(timetable_id),
        version_id=str(version.id),
        version_number=version.version_number,
        change_type=version.change_type.value,
        parent_version_id=(
            str(version.parent_version_id)
            if version.parent_version_id is not None
            else None
        ),
        source_version_id=(
            str(version.source_version_id)
            if version.source_version_id is not None
            else None
        ),
        restored_from_version_number=version.restored_from_version_number,
        generation_run_id=(
            str(version.generation_run_id)
            if version.generation_run_id is not None
            else None
        ),
        import_id=str(version.import_id) if version.import_id is not None else None,
        resolution_plan_id=(
            str(version.resolution_plan_id)
            if version.resolution_plan_id is not None
            else None
        ),
        edit_session_id=(
            str(version.edit_session_id)
            if version.edit_session_id is not None
            else None
        ),
        validation_run_id=(
            str(version.validation_run_id)
            if version.validation_run_id is not None
            else None
        ),
        audit_events=[
            {
                "event_type": event.event_type.value,
                "occurred_at": event.occurred_at,
                "operation_id": event.operation_id,
                "previous_version_id": (
                    str(event.previous_version_id)
                    if event.previous_version_id is not None
                    else None
                ),
                "new_version_id": (
                    str(event.new_version_id)
                    if event.new_version_id is not None
                    else None
                ),
                "source_version_id": (
                    str(event.source_version_id)
                    if event.source_version_id is not None
                    else None
                ),
                "summary": event.summary,
                "change_digest": event.change_digest,
            }
            for event in events
        ],
    )


@router.post(
    "/{timetable_id}/versions/{source_version_id}/restore",
    response_model=RestoreVersionResponse,
    summary="Restore a previous timetable version",
)
async def restore_timetable_version(
    timetable_id: PydanticObjectId,
    source_version_id: PydanticObjectId,
    service: TimetableHistoryService = Depends(get_history_service),
):
    timetable, version, status = await service.restore_version(
        timetable_id,
        source_version_id,
    )
    source = await service.get_version(timetable_id, source_version_id)
    source_version = source[0]
    return RestoreVersionResponse(
        timetable_id=str(timetable.id),
        source_version_id=str(source_version.id),
        source_version_number=source_version.version_number,
        restored_version_id=str(version.id),
        restored_version_number=version.version_number,
        status=status.value,
    )
