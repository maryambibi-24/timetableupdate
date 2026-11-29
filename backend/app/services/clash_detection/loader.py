
"""Load and verify saved timetable versions for clash detection."""

import logging

from beanie import PydanticObjectId
from beanie.exceptions import CollectionWasNotInitialized
from pymongo.errors import PyMongoError

from app.core.exceptions import GenerationServiceError
from app.database.connection import DatabaseManager
from app.models.timetable import (
    Timetable,
    TimetableEntry,
    TimetableVersion,
)
from app.services.generation.off_day_adjustment import (
    compute_timetable_entries_sha256,
)

logger = logging.getLogger(__name__)


class ClashDetectionLoader:
    """Loads and verifies existing timetable versions."""

    def __init__(self, database_manager: DatabaseManager) -> None:
        self.database_manager = database_manager

    async def load_version(
        self,
        version_id: PydanticObjectId,
    ) -> tuple[Timetable, TimetableVersion, list[TimetableEntry]]:
        try:
            async with self.database_manager.client.start_session() as session:
                async with await session.start_transaction():

                    # 1. Retrieve timetable version
                    version_record = await (
                        TimetableVersion.get_pymongo_collection()
                    ).find_one(
                        {"_id": version_id},
                        session=session,
                    )

                    if version_record is None:
                        raise GenerationServiceError(
                            404,
                            "Timetable version not found.",
                        )

                    version = TimetableVersion.model_validate(version_record)

                    # 2. Retrieve parent timetable
                    timetable_record = await (
                        Timetable.get_pymongo_collection()
                    ).find_one(
                        {"_id": version.timetable_id},
                        session=session,
                    )

                    if timetable_record is None:
                        raise GenerationServiceError(
                            404,
                            "Timetable version owner not found.",
                        )

                    timetable = Timetable.model_validate(timetable_record)

                    # 3. Retrieve timetable entries
                    rows = await (
                        TimetableEntry.get_pymongo_collection()
                    ).find(
                        {"version_id": version.id},
                        session=session,
                    ).to_list(length=None)

                    entries = [
                        TimetableEntry.model_validate(item)
                        for item in rows
                    ]

                    # 4. Verify entry count and snapshot integrity
                    actual_hash = compute_timetable_entries_sha256(entries)

                    if (
                        len(entries) != version.entry_count
                        or actual_hash != version.snapshot_hash
                    ):
                        raise GenerationServiceError(
                            409,
                            "The timetable version is incomplete or failed "
                            "integrity verification.",
                        )

                    return timetable, version, entries

        except GenerationServiceError:
            raise

        except (PyMongoError, CollectionWasNotInitialized) as exc:
            logger.error(
                "Clash detection timetable loading failed (%s)",
                type(exc).__name__,
            )
            raise GenerationServiceError(
                500,
                "Unable to load the timetable version.",
            ) from exc
