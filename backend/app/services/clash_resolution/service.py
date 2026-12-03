
"""Generate safe clash-resolution suggestions."""

import logging
from dataclasses import replace
from uuid import uuid4

from beanie import PydanticObjectId
from pymongo.errors import DuplicateKeyError, PyMongoError

from app.database.connection import DatabaseManager
from app.core.exceptions import GenerationServiceError
from app.models.base import system_actor
from app.models.resolution import (
    ResolutionPlan,
    ResolutionPlanConflictChoice,
    ResolutionPlanStatus,
    ResolutionSession,
    ResolutionSessionTimetable,
    ResolutionConflict,
    ResolutionConflictEntry,
    ResolutionOption,
    ResolutionOptionConflict,
    ResolutionOptionChange,
    ResolutionOptionStatus,
    ChangeOperation,
    ConflictStatus,
    ResolutionSessionStatus,
)
from app.models.timetable import (
    AuditEventType,
    Timetable,
    TimetableAuditEvent,
    TimetableEntry,
    TimetableVersion,
    TimetableVersionPolicySnapshot,
    VersionChangeType,
)
from app.models.catalog import (
    Program,
    Section,
    FacultyAvailability,
    RoomAllocation,
    SchedulingConstraint,
)
from app.models.base import Weekday
from app.schemas.generation import GenerationScopeRequest
from app.services.clash_detection.detector import ClashDetector
from app.services.clash_detection.loader import ClashDetectionLoader
from app.services.generation.loader import GenerationScopeLoader
from app.services.generation.solver.input import (
    GenerationSolverInputBuilder,
)
from app.services.generation.solver.candidates import (
    MeetingCandidate,
    MeetingCandidateGenerator,
)
from app.services.generation.off_day_adjustment import (
    compute_timetable_entries_sha256,
)
from app.services.references import validate_document_references

logger = logging.getLogger(__name__)


class ClashResolutionService:
    """Generate alternative slots for conflicting timetable entries."""

    def __init__(self, database_manager: DatabaseManager) -> None:
        self.database_manager = database_manager
        self.loader = ClashDetectionLoader(database_manager)
        self.detector = ClashDetector()
        self.generation_loader = GenerationScopeLoader()
        self.input_builder = GenerationSolverInputBuilder()
        self.candidate_generator = MeetingCandidateGenerator()

    async def list_options(self, session_id, timetable_id):
        """List persisted resolution suggestions for a timetable."""

        session, participants = await self._load_session(session_id)
        if session.status != ResolutionSessionStatus.OPEN:
            raise ValueError("Resolution options are only available for open sessions.")

        participant = next(
            (
                item
                for item in participants
                if item.timetable_id == timetable_id
            ),
            None,
        )
        if participant is None:
            raise ValueError("The selected timetable is not part of this session.")

        options = await ResolutionOption.find(
            ResolutionOption.session_id == session_id,
            ResolutionOption.timetable_id == timetable_id,
        ).to_list()

        result = []
        for option in sorted(options, key=lambda item: item.option_number):
            conflicts = await ResolutionOptionConflict.find(
                ResolutionOptionConflict.option_id == option.id
            ).to_list()
            changes = await ResolutionOptionChange.find(
                ResolutionOptionChange.option_id == option.id
            ).to_list()
            result.append((option, conflicts, changes))
        return result

    async def select_option(self, session_id, timetable_id, option_id):
        """Select one proposal while leaving the original timetable unchanged."""

        session, participants = await self._load_session(session_id)
        if session.status != ResolutionSessionStatus.OPEN:
            raise ValueError("Resolution options can only be selected for an open session.")

        participant = next(
            (item for item in participants if item.timetable_id == timetable_id),
            None,
        )
        if participant is None:
            raise ValueError("The selected timetable is not part of this session.")

        option = await ResolutionOption.get(option_id)
        if option is None:
            raise ValueError("Resolution option not found.")
        if option.session_id != session_id or option.timetable_id != timetable_id:
            raise ValueError("Resolution option does not belong to the selected timetable.")
        if option.status != ResolutionOptionStatus.PROPOSED:
            raise ValueError("Only proposed resolution options can be selected.")

        async with self.database_manager.client.start_session() as db_session:
            async with await db_session.start_transaction():
                peers = await ResolutionOption.find(
                    ResolutionOption.session_id == session_id,
                    ResolutionOption.timetable_id == timetable_id,
                ).to_list()
                for peer in peers:
                    peer.status = (
                        ResolutionOptionStatus.SELECTED
                        if peer.id == option.id
                        else ResolutionOptionStatus.REJECTED
                    )
                    await peer.save(session=db_session)
                session.status = ResolutionSessionStatus.APPROVED
                await session.save(session=db_session)

        return await ResolutionOption.get(option_id)

    async def apply_selected_option(
        self,
        session_id,
        timetable_id,
    ) -> tuple[Timetable, TimetableVersion, ResolutionPlan]:
        """Apply a selected move as a new immutable clash-resolved timetable version."""

        session, participants = await self._load_session(session_id)
        participant = next(
            (item for item in participants if item.timetable_id == timetable_id),
            None,
        )
        if participant is None:
            raise GenerationServiceError(
                404,
                "The selected timetable is not part of this session.",
            )
        if session.status != ResolutionSessionStatus.APPROVED:
            raise GenerationServiceError(
                409,
                "A resolution option must be selected before application.",
            )

        option = await ResolutionOption.find_one(
            ResolutionOption.session_id == session_id,
            ResolutionOption.timetable_id == timetable_id,
            ResolutionOption.status == ResolutionOptionStatus.SELECTED,
        )
        if option is None:
            raise GenerationServiceError(
                409,
                "No resolution option is selected for this timetable.",
            )

        timetable, baseline_version, entries = await self.loader.load_version(
            participant.baseline_version_id
        )
        if timetable.current_version_id not in (None, participant.baseline_version_id):
            raise GenerationServiceError(
                409,
                "The timetable head changed after the resolution session was created.",
            )

        changes = await ResolutionOptionChange.find(
            ResolutionOptionChange.option_id == option.id
        ).to_list()
        entries_by_id = {str(entry.id): entry for entry in entries}

        resolved_entries = []
        for entry in entries:
            change = next(
                (
                    item
                    for item in changes
                    if item.source_entry_id == entry.id
                    and item.operation == ChangeOperation.UPSERT
                ),
                None,
            )
            if change is None:
                resolved_entries.append(entry)
                continue
            resolved_entries.append(
                entry.model_copy(update={
                    "day_of_week": change.new_day_of_week or entry.day_of_week,
                    "start_minute": (
                        change.new_start_minute
                        if change.new_start_minute is not None
                        else entry.start_minute
                    ),
                    "end_minute": (
                        change.new_end_minute
                        if change.new_end_minute is not None
                        else entry.end_minute
                    ),
                    "room_id": change.new_room_id or entry.room_id,
                    "faculty_ids": list(change.new_faculty_ids or entry.faculty_ids),
                    "other_resource_ids": list(
                        change.new_resource_ids or entry.other_resource_ids
                    ),
                })
            )

        remaining_clashes = self.detector.detect(resolved_entries)
        if remaining_clashes:
            raise GenerationServiceError(
                409,
                "The resolution introduces timetable clashes.",
            )

        _, all_entries = await self._load_participant_entries(participants)
        cross_timetable_entries = [
            entry
            for entry in all_entries
            if entry.timetable_id != timetable.id
        ]
        if self.detector.detect([*resolved_entries, *cross_timetable_entries]):
            raise GenerationServiceError(
                409,
                "The resolution still clashes with another participant timetable.",
            )

        existing_plans = await ResolutionPlan.find(
            ResolutionPlan.session_id == session_id
        ).to_list()
        plan = ResolutionPlan(
            id=PydanticObjectId(),
            session_id=session_id,
            plan_number=max(
                (item.plan_number for item in existing_plans),
                default=0,
            ) + 1,
            status=ResolutionPlanStatus.APPROVED,
            approved_by=system_actor(),
            approved_at=__import__("datetime").datetime.now(
                __import__("datetime").timezone.utc
            ),
            input_digest=compute_timetable_entries_sha256(resolved_entries),
        )

        conflict_links = await ResolutionOptionConflict.find(
            ResolutionOptionConflict.option_id == option.id
        ).to_list()
        choices = [
            ResolutionPlanConflictChoice(
                id=PydanticObjectId(),
                plan_id=plan.id,
                conflict_id=link.conflict_id,
                timetable_id=timetable_id,
                option_id=option.id,
                selected_by=system_actor(),
            )
            for link in conflict_links
        ]

        version = TimetableVersion(
            id=PydanticObjectId(),
            timetable_id=timetable.id,
            version_number=timetable.version_counter + 1,
            change_type=VersionChangeType.CLASH_RESOLVED,
            created_by=system_actor(),
            metadata_snapshot={
                "resolution_session_id": str(session.id),
                "resolution_option_id": str(option.id),
                "resolution_plan_id": str(plan.id),
            },
            entry_count=len(resolved_entries),
            snapshot_hash=compute_timetable_entries_sha256(resolved_entries),
            snapshot_schema_version=baseline_version.snapshot_schema_version,
            parent_version_id=timetable.current_version_id,
            source_version_id=participant.baseline_version_id,
            resolution_plan_id=plan.id,
        )
        resolved_entries = [
            TimetableEntry(
                id=PydanticObjectId(),
                timetable_id=timetable.id,
                version_id=version.id,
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
            for entry in resolved_entries
        ]

        policy_rows = await TimetableVersionPolicySnapshot.find(
            TimetableVersionPolicySnapshot.version_id
            == participant.baseline_version_id
        ).to_list()
        policy_snapshots = [
            TimetableVersionPolicySnapshot(
                id=PydanticObjectId(),
                version_id=version.id,
                input_key=item.input_key,
                input_type=item.input_type,
                snapshot=dict(item.snapshot),
                snapshot_hash=item.snapshot_hash,
                source_id=item.source_id,
                source_revision=item.source_revision,
                source_collection=item.source_collection,
            )
            for item in policy_rows
        ]
        audit = TimetableAuditEvent(
            id=PydanticObjectId(),
            timetable_id=timetable.id,
            event_type=AuditEventType.RESOLUTION_APPLIED,
            operation_id=uuid4().hex,
            previous_version_id=timetable.current_version_id,
            new_version_id=version.id,
            source_version_id=participant.baseline_version_id,
            resolution_session_id=session.id,
            resolution_plan_id=plan.id,
            summary="Applied a selected clash-resolution option.",
            change_digest=version.snapshot_hash,
        )

        try:
            async with self.database_manager.client.start_session() as db_session:
                async with await db_session.start_transaction():
                    await validate_document_references(plan, session=db_session)
                    await plan.insert(session=db_session)
                    for choice in choices:
                        await validate_document_references(choice, session=db_session)
                        await choice.insert(session=db_session)
                    await validate_document_references(version, session=db_session)
                    await version.insert(session=db_session)
                    await TimetableEntry.insert_many(
                        resolved_entries,
                        session=db_session,
                    )
                    for policy in policy_snapshots:
                        await validate_document_references(policy, session=db_session)
                        await policy.insert(session=db_session)
                    await validate_document_references(audit, session=db_session)
                    await audit.insert(session=db_session)

                    result = await Timetable.get_pymongo_collection().update_one(
                        {
                            "_id": timetable.id,
                            "version_counter": timetable.version_counter,
                            "current_version_id": timetable.current_version_id,
                        },
                        {
                            "$set": {
                                "version_counter": timetable.version_counter + 1,
                                "current_version_id": version.id,
                            }
                        },
                        session=db_session,
                    )
                    if result.matched_count != 1:
                        raise GenerationServiceError(
                            409,
                            "The timetable changed during resolution application.",
                        )

                    session.status = ResolutionSessionStatus.APPLIED
                    await session.save(session=db_session)
        except GenerationServiceError:
            raise
        except DuplicateKeyError as exc:
            raise GenerationServiceError(
                409,
                "A conflicting timetable version already exists.",
            ) from exc
        except PyMongoError as exc:
            logger.error(
                "Clash resolution application failed: %s",
                type(exc).__name__,
            )
            raise GenerationServiceError(
                503,
                "The clash resolution could not be applied.",
            ) from exc

        timetable.version_counter = version.version_number
        timetable.current_version_id = version.id
        return timetable, version, plan

    async def _load_session(
        self,
        session_id,
    ) -> tuple[ResolutionSession, list[ResolutionSessionTimetable]]:
        """Load a resolution session and its participating timetables."""

        session = await ResolutionSession.get(session_id)

        if session is None:
            raise ValueError("Resolution session not found.")

        participants = await ResolutionSessionTimetable.find(
            ResolutionSessionTimetable.session_id == session_id
        ).to_list()

        if not participants:
            raise ValueError(
                "Resolution session has no participating timetables."
            )

        return session, participants

    async def _load_participant_entries(
        self,
        participants: list[ResolutionSessionTimetable],
    ) -> tuple[dict[str, list[TimetableEntry]], list[TimetableEntry]]:
        """Load entries for all participating timetable versions."""

        entries_by_timetable = {}
        all_entries = []

        for participant in participants:
            _, _, entries = await self.loader.load_version(
                participant.baseline_version_id
            )

            timetable_key = str(participant.timetable_id)
            entries_by_timetable[timetable_key] = entries
            all_entries.extend(entries)

        return entries_by_timetable, all_entries

    async def _load_selected_conflicts(
        self,
        session_id,
        timetable_id,
    ) -> list[tuple[ResolutionConflict, list[ResolutionConflictEntry]]]:
        """Load conflicts involving the selected timetable."""

        conflict_entries = await ResolutionConflictEntry.find(
            ResolutionConflictEntry.session_id == session_id,
            ResolutionConflictEntry.timetable_id == timetable_id,
        ).to_list()

        if not conflict_entries:
            return []

        entries_by_conflict = {}

        for item in conflict_entries:
            entries_by_conflict.setdefault(
                item.conflict_id, []
            ).append(item)

        results = []

        for conflict_id, linked_entries in entries_by_conflict.items():
            conflict = await ResolutionConflict.get(conflict_id)

            if conflict is not None:
                results.append((conflict, linked_entries))

        return results

    @staticmethod
    def _has_time_overlap(
        start_a: int,
        end_a: int,
        start_b: int,
        end_b: int,
    ) -> bool:
        """Return True when two time intervals overlap."""

        return start_a < end_b and start_b < end_a

    def _is_slot_available(
        self,
        moving_entry: TimetableEntry,
        new_day: Weekday,
        new_start: int,
        new_end: int,
        all_entries: list[TimetableEntry],
    ) -> bool:
        """Check whether a proposed slot creates resource clashes."""

        for existing in all_entries:
            if existing.id == moving_entry.id:
                continue

            if existing.day_of_week != new_day:
                continue

            if not self._has_time_overlap(
                new_start,
                new_end,
                existing.start_minute,
                existing.end_minute,
            ):
                continue

            if existing.section_id == moving_entry.section_id:
                return False

            if set(existing.faculty_ids) & set(moving_entry.faculty_ids):
                return False

            if (
                moving_entry.room_id is not None
                and existing.room_id == moving_entry.room_id
            ):
                return False

            if set(existing.other_resource_ids) & set(
                moving_entry.other_resource_ids
            ):
                return False

        return True

    async def _load_scope_snapshots(
        self,
        participants: list[ResolutionSessionTimetable],
        all_entries: list[TimetableEntry],
    ) -> list:
        """Load generation snapshots for every participating scope."""

        if not participants:
            return []

        if not all_entries:
            raise ValueError(
                "Participating timetables contain no entries."
            )

        participant_terms = {
            str(participant.timetable_id): participant.academic_term_id
            for participant in participants
        }

        scope_groups = {}

        async with self.database_manager.client.start_session() as session:
            async with await session.start_transaction():

                for entry in all_entries:
                    timetable_key = str(entry.timetable_id)
                    participant_term_id = participant_terms.get(
                        timetable_key
                    )

                    if participant_term_id is None:
                        raise ValueError(
                            "A timetable entry does not belong to a "
                            "participating timetable."
                        )

                    section = await Section.get(
                        entry.section_id,
                        session=session,
                    )

                    if section is None:
                        raise ValueError(
                            "A timetable entry references a missing section."
                        )

                    if section.academic_term_id != participant_term_id:
                        raise ValueError(
                            "A timetable section belongs to a different "
                            "academic term than its participating timetable."
                        )

                    program = await Program.get(
                        section.program_id,
                        session=session,
                    )

                    if program is None:
                        raise ValueError(
                            "A timetable section references a missing program."
                        )

                    group_key = (
                        program.department_id,
                        section.academic_term_id,
                        section.semester_number,
                    )

                    scope_groups.setdefault(group_key, set()).add(section.id)

                snapshots = []

                for (
                    department_id,
                    academic_term_id,
                    semester_number,
                ), section_ids in scope_groups.items():

                    request = GenerationScopeRequest(
                        department_id=department_id,
                        academic_term_id=academic_term_id,
                        semester_number=semester_number,
                        section_ids=sorted(section_ids, key=str),
                    )

                    snapshot = await self.generation_loader.load(
                        request,
                        session=session,
                    )

                    snapshots.append(snapshot)

        return snapshots

    async def _load_scheduling_policies(
        self,
        participants: list[ResolutionSessionTimetable],
        all_entries: list[TimetableEntry],
    ) -> tuple[
        list[FacultyAvailability],
        list[RoomAllocation],
        list[SchedulingConstraint],
    ]:
        """Load validated policies for every participating department scope."""

        snapshots = await self._load_scope_snapshots(
            participants,
            all_entries,
        )

        faculty_availability = {}
        room_allocations = {}
        scheduling_constraints = {}

        for snapshot in snapshots:
            for item in snapshot.faculty_availability:
                faculty_availability[item.id] = item

            for item in snapshot.room_allocations:
                room_allocations[item.id] = item

            for item in snapshot.scheduling_constraints:
                scheduling_constraints[item.id] = item

        return (
            list(faculty_availability.values()),
            list(room_allocations.values()),
            list(scheduling_constraints.values()),
        )

    def _build_entry_candidate_input(
        self,
        moving_entry: TimetableEntry,
        snapshot,
    ):
        """Build solver input for exactly one existing timetable entry."""

        offering = next(
            (
                item
                for item in snapshot.course_offerings
                if str(item.id) == str(moving_entry.course_offering_id)
            ),
            None,
        )

        if offering is None:
            raise ValueError(
                "The selected timetable entry has no matching course offering "
                "in its generation scope."
            )

        if str(offering.section_id) != str(moving_entry.section_id):
            raise ValueError(
                "The course offering does not belong to the selected section."
            )

        if moving_entry.room_id is None:
            raise ValueError(
                "The selected class has no assigned room. "
                "Automatic room assignment is not supported for this "
                "time-only resolution."
            )

        faculty_ids = tuple(
            str(item) for item in moving_entry.faculty_ids
        )

        if len(faculty_ids) != 1:
            raise ValueError(
                "Time-only resolution currently requires exactly one "
                "assigned faculty member."
            )

        # Restrict the builder to this offering. Confirmed allocation rows
        # are excluded because this adapter uses the existing offering data.
        selected_snapshot = replace(
            snapshot,
            course_offerings=(offering,),
            confirmed_rows=(),
        )

        solver_input = self.input_builder.build(selected_snapshot)

        matching_meetings = [
            meeting
            for meeting in solver_input.meetings
            if (
                meeting.offering_id == str(moving_entry.course_offering_id)
                and meeting.section_id == str(moving_entry.section_id)
                and meeting.weekly_meeting_index == moving_entry.meeting_index
                and moving_entry.component_code
                in (
                    meeting.offering_component_code,
                    meeting.requirement_component_code,
                )
            )
        ]

        if len(matching_meetings) != 1:
            raise ValueError(
                "Could not uniquely match the timetable entry to its "
                "course-offering meeting requirement."
            )

        meeting = matching_meetings[0]
        actual_duration = (
            moving_entry.end_minute - moving_entry.start_minute
        )

        if meeting.required_duration_minutes != actual_duration:
            raise ValueError(
                "The timetable entry duration does not match its "
                "course-offering requirement."
            )

        original_room_id = str(moving_entry.room_id)

        # Keep the original faculty and room. Only weekday and time are free.
        adapted_meeting = replace(
            meeting,
            meeting_key=f"resolution:{moving_entry.id}",
            eligible_instructor_ids=faculty_ids,
            instructor_assignment_semantics="eligible_choices",
            allowed_room_ids=(original_room_id,),
            fixed_weekday=None,
            fixed_start_minute=None,
            fixed_end_minute=None,
            fixed_room_id=original_room_id,
        )

        return replace(
            solver_input,
            meetings=(adapted_meeting,),
        ), adapted_meeting.meeting_key

    def _generate_entry_candidates(
        self,
        moving_entry: TimetableEntry,
        snapshot,
    ) -> list[MeetingCandidate]:
        """Generate policy-valid candidate slots for one existing entry."""

        solver_input, meeting_key = self._build_entry_candidate_input(
            moving_entry,
            snapshot,
        )

        result = self.candidate_generator.generate(solver_input)

        candidate_set = next(
            (
                item
                for item in result.meeting_candidates
                if item.meeting_key == meeting_key
            ),
            None,
        )

        if candidate_set is None:
            return []

        original_faculty_id = str(moving_entry.faculty_ids[0])
        original_room_id = str(moving_entry.room_id)

        return [
            candidate
            for candidate in candidate_set.candidates
            if (
                candidate.instructor_id == original_faculty_id
                and candidate.room_id == original_room_id
            )
        ]

    async def _suggest_entry_slots(
        self,
        moving_entry: TimetableEntry,
        participants: list[ResolutionSessionTimetable],
        all_entries: list[TimetableEntry],
        snapshots: list | None = None,
    ) -> list[MeetingCandidate]:
        """Generate safe alternative slots for one timetable entry."""

        if snapshots is None:
            snapshots = await self._load_scope_snapshots(
                participants,
                all_entries,
            )

        matching_snapshots = [
            snapshot
            for snapshot in snapshots
            if any(
                str(section.id) == str(moving_entry.section_id)
                for section in snapshot.sections
            )
            and any(
                str(offering.id) == str(moving_entry.course_offering_id)
                for offering in snapshot.course_offerings
            )
        ]

        if len(matching_snapshots) != 1:
            raise ValueError(
                "Could not uniquely identify the selected entry's "
                "generation scope."
            )

        candidates = self._generate_entry_candidates(
            moving_entry,
            matching_snapshots[0],
        )

        available_candidates = []

        for candidate in candidates:
            new_day = Weekday(candidate.weekday)

            # Do not suggest the original slot as a resolution.
            if (
                new_day == moving_entry.day_of_week
                and candidate.start_minute == moving_entry.start_minute
                and candidate.end_minute == moving_entry.end_minute
            ):
                continue

            if self._is_slot_available(
                moving_entry,
                new_day,
                candidate.start_minute,
                candidate.end_minute,
                all_entries,
            ):
                available_candidates.append(candidate)

        return available_candidates

    async def create_suggestions(
        self,
        session_id,
        timetable_id,
        max_suggestions: int = 5,
    ) -> int:
        """Generate and persist safe suggestions for one selected timetable."""

        if not 1 <= max_suggestions <= 20:
            raise ValueError("max_suggestions must be between 1 and 20.")

        session, participants = await self._load_session(session_id)

        if session.status != ResolutionSessionStatus.OPEN:
            raise ValueError(
                "Suggestions can only be generated for an open session."
            )

        selected_participant = next(
            (
                participant
                for participant in participants
                if participant.timetable_id == timetable_id
            ),
            None,
        )

        if selected_participant is None:
            raise ValueError(
                "The selected timetable is not part of this session."
            )

        entries_by_timetable, all_entries = (
            await self._load_participant_entries(participants)
        )

        selected_entries = entries_by_timetable.get(
            str(timetable_id),
            [],
        )

        if not selected_entries:
            raise ValueError(
                "The selected timetable contains no entries."
            )

        selected_conflicts = await self._load_selected_conflicts(
            session_id,
            timetable_id,
        )

        # Map each conflicting entry to the conflicts involving it.
        conflicts_by_entry = {}

        for conflict, linked_entries in selected_conflicts:
            if conflict.status != ConflictStatus.OPEN:
                continue

            for link in linked_entries:
                conflicts_by_entry.setdefault(
                    str(link.entry_id),
                    set(),
                ).add(conflict.id)

        if not conflicts_by_entry:
            return 0

        moving_entries = [
            entry
            for entry in selected_entries
            if str(entry.id) in conflicts_by_entry
        ]

        if not moving_entries:
            return 0

        # Load the generation policies and scope data once.
        snapshots = await self._load_scope_snapshots(
            participants,
            all_entries,
        )

        proposed_moves = []

        for entry in sorted(moving_entries, key=lambda item: str(item.id)):
            candidates = await self._suggest_entry_slots(
                entry,
                participants,
                all_entries,
                snapshots,
            )

            for candidate in candidates:
                proposed_moves.append((entry, candidate))

        # Stable ordering makes the generated results reproducible.
        proposed_moves.sort(
            key=lambda item: (
                str(item[0].id),
                item[1].weekday,
                item[1].start_minute,
                item[1].end_minute,
            )
        )

        proposed_moves = proposed_moves[:max_suggestions]

        if not proposed_moves:
            return 0

        existing_options = await ResolutionOption.find(
            ResolutionOption.session_id == session_id,
            ResolutionOption.timetable_id == timetable_id,
        ).to_list()

        next_option_number = max(
            (option.option_number for option in existing_options),
            default=0,
        ) + 1

        created_count = 0

        async with self.database_manager.client.start_session() as db_session:
            async with await db_session.start_transaction():

                for index, (entry, candidate) in enumerate(
                    proposed_moves
                ):
                    option = ResolutionOption(
                        session_id=session_id,
                        timetable_id=timetable_id,
                        baseline_version_id=(
                            selected_participant.baseline_version_id
                        ),
                        option_number=next_option_number + index,
                        status=ResolutionOptionStatus.PROPOSED,
                        explanation=(
                            f"Move the class from "
                            f"{entry.day_of_week.value} "
                            f"{entry.start_minute}-{entry.end_minute} "
                            f"to {candidate.weekday} "
                            f"{candidate.start_minute}-"
                            f"{candidate.end_minute}. "
                            f"Existing faculty and room are retained."
                        ),
                    )

                    await option.insert(session=db_session)

                    # Link the suggestion to every open conflict
                    # involving this particular entry.
                    for conflict_id in sorted(
                        conflicts_by_entry[str(entry.id)],
                        key=str,
                    ):
                        link = ResolutionOptionConflict(
                            option_id=option.id,
                            conflict_id=conflict_id,
                        )
                        await link.insert(session=db_session)

                    change = ResolutionOptionChange(
                        option_id=option.id,
                        source_entry_id=entry.id,
                        operation=ChangeOperation.UPSERT,
                        new_day_of_week=Weekday(candidate.weekday),
                        new_start_minute=candidate.start_minute,
                        new_end_minute=candidate.end_minute,
                        new_room_id=entry.room_id,
                        new_faculty_ids=list(entry.faculty_ids),
                        new_resource_ids=list(entry.other_resource_ids),
                    )

                    await change.insert(session=db_session)
                    created_count += 1

        return created_count
