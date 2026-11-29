from uuid import uuid4
from beanie import PydanticObjectId

from app.models.base import Weekday
from app.models.resolution import ConflictType
from app.models.timetable import TimetableEntry
from app.services.clash_detection.detector import ClashDetector



def make_entry(
    *,
    section_id: PydanticObjectId,
    faculty_ids: list[PydanticObjectId],
    start_minute: int,
    end_minute: int,
) -> TimetableEntry:
    return TimetableEntry.model_construct(
        id=PydanticObjectId(),
        timetable_id=PydanticObjectId(),
        version_id=PydanticObjectId(),
        entry_key=uuid4(),
        course_offering_id=PydanticObjectId(),
        section_id=section_id,
        component_code="LECTURE",
        meeting_index=1,
        day_of_week=Weekday.MONDAY,
        start_minute=start_minute,
        end_minute=end_minute,
        faculty_ids=faculty_ids,
        room_id=None,
        other_resource_ids=[],
    )



def test_detects_faculty_clash():
    detector = ClashDetector()

    faculty_id = PydanticObjectId()

    first_entry = make_entry(
        section_id=PydanticObjectId(),
        faculty_ids=[faculty_id],
        start_minute=540,
        end_minute=600,
    )

    second_entry = make_entry(
        section_id=PydanticObjectId(),
        faculty_ids=[faculty_id],
        start_minute=570,
        end_minute=630,
    )

    clashes = detector.detect([first_entry, second_entry])

    faculty_clashes = [
        clash
        for clash in clashes
        if clash.conflict_type == ConflictType.FACULTY
    ]

    assert len(faculty_clashes) == 1

    clash = faculty_clashes[0]

    assert clash.start_minute == 570
    assert clash.end_minute == 600
    assert len(clash.entries) == 2

def test_detects_room_clash():
    detector = ClashDetector()
    room_id = PydanticObjectId()

    first = make_entry(
        section_id=PydanticObjectId(),
        faculty_ids=[],
        start_minute=540,
        end_minute=600,
    )
    second = make_entry(
        section_id=PydanticObjectId(),
        faculty_ids=[],
        start_minute=570,
        end_minute=630,
    )

    first.room_id = room_id
    second.room_id = room_id

    clashes = detector.detect([first, second])

    assert any(
        clash.conflict_type == ConflictType.ROOM
        for clash in clashes
    )


def test_detects_section_clash():
    detector = ClashDetector()
    section_id = PydanticObjectId()

    first = make_entry(
        section_id=section_id,
        faculty_ids=[],
        start_minute=540,
        end_minute=600,
    )
    second = make_entry(
        section_id=section_id,
        faculty_ids=[],
        start_minute=570,
        end_minute=630,
    )

    clashes = detector.detect([first, second])

    assert any(
        clash.conflict_type == ConflictType.SECTION
        for clash in clashes
    )


def test_detects_shared_resource_clash():
    detector = ClashDetector()
    resource_id = PydanticObjectId()

    first = make_entry(
        section_id=PydanticObjectId(),
        faculty_ids=[],
        start_minute=540,
        end_minute=600,
    )
    second = make_entry(
        section_id=PydanticObjectId(),
        faculty_ids=[],
        start_minute=570,
        end_minute=630,
    )

    first.other_resource_ids = [resource_id]
    second.other_resource_ids = [resource_id]

    clashes = detector.detect([first, second])

    assert any(
        clash.conflict_type == ConflictType.RESOURCE
        for clash in clashes
    )


def test_adjacent_classes_do_not_clash():
    detector = ClashDetector()
    faculty_id = PydanticObjectId()

    first = make_entry(
        section_id=PydanticObjectId(),
        faculty_ids=[faculty_id],
        start_minute=540,
        end_minute=600,
    )
    second = make_entry(
        section_id=PydanticObjectId(),
        faculty_ids=[faculty_id],
        start_minute=600,
        end_minute=660,
    )

    clashes = detector.detect([first, second])

    assert clashes == []

def test_detects_faculty_clash_across_different_timetables():
    detector = ClashDetector()
    faculty_id = PydanticObjectId()

    first = make_entry(
        section_id=PydanticObjectId(),
        faculty_ids=[faculty_id],
        start_minute=540,
        end_minute=600,
    )

    second = make_entry(
        section_id=PydanticObjectId(),
        faculty_ids=[faculty_id],
        start_minute=570,
        end_minute=630,
    )

    # These entries belong to different timetables.
    assert first.timetable_id != second.timetable_id

    clashes = detector.detect([first, second])

    faculty_clashes = [
        clash for clash in clashes
        if clash.conflict_type == ConflictType.FACULTY
    ]

    assert len(faculty_clashes) == 1
    assert faculty_clashes[0].start_minute == 570
    assert faculty_clashes[0].end_minute == 600
