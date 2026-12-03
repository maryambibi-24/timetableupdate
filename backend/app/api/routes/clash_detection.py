
"""HTTP API for cross-timetable clash detection."""

from fastapi import APIRouter, Depends, Request
from beanie import PydanticObjectId

from app.core.exceptions import GenerationServiceError
from app.schemas.clash_detection import (
    ClashConflictEntryResponse,
    ClashConflictResponse,
    ClashDetectionReportResponse,
    ClashDetectionRequest,
    ClashDetectionResponse,
    ClashParticipantResponse,
)
from app.services.clash_detection.session import (
    ClashDetectionSessionService,
)

router = APIRouter(
    prefix="/clash-detection",
    tags=["clash-detection"],
)


def get_clash_detection_service(
    request: Request,
) -> ClashDetectionSessionService:
    service = getattr(
        request.app.state,
        "clash_detection_service",
        None,
    )

    if service is None:
        raise GenerationServiceError(
            503,
            "The clash detection service is unavailable.",
        )

    return service


@router.post(
    "/sessions",
    response_model=ClashDetectionResponse,
    summary="Detect clashes across timetable versions",
    description=(
        "Creates a read-only clash detection session across selected "
        "timetable versions. It does not modify timetable entries."
    ),
)
async def create_clash_detection_session(
    payload: ClashDetectionRequest,
    service: ClashDetectionSessionService = Depends(
        get_clash_detection_service
    ),
) -> ClashDetectionResponse:

    try:
        version_ids = [
            PydanticObjectId(version_id)
            for version_id in payload.version_ids
        ]
    except Exception:
        raise GenerationServiceError(
            422,
            "One or more timetable version IDs are invalid.",
        )

    session = await service.create_session(
        version_ids=version_ids,
        name=payload.name,
    )

    return ClashDetectionResponse(
        session_id=str(session.id),
        name=session.name,
        status=session.status.value,
        created_at=session.created_at,
    )


@router.get(
    "/sessions/{session_id}",
    response_model=ClashDetectionReportResponse,
    summary="Retrieve a clash detection report",
)
async def get_clash_detection_report(
    session_id: PydanticObjectId,
    service: ClashDetectionSessionService = Depends(
        get_clash_detection_service
    ),
) -> ClashDetectionReportResponse:
    try:
        session, participants, conflicts, entries_by_conflict = (
            await service.get_report(session_id)
        )
    except ValueError as exc:
        raise GenerationServiceError(404, str(exc)) from exc

    return ClashDetectionReportResponse(
        session_id=str(session.id),
        name=session.name,
        status=session.status.value,
        created_at=session.created_at,
        participants=[
            ClashParticipantResponse(
                timetable_id=str(participant.timetable_id),
                baseline_version_id=str(participant.baseline_version_id),
                academic_term_id=str(participant.academic_term_id),
                inclusion_type=participant.inclusion_type.value,
                modifiable=participant.modifiable,
            )
            for participant in participants
        ],
        conflicts=[
            ClashConflictResponse(
                conflict_id=str(conflict.id),
                conflict_key=conflict.conflict_key,
                conflict_type=conflict.conflict_type.value,
                resource_type=conflict.resource_type,
                resource_id=str(conflict.resource_id),
                status=conflict.status.value,
                day_of_week=(
                    conflict.day_of_week.value
                    if conflict.day_of_week is not None
                    else None
                ),
                start_minute=conflict.start_minute,
                end_minute=conflict.end_minute,
                severity=conflict.severity,
                description=conflict.description,
                entries=[
                    ClashConflictEntryResponse(
                        timetable_id=str(link.timetable_id),
                        version_id=str(link.version_id),
                        entry_id=str(link.entry_id),
                    )
                    for link in entries_by_conflict.get(conflict.id, [])
                ],
            )
            for conflict in conflicts
        ],
    )
