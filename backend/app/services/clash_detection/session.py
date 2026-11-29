
"""Create clash-detection sessions and persist detected conflicts."""
from app.models.base import system_actor, utc_now
from beanie import PydanticObjectId

from app.core.exceptions import GenerationServiceError
from app.database.connection import DatabaseManager
from app.models.resolution import (
    ConflictStatus,
    InclusionType,
    ResolutionConflict,
    ResolutionConflictEntry,
    ResolutionSession,
    ResolutionSessionStatus,
    ResolutionSessionTimetable,
)
from app.services.clash_detection.detector import ClashDetector
from app.services.clash_detection.loader import ClashDetectionLoader


class ClashDetectionSessionService:
    """Coordinates read-only clash detection across timetable versions."""

    def __init__(self, database_manager: DatabaseManager) -> None:
        self.database_manager = database_manager
        self.loader = ClashDetectionLoader(database_manager)
        self.detector = ClashDetector()

    async def create_session(
        self,
        version_ids: list[PydanticObjectId],
        name: str | None = None,
    ) -> ResolutionSession:
        """Detect clashes across verified timetable versions."""

        if not version_ids:
            raise GenerationServiceError(
                422,
                "At least one timetable version is required.",
            )

        if len(version_ids) != len(set(version_ids)):
            raise GenerationServiceError(
                422,
                "Duplicate timetable version IDs are not allowed.",
            )

        loaded_versions = []

        for version_id in version_ids:
            timetable, version, entries = await self.loader.load_version(
                version_id
            )
            loaded_versions.append((timetable, version, entries))

        timetable_ids = [
            timetable.id for timetable, _, _ in loaded_versions
        ]

        if len(timetable_ids) != len(set(timetable_ids)):
            raise GenerationServiceError(
                422,
                "Only one version per timetable can be included.",
            )

        academic_terms = {
            timetable.academic_term_id
            for timetable, _, _ in loaded_versions
        }

        if len(academic_terms) != 1:
            raise GenerationServiceError(
                422,
                "All timetables must belong to the same academic term.",
            )

        all_entries = [
            entry
            for _, _, entries in loaded_versions
            for entry in entries
        ]

        clashes = self.detector.detect(all_entries)

       
        try:
            async with self.database_manager.client.start_session() as db_session:
                async with await db_session.start_transaction():

                    detection_session = ResolutionSession.model_construct(
                        name=name,
                        status=ResolutionSessionStatus.OPEN,
                        created_at=utc_now(),
                        created_by=system_actor(),
                        failure_summary=None,
                    )

                    await detection_session.insert(session=db_session)

                    for timetable, version, _ in loaded_versions:
                        participant = ResolutionSessionTimetable(
                            session_id=detection_session.id,
                            timetable_id=timetable.id,
                            baseline_version_id=version.id,
                            academic_term_id=timetable.academic_term_id,
                            inclusion_type=InclusionType.EXPLICIT,
                            inclusion_reason="Included in clash detection.",
                            modifiable=False,
                        )
                        await participant.insert(session=db_session)

                    for clash in clashes:
                        conflict = ResolutionConflict(
                            session_id=detection_session.id,
                            conflict_key=clash.conflict_key,
                            conflict_type=clash.conflict_type,
                            resource_type=clash.resource_type,
                            resource_id=clash.resource_id,
                            status=ConflictStatus.OPEN,
                            day_of_week=clash.day_of_week,
                            start_minute=clash.start_minute,
                            end_minute=clash.end_minute,
                            severity=clash.severity,
                            description=clash.description,
                        )

                        await conflict.insert(session=db_session)

                        for entry in clash.entries:
                            conflict_entry = ResolutionConflictEntry(
                                conflict_id=conflict.id,
                                session_id=detection_session.id,
                                timetable_id=entry.timetable_id,
                                version_id=entry.version_id,
                                entry_id=entry.id,
                            )
                            await conflict_entry.insert(
                                session=db_session
                            )

                    return detection_session

        except GenerationServiceError:
            raise
