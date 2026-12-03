import pytest

from app.models.resolution import ResolutionSessionStatus
import asyncio
from dataclasses import dataclass
from types import SimpleNamespace
from uuid import uuid4

from beanie import PydanticObjectId

from app.core.config import Settings
from app.database.connection import DatabaseManager
from app.models.base import Weekday
from app.models.timetable import TimetableEntry
from app.services.clash_resolution.service import ClashResolutionService
from app.services.generation.solver.candidates import MeetingCandidate
from app.services.generation.solver.input import (
    ClassMeetingInput,
    RoomRequirementsInput,
    GenerationSolverInput,
    SectionInput,
    FacultyInput,
    RoomInput,
    RoomAllocationInput,
    SchedulingConstraintInput,
)
from datetime import date


def make_entry(
    *,
    section_id=None,
    faculty_ids=None,
    room_id=None,
    other_resource_ids=None,
    day=Weekday.MONDAY,
    start=540,
    end=600,
):
    return TimetableEntry.model_construct(
        id=PydanticObjectId(),
        timetable_id=PydanticObjectId(),
        version_id=PydanticObjectId(),
        entry_key=uuid4(),
        course_offering_id=PydanticObjectId(),
        section_id=section_id or PydanticObjectId(),
        component_code="LECTURE",
        meeting_index=1,
        day_of_week=day,
        start_minute=start,
        end_minute=end,
        faculty_ids=faculty_ids or [],
        room_id=room_id,
        other_resource_ids=other_resource_ids or [],
    )


def make_service():
    return ClashResolutionService(DatabaseManager(Settings()))


def test_accepts_free_slot():
    service = make_service()

    moving = make_entry()
    existing = make_entry(start=600, end=660)

    assert service._is_slot_available(
        moving,
        Weekday.MONDAY,
        660,
        720,
        [moving, existing],
    )


def test_rejects_faculty_clash():
    service = make_service()

    faculty_id = PydanticObjectId()
    moving = make_entry(faculty_ids=[faculty_id])
    existing = make_entry(faculty_ids=[faculty_id])

    assert not service._is_slot_available(
        moving,
        Weekday.MONDAY,
        570,
        630,
        [moving, existing],
    )


def test_rejects_room_clash():
    service = make_service()

    room_id = PydanticObjectId()
    moving = make_entry(room_id=room_id)
    existing = make_entry(room_id=room_id)

    assert not service._is_slot_available(
        moving,
        Weekday.MONDAY,
        570,
        630,
        [moving, existing],
    )


def test_rejects_section_clash():
    service = make_service()

    section_id = PydanticObjectId()
    moving = make_entry(section_id=section_id)
    existing = make_entry(section_id=section_id)

    assert not service._is_slot_available(
        moving,
        Weekday.MONDAY,
        570,
        630,
        [moving, existing],
    )


def test_rejects_shared_resource_clash():
    service = make_service()

    resource_id = PydanticObjectId()
    moving = make_entry(other_resource_ids=[resource_id])
    existing = make_entry(other_resource_ids=[resource_id])

    assert not service._is_slot_available(
        moving,
        Weekday.MONDAY,
        570,
        630,
        [moving, existing],
    )


def make_candidate(moving, day, start, end):
    return MeetingCandidate(
        meeting_key="test-meeting",
        weekday=day.value,
        start_minute=start,
        end_minute=end,
        instructor_id=str(moving.faculty_ids[0]),
        room_id=str(moving.room_id),
    )


def make_snapshot(moving):
    return SimpleNamespace(
        sections=[SimpleNamespace(id=moving.section_id)],
        course_offerings=[
            SimpleNamespace(id=moving.course_offering_id)
        ],
    )


def test_suggest_entry_slots_excludes_original_slot(monkeypatch):
    service = make_service()

    moving = make_entry(
        faculty_ids=[PydanticObjectId()],
        room_id=PydanticObjectId(),
    )

    candidates = [
        make_candidate(
            moving, Weekday.MONDAY, 540, 600
        ),
        make_candidate(
            moving, Weekday.TUESDAY, 540, 600
        ),
    ]

    monkeypatch.setattr(
        service,
        "_generate_entry_candidates",
        lambda entry, snapshot: candidates,
    )

    result = asyncio.run(
        service._suggest_entry_slots(
            moving,
            [],
            [moving],
            snapshots=[make_snapshot(moving)],
        )
    )

    assert len(result) == 1
    assert result[0].weekday == Weekday.TUESDAY.value


def test_suggest_entry_slots_rejects_cross_timetable_clash(monkeypatch):
    service = make_service()

    faculty_id = PydanticObjectId()
    room_id = PydanticObjectId()

    moving = make_entry(
        faculty_ids=[faculty_id],
        room_id=room_id,
    )

    other_timetable_entry = make_entry(
        faculty_ids=[faculty_id],
        room_id=PydanticObjectId(),
        day=Weekday.TUESDAY,
        start=540,
        end=600,
    )

    candidates = [
        make_candidate(
            moving, Weekday.TUESDAY, 540, 600
        ),
        make_candidate(
            moving, Weekday.WEDNESDAY, 540, 600
        ),
    ]

    monkeypatch.setattr(
        service,
        "_generate_entry_candidates",
        lambda entry, snapshot: candidates,
    )

    result = asyncio.run(
        service._suggest_entry_slots(
            moving,
            [],
            [moving, other_timetable_entry],
            snapshots=[make_snapshot(moving)],
        )
    )

    assert len(result) == 1
    assert result[0].weekday == Weekday.WEDNESDAY.value


@dataclass(frozen=True)
class FakeGenerationSnapshot:
    course_offerings: tuple
    confirmed_rows: tuple = ()


@dataclass(frozen=True)
class FakeSolverInput:
    meetings: tuple


def test_build_entry_candidate_input_preserves_original_resources(monkeypatch):
    service = make_service()

    faculty_id = PydanticObjectId()
    room_id = PydanticObjectId()

    moving = make_entry(
        faculty_ids=[faculty_id],
        room_id=room_id,
        start=540,
        end=600,
    )

    offering = SimpleNamespace(
        id=moving.course_offering_id,
        section_id=moving.section_id,
    )

    meeting = ClassMeetingInput(
        meeting_key="original-meeting",
        offering_id=str(moving.course_offering_id),
        section_id=str(moving.section_id),
        course_id=str(PydanticObjectId()),
        offering_component_code="LECTURE",
        requirement_component_code="LECTURE",
        requirement_index=0,
        weekly_meeting_index=1,
        required_duration_minutes=60,
        eligible_instructor_ids=(str(faculty_id),),
        instructor_assignment_semantics=(
            "unresolved_offering_instructor_assignment"
        ),
        room_requirements=RoomRequirementsInput(
            allowed_room_types=(),
            required_room_type=None,
            required_features=(),
            expected_enrollment=30,
            enrollment_source="test",
        ),
    )

    snapshot = FakeGenerationSnapshot(
        course_offerings=(offering,),
    )

    monkeypatch.setattr(
        service.input_builder,
        "build",
        lambda selected_snapshot: FakeSolverInput(
            meetings=(meeting,)
        ),
    )

    solver_input, meeting_key = service._build_entry_candidate_input(
        moving,
        snapshot,
    )

    adapted = solver_input.meetings[0]

    assert len(solver_input.meetings) == 1
    assert meeting_key == f"resolution:{moving.id}"

    assert adapted.eligible_instructor_ids == (str(faculty_id),)
    assert adapted.instructor_assignment_semantics == "eligible_choices"

    assert adapted.allowed_room_ids == (str(room_id),)
    assert adapted.fixed_room_id == str(room_id)

    assert adapted.fixed_weekday is None
    assert adapted.fixed_start_minute is None
    assert adapted.fixed_end_minute is None

    assert adapted.required_duration_minutes == 60
    assert adapted.weekly_meeting_index == moving.meeting_index
def test_generate_entry_candidates_uses_generator_and_preserves_resources(
    monkeypatch,
):
    service = make_service()

    faculty_id = PydanticObjectId()
    room_id = PydanticObjectId()

    moving = make_entry(
        faculty_ids=[faculty_id],
        room_id=room_id,
    )

    meeting_key = f"resolution:{moving.id}"

    solver_input = SimpleNamespace(meetings=())

    # Three candidates: one valid, one with another teacher,
    # and one with another room.
    valid_candidate = MeetingCandidate(
        meeting_key=meeting_key,
        weekday=Weekday.TUESDAY.value,
        start_minute=540,
        end_minute=600,
        instructor_id=str(faculty_id),
        room_id=str(room_id),
    )

    wrong_faculty_candidate = MeetingCandidate(
        meeting_key=meeting_key,
        weekday=Weekday.WEDNESDAY.value,
        start_minute=540,
        end_minute=600,
        instructor_id=str(PydanticObjectId()),
        room_id=str(room_id),
    )

    wrong_room_candidate = MeetingCandidate(
        meeting_key=meeting_key,
        weekday=Weekday.THURSDAY.value,
        start_minute=540,
        end_minute=600,
        instructor_id=str(faculty_id),
        room_id=str(PydanticObjectId()),
    )

    generator_result = SimpleNamespace(
        meeting_candidates=[
            SimpleNamespace(
                meeting_key=meeting_key,
                candidates=[
                    valid_candidate,
                    wrong_faculty_candidate,
                    wrong_room_candidate,
                ],
            )
        ]
    )

    monkeypatch.setattr(
        service,
        "_build_entry_candidate_input",
        lambda entry, snapshot: (solver_input, meeting_key),
    )

    received_inputs = []

    def fake_generate(received_input):
        received_inputs.append(received_input)
        return generator_result

    monkeypatch.setattr(
        service.candidate_generator,
        "generate",
        fake_generate,
    )

    result = service._generate_entry_candidates(
        moving,
        SimpleNamespace(),
    )

    assert received_inputs == [solver_input]
    assert len(result) == 1
    assert result[0] == valid_candidate
def test_generate_entry_candidates_with_real_generator(monkeypatch):
    service = make_service()

    faculty_id = PydanticObjectId()
    room_id = PydanticObjectId()
    department_id = PydanticObjectId()
    term_id = PydanticObjectId()
    program_id = PydanticObjectId()
    course_id = PydanticObjectId()

    moving = make_entry(
        faculty_ids=[faculty_id],
        room_id=room_id,
        start=540,
        end=600,
    )

    meeting_key = f"resolution:{moving.id}"

    meeting = ClassMeetingInput(
        meeting_key=meeting_key,
        offering_id=str(moving.course_offering_id),
        section_id=str(moving.section_id),
        course_id=str(course_id),
        offering_component_code="LECTURE",
        requirement_component_code="LECTURE",
        requirement_index=0,
        weekly_meeting_index=1,
        required_duration_minutes=60,
        eligible_instructor_ids=(str(faculty_id),),
        instructor_assignment_semantics="eligible_choices",
        room_requirements=RoomRequirementsInput(
            allowed_room_types=(),
            required_room_type=None,
            required_features=(),
            expected_enrollment=30,
            enrollment_source="test",
        ),
        semester_number=1,
        allowed_room_ids=(str(room_id),),
        fixed_room_id=str(room_id),
    )

    solver_input = GenerationSolverInput(
        department_id=str(department_id),
        academic_term_id=str(term_id),
        academic_term_timezone="Asia/Karachi",
        academic_term_start_date=date(2026, 1, 1),
        academic_term_end_date=date(2026, 12, 31),
        semester_number=1,
        sections=(
            SectionInput(
                section_id=str(moving.section_id),
                program_id=str(program_id),
                academic_term_id=str(term_id),
                semester_number=1,
                section_code="CS-A",
                is_active=True,
                student_count=30,
            ),
        ),
        meetings=(meeting,),
        faculty=(
            FacultyInput(
                faculty_id=str(faculty_id),
                employee_code="TEST-001",
                department_id=str(department_id),
                eligible_course_ids=None,
                is_active=True,
            ),
        ),
        rooms=(
            RoomInput(
                room_id=str(room_id),
                room_code="ROOM-101",
                room_type="classroom",
                capacity=40,
                default_allocation_policy="shared",
                department_id=str(department_id),
                is_active=True,
                features=(),
            ),
        ),
        room_allocations=(
            RoomAllocationInput(
                allocation_id="allocation-1",
                room_id=str(room_id),
                academic_term_id=str(term_id),
                allocation_key="allocation-1",
                scope_key="institution",
                allocation_policy="shared",
                weekdays=("tuesday", "wednesday"),
                start_minute=540,
                end_minute=660,
                status="active",
                department_id=None,
                allowed_department_ids=(str(department_id),),
                allowed_semester_numbers=(1,),
                allowed_section_ids=(str(moving.section_id),),
                effective_start_date=None,
                effective_end_date=None,
            ),
        ),
        faculty_availability=(),
        scheduling_constraints=(
            SchedulingConstraintInput(
                constraint_id="operating-hours",
                constraint_code="OPERATING_HOURS",
                scope_type="institution",
                scope_key="institution",
                scope_id=None,
                kind="operating_hours",
                strength="hard",
                parameters={
                    "weekdays": ["tuesday", "wednesday"],
                    "start_minute": 540,
                    "end_minute": 660,
                },
                weight=None,
                effective_term_id=str(term_id),
                faculty_availability_default=None,
                status="active",
            ),
            SchedulingConstraintInput(
                constraint_id="slot-granularity",
                constraint_code="SLOT_GRANULARITY",
                scope_type="institution",
                scope_key="institution",
                scope_id=None,
                kind="slot_granularity",
                strength="hard",
                parameters={
                    "granularity_minutes": 60,
                },
                weight=None,
                effective_term_id=str(term_id),
                faculty_availability_default=None,
                status="active",
            ),
        ),
        faculty_availability_default="available_unless_blocked",
        policy_snapshot={},
        scope_revisions=(),
        snapshot_hash="test-snapshot",
        semester_numbers=(1,),
    )

    # Use the real candidate generator.
    # Only the input-building step is bypassed.
    monkeypatch.setattr(
        service,
        "_build_entry_candidate_input",
        lambda entry, snapshot: (solver_input, meeting_key),
    )

    result = service._generate_entry_candidates(
        moving,
        SimpleNamespace(),
    )

    # Two weekdays, with two valid starting times each.
    assert len(result) == 4

    assert {item.weekday for item in result} == {
        Weekday.TUESDAY.value,
        Weekday.WEDNESDAY.value,
    }

    assert {item.start_minute for item in result} == {
        540,
        600,
    }

    # Original faculty and room must be preserved.
    assert all(
        item.instructor_id == str(faculty_id)
        for item in result
    )

    assert all(
        item.room_id == str(room_id)
        for item in result
    )

def test_create_suggestions_rejects_invalid_max_suggestions():
    service = make_service()

    with pytest.raises(ValueError, match="between 1 and 20"):
        asyncio.run(
            service.create_suggestions(
                session_id=PydanticObjectId(),
                timetable_id=PydanticObjectId(),
                max_suggestions=0,
            )
        )


def test_create_suggestions_rejects_closed_session(monkeypatch):
    service = make_service()

    session = SimpleNamespace(
        status=ResolutionSessionStatus.CANCELLED
    )
    timetable_id = PydanticObjectId()
    participant = SimpleNamespace(
        timetable_id=timetable_id
    )

    async def fake_load_session(session_id):
        return session, [participant]

    monkeypatch.setattr(
        service,
        "_load_session",
        fake_load_session,
    )

    with pytest.raises(
        ValueError,
        match="open session",
    ):
        asyncio.run(
            service.create_suggestions(
                session_id=PydanticObjectId(),
                timetable_id=timetable_id,
            )
        )


def test_create_suggestions_rejects_unselected_timetable(monkeypatch):
    service = make_service()

    session = SimpleNamespace(
        status=ResolutionSessionStatus.OPEN
    )

    participant = SimpleNamespace(
        timetable_id=PydanticObjectId()
    )

    async def fake_load_session(session_id):
        return session, [participant]

    monkeypatch.setattr(
        service,
        "_load_session",
        fake_load_session,
    )

    with pytest.raises(
        ValueError,
        match="not part of this session",
    ):
        asyncio.run(
            service.create_suggestions(
                session_id=PydanticObjectId(),
                timetable_id=PydanticObjectId(),
            )
        )


def test_create_suggestions_returns_zero_without_open_conflicts(
    monkeypatch,
):
    service = make_service()

    session_id = PydanticObjectId()
    timetable_id = PydanticObjectId()
    baseline_version_id = PydanticObjectId()

    session = SimpleNamespace(
        status=ResolutionSessionStatus.OPEN
    )

    participant = SimpleNamespace(
        timetable_id=timetable_id,
        baseline_version_id=baseline_version_id,
    )

    entry = make_entry()

    entries_by_timetable = {
        str(timetable_id): [entry]
    }

    async def fake_load_session(requested_session_id):
        return session, [participant]

    async def fake_load_participant_entries(participants):
        return entries_by_timetable, [entry]

    async def fake_load_selected_conflicts(
        requested_session_id,
        requested_timetable_id,
    ):
        return []

    monkeypatch.setattr(
        service,
        "_load_session",
        fake_load_session,
    )

    monkeypatch.setattr(
        service,
        "_load_participant_entries",
        fake_load_participant_entries,
    )

    monkeypatch.setattr(
        service,
        "_load_selected_conflicts",
        fake_load_selected_conflicts,
    )

    result = asyncio.run(
        service.create_suggestions(
            session_id=session_id,
            timetable_id=timetable_id,
        )
    )

    assert result == 0
