
from types import SimpleNamespace
from datetime import datetime
from uuid import uuid4

import pytest
from beanie import PydanticObjectId

from app.models.base import Weekday
from app.models.resolution import (
    ConflictStatus,
    ConflictType,
    InclusionType,
    ResolutionConflict,
    ResolutionConflictEntry,
    ResolutionSession,
    ResolutionSessionStatus,
    ResolutionSessionTimetable,
)
from app.models.timetable import (
    Timetable,
    TimetableEntry,
    TimetableVersion,
)
from app.services.clash_detection.session import (
    ClashDetectionSessionService,
)


class FakeTransaction:
    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False


class FakeDatabaseSession:
    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def start_transaction(self):
        return FakeTransaction()


class FakeClient:
    def start_session(self):
        return FakeDatabaseSession()


class FakeLoader:
    def __init__(self, versions):
        self.versions = versions

    async def load_version(self, version_id):
        return self.versions[version_id]


def make_entry(timetable_id, version_id, faculty_id):
    return TimetableEntry.model_construct(
        id=PydanticObjectId(),
        timetable_id=timetable_id,
        version_id=version_id,
        entry_key=uuid4(),
        course_offering_id=PydanticObjectId(),
        section_id=PydanticObjectId(),
        component_code="LECTURE",
        meeting_index=1,
        day_of_week=Weekday.MONDAY,
        start_minute=540,
        end_minute=600,
        faculty_ids=[faculty_id],
        room_id=None,
        other_resource_ids=[],
    )


@pytest.mark.anyio
async def test_session_saves_cross_timetable_conflicts(monkeypatch):
    saved_sessions = []
    saved_participants = []
    saved_conflicts = []
    saved_conflict_entries = []

    async def save_session(self, session=None):
        saved_sessions.append(self)
        return self

    async def save_participant(self, session=None):
        saved_participants.append(self)
        return self

    async def save_conflict(self, session=None):
        saved_conflicts.append(self)
        return self

    async def save_conflict_entry(self, session=None):
        saved_conflict_entries.append(self)
        return self

    monkeypatch.setattr(ResolutionSession, "insert", save_session)
    monkeypatch.setattr(
        ResolutionSessionTimetable, "insert", save_participant
    )
    monkeypatch.setattr(ResolutionConflict, "insert", save_conflict)
    monkeypatch.setattr(
        ResolutionConflictEntry, "insert", save_conflict_entry
    )

    for document_model in (
        ResolutionSessionTimetable,
        ResolutionConflict,
        ResolutionConflictEntry,
    ):
        monkeypatch.setattr(
            document_model,
            "get_pymongo_collection",
            classmethod(lambda cls: None),
        )

    term_id = PydanticObjectId()
    faculty_id = PydanticObjectId()

    timetable1_id = PydanticObjectId()
    timetable2_id = PydanticObjectId()

    version1_id = PydanticObjectId()
    version2_id = PydanticObjectId()

    timetable1 = Timetable.model_construct(
        id=timetable1_id,
        academic_term_id=term_id,
    )
    timetable2 = Timetable.model_construct(
        id=timetable2_id,
        academic_term_id=term_id,
    )

    version1 = TimetableVersion.model_construct(id=version1_id)
    version2 = TimetableVersion.model_construct(id=version2_id)

    entry1 = make_entry(timetable1_id, version1_id, faculty_id)
    entry2 = make_entry(timetable2_id, version2_id, faculty_id)

    versions = {
        version1_id: (timetable1, version1, [entry1]),
        version2_id: (timetable2, version2, [entry2]),
    }

    database_manager = SimpleNamespace(client=FakeClient())

    service = ClashDetectionSessionService(database_manager)
    service.loader = FakeLoader(versions)

    result = await service.create_session(
        [version1_id, version2_id],
        name="Cross-department clash test",
    )

    assert result is saved_sessions[0]
    assert len(saved_sessions) == 1

    assert len(saved_participants) == 2
    assert all(not item.modifiable for item in saved_participants)

    assert len(saved_conflicts) == 1
    assert len(saved_conflict_entries) == 2

    assert saved_conflicts[0].resource_type == "faculty"


@pytest.mark.anyio
async def test_get_report_returns_session_participants_and_links(monkeypatch):
    session_id = PydanticObjectId()
    timetable_id = PydanticObjectId()
    version_id = PydanticObjectId()
    conflict_id = PydanticObjectId()
    entry_id = PydanticObjectId()

    session = ResolutionSession.model_construct(
        id=session_id,
        name="Report",
        status=ResolutionSessionStatus.OPEN,
        created_at=datetime.now(),
    )
    participant = ResolutionSessionTimetable.model_construct(
        session_id=session_id,
        timetable_id=timetable_id,
        baseline_version_id=version_id,
        academic_term_id=PydanticObjectId(),
        inclusion_type=InclusionType.EXPLICIT,
        modifiable=False,
    )
    conflict = ResolutionConflict.model_construct(
        id=conflict_id,
        session_id=session_id,
        conflict_key="faculty:test",
        conflict_type=ConflictType.FACULTY,
        resource_type="faculty",
        resource_id=PydanticObjectId(),
        status=ConflictStatus.OPEN,
        day_of_week=Weekday.MONDAY,
        start_minute=540,
        end_minute=600,
        severity="error",
        description="Faculty overlap",
    )
    link = ResolutionConflictEntry.model_construct(
        conflict_id=conflict_id,
        session_id=session_id,
        timetable_id=timetable_id,
        version_id=version_id,
        entry_id=entry_id,
    )

    class Cursor:
        def __init__(self, items):
            self.items = items

        async def to_list(self, length=None):
            return self.items

    async def fake_get(cls, _id):
        return session if _id == session_id else None

    monkeypatch.setattr(ResolutionSession, "get", classmethod(fake_get))
    monkeypatch.setattr(
        ResolutionSessionTimetable,
        "find",
        lambda *_args: Cursor([participant]),
    )
    monkeypatch.setattr(
        ResolutionConflict,
        "find",
        lambda *_args: Cursor([conflict]),
    )
    monkeypatch.setattr(
        ResolutionConflictEntry,
        "find",
        lambda *_args: Cursor([link]),
    )
    for document_model, items in (
        (ResolutionSessionTimetable, [participant]),
        (ResolutionConflict, [conflict]),
        (ResolutionConflictEntry, [link]),
    ):
        collection = SimpleNamespace(
            find=lambda _query, _items=items: Cursor(
                [
                    item.model_dump(by_alias=True)
                    for item in _items
                ]
            )
        )
        monkeypatch.setattr(
            document_model,
            "get_pymongo_collection",
            classmethod(lambda cls, _collection=collection: _collection),
        )

    service = ClashDetectionSessionService(SimpleNamespace(client=FakeClient()))
    result_session, participants, conflicts, entries = await service.get_report(
        session_id
    )

    assert result_session is session
    assert participants == [participant]
    assert conflicts == [conflict]
    assert entries[conflict_id] == [link]
