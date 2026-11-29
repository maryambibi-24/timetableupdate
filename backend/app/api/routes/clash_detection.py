
"""HTTP API for cross-timetable clash detection."""

from fastapi import APIRouter, Depends, Request
from beanie import PydanticObjectId

from app.core.exceptions import GenerationServiceError
from app.schemas.clash_detection import (
    ClashDetectionRequest,
    ClashDetectionResponse,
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
