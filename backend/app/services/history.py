"""Timetable version listing, comparison, provenance, and restoration."""

import logging
from dataclasses import dataclass
from typing import Iterable
from uuid import uuid4

from beanie import PydanticObjectId
from pymongo.errors import DuplicateKeyError, PyMongoError

from app.core.exceptions import GenerationServiceError
from app.database.connection import DatabaseManager
from app.models.base import system_actor
from app.models.timetable import (
    AuditEventType,
    RestorationAttemptStatus,
    Timetable,
    TimetableAuditEvent,
    TimetableEntry,
    TimetableVersion,
    TimetableVersionPolicySnapshot,
    VersionChangeType,
    VersionRestorationAttempt,
)
from app.services.clash_detection.detector import ClashDetector
from app.services.generation.off_day_adjustment import (
    compute_timetable_entries_sha256,
)
from app.services.references import validate_document_references

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class EntryChange:
    change_type: str
    entry_key: str
    from_entry: TimetableEntry | None
    to_entry: TimetableEntry | None
    changed_fields: tuple[str, ...] = ()


class TimetableHistoryService:
    def __init__(self, database_manager: DatabaseManager) -> None:
        self.database_manager = database_manager
        self.detector = ClashDetector()

    async def list_versions(
        self, timetable_id: PydanticObjectId
    ) -> list[tuple[TimetableVersion, list[TimetableEntry]]]:
        timetable = await Timetable.get(timetable_id)
        if timetable is None:
            raise GenerationServiceError(404, "Timetable not found.")

        versions = await TimetableVersion.find(
            TimetableVersion.timetable_id == timetable_id
        ).sort("version_number").to_list()

        return [
            (version, await self._entries_for_version(version.id))
            for version in versions
        ]

    async def get_version(
        self,
        timetable_id: PydanticObjectId,
        version_id: PydanticObjectId,
    ) -> tuple[TimetableVersion, list[TimetableEntry]]:
        timetable = await Timetable.get(timetable_id)
        if timetable is None:
            raise GenerationServiceError(404, "Timetable not found.")

        version = await TimetableVersion.get(version_id)
        if version is None or version.timetable_id != timetable_id:
            raise GenerationServiceError(
                404,
                "Timetable version not found for this timetable.",
            )
        entries = await self._entries_for_version(version_id)
        await self._verify_integrity(version, entries)
        return version, entries

    async def _entries_for_version(
        self, version_id: PydanticObjectId
    ) -> list[TimetableEntry]:
        collection = TimetableEntry.get_pymongo_collection()
        rows = await collection.find(
            {"version_id": version_id}
        ).to_list(length=None)
        return [TimetableEntry.model_validate(row) for row in rows]

    @staticmethod
    async def _verify_integrity(
        version: TimetableVersion,
        entries: list[TimetableEntry],
    ) -> None:
        if (
            len(entries) != version.entry_count
            or compute_timetable_entries_sha256(entries) != version.snapshot_hash
        ):
            raise GenerationServiceError(
                409,
                "The timetable version is incomplete or failed integrity verification.",
            )

    @staticmethod
    def compare_entries(
        from_entries: Iterable[TimetableEntry],
        to_entries: Iterable[TimetableEntry],
    ) -> tuple[list[EntryChange], list[EntryChange], list[EntryChange]]:
        before = {str(entry.entry_key): entry for entry in from_entries}
        after = {str(entry.entry_key): entry for entry in to_entries}

        added = [
            EntryChange("added", key, None, after[key])
            for key in sorted(set(after) - set(before))
        ]
        removed = [
            EntryChange("removed", key, before[key], None)
            for key in sorted(set(before) - set(after))
        ]
        modified = []
        fields = (
            ("course_offering_id", lambda item: str(item.course_offering_id)),
            ("section_id", lambda item: str(item.section_id)),
            ("component_code", lambda item: item.component_code),
            ("semester_number", lambda item: item.semester_number),
            ("meeting_index", lambda item: item.meeting_index),
            ("day_of_week", lambda item: item.day_of_week.value),
            ("start_minute", lambda item: item.start_minute),
            ("end_minute", lambda item: item.end_minute),
            ("faculty_ids", lambda item: sorted(str(value) for value in item.faculty_ids)),
            ("room_id", lambda item: str(item.room_id) if item.room_id else None),
            ("other_resource_ids", lambda item: sorted(str(value) for value in item.other_resource_ids)),
        )
        for key in sorted(set(before) & set(after)):
            changed = tuple(
                name
                for name, getter in fields
                if getter(before[key]) != getter(after[key])
            )
            if changed:
                modified.append(
                    EntryChange("modified", key, before[key], after[key], changed)
                )
        return added, removed, modified

    async def compare_versions(
        self,
        timetable_id: PydanticObjectId,
        from_version_id: PydanticObjectId,
        to_version_id: PydanticObjectId,
    ) -> tuple[list[EntryChange], list[EntryChange], list[EntryChange]]:
        _, from_entries = await self.get_version(timetable_id, from_version_id)
        _, to_entries = await self.get_version(timetable_id, to_version_id)
        return self.compare_entries(from_entries, to_entries)

    async def compare_policy_snapshots(
        self,
        from_version_id: PydanticObjectId,
        to_version_id: PydanticObjectId,
    ) -> tuple[list[dict[str, object]], list[dict[str, object]], list[dict[str, object]]]:
        async def load(version_id):
            rows = await TimetableVersionPolicySnapshot.find(
                TimetableVersionPolicySnapshot.version_id == version_id
            ).to_list()
            return {row.input_key: row for row in rows}

        before = await load(from_version_id)
        after = await load(to_version_id)
        added = [
            {
                "input_key": key,
                "input_type": after[key].input_type,
                "snapshot_hash": after[key].snapshot_hash,
            }
            for key in sorted(set(after) - set(before))
        ]
        removed = [
            {
                "input_key": key,
                "input_type": before[key].input_type,
                "snapshot_hash": before[key].snapshot_hash,
            }
            for key in sorted(set(before) - set(after))
        ]
        modified = [
            {
                "input_key": key,
                "before_hash": before[key].snapshot_hash,
                "after_hash": after[key].snapshot_hash,
            }
            for key in sorted(set(before) & set(after))
            if before[key].snapshot_hash != after[key].snapshot_hash
        ]
        return added, removed, modified

    async def get_provenance(
        self,
        timetable_id: PydanticObjectId,
        version_id: PydanticObjectId,
    ) -> tuple[TimetableVersion, list[TimetableAuditEvent]]:
        version, _ = await self.get_version(timetable_id, version_id)
        events = await TimetableAuditEvent.find(
            TimetableAuditEvent.timetable_id == timetable_id
        ).sort(-TimetableAuditEvent.occurred_at).to_list()
        related = [
            event
            for event in events
            if event.source_version_id == version_id
            or event.new_version_id == version_id
            or event.previous_version_id == version_id
        ]
        return version, related

    async def restore_version(
        self,
        timetable_id: PydanticObjectId,
        source_version_id: PydanticObjectId,
    ) -> tuple[Timetable, TimetableVersion, RestorationAttemptStatus]:
        timetable = await Timetable.get(timetable_id)
        if timetable is None:
            raise GenerationServiceError(404, "Timetable not found.")

        source = await TimetableVersion.get(source_version_id)
        if source is None or source.timetable_id != timetable_id:
            raise GenerationServiceError(
                404,
                "The source version does not belong to this timetable.",
            )

        source_entries = await self._entries_for_version(source_version_id)
        await self._verify_integrity(source, source_entries)

        if timetable.current_version_id == source_version_id:
            raise GenerationServiceError(
                409,
                "The source version is already the current timetable version.",
            )

        clashes = self.detector.detect(source_entries)
        if clashes:
            raise GenerationServiceError(
                409,
                "The source version contains clashes and cannot be restored.",
            )

        policy_rows = await TimetableVersionPolicySnapshot.find(
            TimetableVersionPolicySnapshot.version_id == source_version_id
        ).to_list()

        attempt = VersionRestorationAttempt(
            id=PydanticObjectId(),
            timetable_id=timetable_id,
            source_version_id=source_version_id,
            source_version_number=source.version_number,
            expected_current_version_id=timetable.current_version_id,
            status=RestorationAttemptStatus.VALIDATING,
        )
        restored_version = TimetableVersion(
            id=PydanticObjectId(),
            timetable_id=timetable_id,
            version_number=timetable.version_counter + 1,
            change_type=VersionChangeType.RESTORED,
            created_by=system_actor(),
            metadata_snapshot={
                **source.metadata_snapshot,
                "restored_from_version_id": str(source.id),
                "restored_from_version_number": source.version_number,
            },
            entry_count=len(source_entries),
            snapshot_hash=compute_timetable_entries_sha256(source_entries),
            snapshot_schema_version=source.snapshot_schema_version,
            parent_version_id=timetable.current_version_id,
            source_version_id=source_version_id,
            restored_from_version_number=source.version_number,
            generation_run_id=source.generation_run_id,
            import_id=source.import_id,
            resolution_plan_id=source.resolution_plan_id,
            edit_session_id=source.edit_session_id,
            validation_run_id=source.validation_run_id,
        )
        restored_entries = [
            TimetableEntry(
                id=PydanticObjectId(),
                timetable_id=timetable_id,
                version_id=restored_version.id,
                entry_key=entry.entry_key,
                course_offering_id=entry.course_offering_id,
                section_id=entry.section_id,
                component_code=entry.component_code,
                semester_number=entry.semester_number,
                meeting_index=entry.meeting_index,
                day_of_week=entry.day_of_week,
                start_minute=entry.start_minute,
                end_minute=entry.end_minute,
                faculty_ids=list(entry.faculty_ids),
                room_id=entry.room_id,
                other_resource_ids=list(entry.other_resource_ids),
                delivery_mode=entry.delivery_mode,
                resource_snapshots=list(entry.resource_snapshots),
                notes=entry.notes,
            )
            for entry in source_entries
        ]
        policy_snapshots = [
            TimetableVersionPolicySnapshot(
                id=PydanticObjectId(),
                version_id=restored_version.id,
                input_key=policy.input_key,
                input_type=policy.input_type,
                snapshot=dict(policy.snapshot),
                snapshot_hash=policy.snapshot_hash,
                source_id=policy.source_id,
                source_revision=policy.source_revision,
                source_collection=policy.source_collection,
            )
            for policy in policy_rows
        ]
        audit = TimetableAuditEvent(
            id=PydanticObjectId(),
            timetable_id=timetable_id,
            event_type=AuditEventType.VERSION_RESTORED,
            operation_id=uuid4().hex,
            previous_version_id=timetable.current_version_id,
            new_version_id=restored_version.id,
            source_version_id=source_version_id,
            restoration_attempt_id=attempt.id,
            actor=system_actor(),
            summary=f"Restored timetable version {source.version_number}.",
            change_digest=restored_version.snapshot_hash,
        )

        try:
            async with self.database_manager.client.start_session() as session:
                async with await session.start_transaction():
                    await validate_document_references(attempt, session=session)
                    await attempt.insert(session=session)
                    await validate_document_references(restored_version, session=session)
                    await restored_version.insert(session=session)
                    await TimetableEntry.insert_many(restored_entries, session=session)
                    for policy in policy_snapshots:
                        await validate_document_references(policy, session=session)
                        await policy.insert(session=session)
                    await validate_document_references(audit, session=session)
                    await audit.insert(session=session)

                    collection = Timetable.get_pymongo_collection()
                    result = await collection.update_one(
                        {
                            "_id": timetable_id,
                            "version_counter": timetable.version_counter,
                            "current_version_id": timetable.current_version_id,
                        },
                        {
                            "$set": {
                                "version_counter": timetable.version_counter + 1,
                                "current_version_id": restored_version.id,
                            }
                        },
                        session=session,
                    )
                    if result.matched_count != 1:
                        raise GenerationServiceError(
                            409,
                            "The timetable changed during restoration.",
                        )

                    attempt.status = RestorationAttemptStatus.PUBLISHED
                    attempt.published_version_id = restored_version.id
                    await attempt.save(session=session)

        except GenerationServiceError:
            raise
        except DuplicateKeyError as exc:
            raise GenerationServiceError(
                409,
                "A timetable version with this number already exists.",
            ) from exc
        except PyMongoError as exc:
            logger.error("Timetable restoration persistence failed: %s", type(exc).__name__)
            raise GenerationServiceError(
                503,
                "The timetable restoration could not be saved.",
            ) from exc

        timetable.version_counter = restored_version.version_number
        timetable.current_version_id = restored_version.id
        return timetable, restored_version, RestorationAttemptStatus.PUBLISHED
