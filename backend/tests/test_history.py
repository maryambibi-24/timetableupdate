import asyncio
from uuid import uuid4

import pytest
from beanie import PydanticObjectId

from app.core.config import Settings
from app.database.connection import DatabaseManager
from app.models.base import Weekday
from app.models.timetable import TimetableEntry
from app.services.history import TimetableHistoryService


def make_entry(
    *,
    timetable_id=None,
    version_id=None,
    entry_key=None,
    day=Weekday.MONDAY,
    start=540,
    end=600,
    room_id=None,
    faculty_ids=None,
):
    return TimetableEntry.model_construct(
        id=PydanticObjectId(),
        timetable_id=timetable_id or PydanticObjectId(),
        version_id=version_id or PydanticObjectId(),
        entry_key=entry_key or uuid4(),
        course_offering_id=PydanticObjectId(),
        section_id=PydanticObjectId(),
        component_code="LECTURE",
        semester_number=1,
        meeting_index=1,
        day_of_week=day,
        start_minute=start,
        end_minute=end,
        faculty_ids=faculty_ids or [],
        room_id=room_id,
        other_resource_ids=[],
        delivery_mode=None,
        resource_snapshots=[],
        notes=None,
    )


def make_service():
    return TimetableHistoryService(DatabaseManager(Settings()))


def test_history_compare_detects_added_removed_and_modified_entries():
    shared_key = uuid4()
    shared_offering = PydanticObjectId()
    shared_section = PydanticObjectId()
    before = [
        make_entry(entry_key=shared_key, day=Weekday.MONDAY),
        make_entry(entry_key=uuid4()),
    ]
    before[0].course_offering_id = shared_offering
    before[0].section_id = shared_section
    after = [
        make_entry(entry_key=shared_key, day=Weekday.TUESDAY),
        make_entry(entry_key=uuid4()),
    ]
    after[0].course_offering_id = shared_offering
    after[0].section_id = shared_section

    added, removed, modified = make_service().compare_entries(before, after)

    assert len(added) == 1
    assert len(removed) == 1
    assert len(modified) == 1
    assert "day_of_week" in modified[0].changed_fields


def test_history_compare_detects_faculty_and_room_changes():
    key = uuid4()
    old_faculty = PydanticObjectId()
    new_faculty = PydanticObjectId()
    old_room = PydanticObjectId()
    new_room = PydanticObjectId()
    shared_offering = PydanticObjectId()
    shared_section = PydanticObjectId()
    before = [
        make_entry(
            entry_key=key,
            faculty_ids=[old_faculty],
            room_id=old_room,
        )
    ]
    before[0].course_offering_id = shared_offering
    before[0].section_id = shared_section
    after = [
        make_entry(
            entry_key=key,
            faculty_ids=[new_faculty],
            room_id=new_room,
        )
    ]
    after[0].course_offering_id = shared_offering
    after[0].section_id = shared_section

    added, removed, modified = make_service().compare_entries(before, after)

    assert added == []
    assert removed == []
    assert "faculty_ids" in modified[0].changed_fields
    assert "room_id" in modified[0].changed_fields


@pytest.mark.anyio
async def test_history_rejects_restore_for_wrong_timetable(monkeypatch):
    timetable_id = PydanticObjectId()
    other_timetable_id = PydanticObjectId()
    source_id = PydanticObjectId()

    timetable = type(
        "FakeTimetable",
        (),
        {"id": timetable_id, "current_version_id": PydanticObjectId()},
    )()
    source = type(
        "FakeVersion",
        (),
        {"id": source_id, "timetable_id": other_timetable_id},
    )()

    async def fake_get_timetable(cls, _id):
        return timetable

    async def fake_get_source(cls, _id):
        return source

    monkeypatch.setattr(
        type(make_service()),
        "_entries_for_version",
        lambda *_args: asyncio.sleep(0, result=[]),
    )
    monkeypatch.setattr(
        __import__("app.models.timetable", fromlist=["Timetable"]).Timetable,
        "get",
        classmethod(fake_get_timetable),
    )
    monkeypatch.setattr(
        __import__("app.models.timetable", fromlist=["TimetableVersion"]).TimetableVersion,
        "get",
        classmethod(fake_get_source),
    )

    service = make_service()
    with pytest.raises(Exception, match="does not belong"):
        await service.restore_version(timetable_id, source_id)
