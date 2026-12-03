
"""HTTP API for clash resolution suggestions."""

from fastapi import APIRouter, Depends, Request
from beanie import PydanticObjectId

from app.core.exceptions import GenerationServiceError
from app.models.resolution import (
    ResolutionOptionChange,
    ResolutionOptionConflict,
    ResolutionOption,
    ResolutionOptionStatus,
)
from app.schemas.clash_resolution import (
    ClashResolutionApplicationResponse,
    ClashResolutionRequest,
    ClashResolutionSuggestionResponse,
    ClashResolutionOptionChangeResponse,
    ClashResolutionOptionResponse,
)
from app.services.clash_resolution.service import (
    ClashResolutionService,
)

router = APIRouter(
    prefix="/clash-resolution",
    tags=["clash-resolution"],
)


def get_clash_resolution_service(
    request: Request,
) -> ClashResolutionService:
    service = getattr(
        request.app.state,
        "clash_resolution_service",
        None,
    )

    if service is None:
        raise GenerationServiceError(
            503,
            "The clash resolution service is unavailable.",
        )

    return service


@router.post(
    "/sessions/{session_id}/suggestions",
    response_model=ClashResolutionSuggestionResponse,
    summary="Generate clash resolution suggestions",
    description=(
        "Generates proposed class moves for one selected timetable. "
        "Suggestions are saved without modifying the original timetable."
    ),
)
async def create_clash_resolution_suggestions(
    session_id: PydanticObjectId,
    payload: ClashResolutionRequest,
    service: ClashResolutionService = Depends(
        get_clash_resolution_service
    ),
) -> ClashResolutionSuggestionResponse:

    try:
        suggestions_created = await service.create_suggestions(
            session_id=session_id,
            timetable_id=payload.timetable_id,
            max_suggestions=payload.max_suggestions,
        )
    except ValueError as exc:
        raise GenerationServiceError(422, str(exc)) from exc

    return ClashResolutionSuggestionResponse(
        session_id=session_id,
        timetable_id=payload.timetable_id,
        suggestions_created=suggestions_created,
    )


@router.get(
    "/sessions/{session_id}/options",
    response_model=list[ClashResolutionOptionResponse],
    summary="List clash resolution options",
)
async def list_clash_resolution_options(
    session_id: PydanticObjectId,
    timetable_id: PydanticObjectId,
    service: ClashResolutionService = Depends(
        get_clash_resolution_service
    ),
) -> list[ClashResolutionOptionResponse]:
    try:
        options = await service.list_options(session_id, timetable_id)
    except ValueError as exc:
        raise GenerationServiceError(404, str(exc)) from exc

    return [
        ClashResolutionOptionResponse(
            option_id=option.id,
            timetable_id=option.timetable_id,
            baseline_version_id=option.baseline_version_id,
            option_number=option.option_number,
            status=option.status.value,
            explanation=option.explanation,
            conflict_ids=[link.conflict_id for link in conflicts],
            changes=[
                ClashResolutionOptionChangeResponse(
                    change_id=change.id,
                    source_entry_id=change.source_entry_id,
                    operation=change.operation.value,
                    new_day_of_week=(
                        change.new_day_of_week.value
                        if change.new_day_of_week is not None
                        else None
                    ),
                    new_start_minute=change.new_start_minute,
                    new_end_minute=change.new_end_minute,
                    new_room_id=change.new_room_id,
                )
                for change in changes
            ],
        )
        for option, conflicts, changes in options
    ]


@router.post(
    "/sessions/{session_id}/options/{option_id}/select",
    response_model=ClashResolutionOptionResponse,
    summary="Select a clash resolution option",
)
async def select_clash_resolution_option(
    session_id: PydanticObjectId,
    option_id: PydanticObjectId,
    timetable_id: PydanticObjectId,
    service: ClashResolutionService = Depends(
        get_clash_resolution_service
    ),
):
    try:
        option = await service.select_option(
            session_id,
            timetable_id,
            option_id,
        )
    except ValueError as exc:
        raise GenerationServiceError(409, str(exc)) from exc

    conflicts = await ResolutionOptionConflict.find(
        ResolutionOptionConflict.option_id == option.id
    ).to_list()
    changes = await ResolutionOptionChange.find(
        ResolutionOptionChange.option_id == option.id
    ).to_list()

    return ClashResolutionOptionResponse(
        option_id=option.id,
        timetable_id=option.timetable_id,
        baseline_version_id=option.baseline_version_id,
        option_number=option.option_number,
        status=option.status.value,
        explanation=option.explanation,
        conflict_ids=[link.conflict_id for link in conflicts],
        changes=[
            ClashResolutionOptionChangeResponse(
                change_id=change.id,
                source_entry_id=change.source_entry_id,
                operation=change.operation.value,
                new_day_of_week=(
                    change.new_day_of_week.value
                    if change.new_day_of_week is not None
                    else None
                ),
                new_start_minute=change.new_start_minute,
                new_end_minute=change.new_end_minute,
                new_room_id=change.new_room_id,
            )
            for change in changes
        ],
    )


@router.post(
    "/sessions/{session_id}/apply",
    response_model=ClashResolutionApplicationResponse,
    summary="Apply a selected clash resolution",
)
async def apply_selected_clash_resolution(
    session_id: PydanticObjectId,
    timetable_id: PydanticObjectId,
    service: ClashResolutionService = Depends(
        get_clash_resolution_service
    ),
):
    try:
        _timetable, version, plan = await service.apply_selected_option(
            session_id,
            timetable_id,
        )
        option = await ResolutionOption.find_one(
            ResolutionOption.session_id == session_id,
            ResolutionOption.timetable_id == timetable_id,
            ResolutionOption.status == ResolutionOptionStatus.SELECTED,
        )
        if option is None:
            raise ValueError("Selected resolution option not found.")
    except (ValueError, GenerationServiceError) as exc:
        if isinstance(exc, GenerationServiceError):
            raise
        raise GenerationServiceError(409, str(exc)) from exc

    return ClashResolutionApplicationResponse(
        session_id=session_id,
        timetable_id=timetable_id,
        option_id=option.id,
        plan_id=plan.id,
        timetable_version_id=version.id,
        timetable_version_number=version.version_number,
        status="applied",
    )
