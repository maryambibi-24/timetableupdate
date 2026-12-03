
"""MongoDB staging integration tests for clash detection."""

from datetime import date
from uuid import uuid4
from types import SimpleNamespace
import pytest
from beanie import PydanticObjectId

from app.models.base import ScopeType, Weekday
from app.models.catalog import AcademicTerm
from app.models.resolution import (
    ConflictType,
    ResolutionConflict,
    ResolutionConflictEntry,
    ResolutionSessionTimetable,
)
from app.models.timetable import (
    Timetable,
    TimetableEntry,
    TimetableOrigin,
    TimetableVersion,
    VersionChangeType,
)
from app.services.generation.off_day_adjustment import (
    compute_timetable_entries_sha256,
)


pytestmark = pytest.mark.mongodb_integration


def test_staging_persists_clash_detection_session(mongo_staging):
    suffix = uuid4().hex

    # 1. Create an academic term.
    term = mongo_staging.insert_model_document(
        AcademicTerm,
        {
            "code": f"TEST-{suffix}",
            "name": "Clash Detection Integration Test",
            "start_date": date(2026, 1, 1),
            "end_date": date(2026, 6, 30),
            "timezone": "UTC",
        },
    )

    # 2. Create a timetable.
    timetable = mongo_staging.insert_model_document(
        Timetable,
        {
            "timetable_code": f"TTO-{suffix}",
            "name": "Clash Detection Integration Test",
            "origin_type": TimetableOrigin.GENERATED,
            "academic_term_id": term.id,
            "scope_type": ScopeType.DEPARTMENT,
            "scope_id": PydanticObjectId(),
        },
    )

   # 3. Prepare two entries with the same faculty member.
    # Their Monday timings overlap from 9:30 to 10:00.
    faculty_id = PydanticObjectId()

    entry_rows = [
        {
            "timetable_id": timetable.id,
            "entry_key": uuid4(),
            "course_offering_id": PydanticObjectId(),
            "section_id": PydanticObjectId(),
            "component_code": "LECTURE",
            "meeting_index": 1,
            "day_of_week": Weekday.MONDAY,
            "start_minute": 540,
            "end_minute": 600,
            "faculty_ids": [faculty_id],
            "room_id": None,
            "other_resource_ids": [],
        },
        {
            "timetable_id": timetable.id,
            "entry_key": uuid4(),
            "course_offering_id": PydanticObjectId(),
            "section_id": PydanticObjectId(),
            "component_code": "LECTURE",
            "meeting_index": 1,
            "day_of_week": Weekday.MONDAY,
            "start_minute": 570,
            "end_minute": 630,
            "faculty_ids": [faculty_id],
            "room_id": None,
            "other_resource_ids": [],
        },
    ]

    # 4. Calculate the snapshot hash without directly constructing
    # restricted Beanie models.
    hash_entries = [
        SimpleNamespace(
            **{
                **row,
                "version_id": PydanticObjectId(),
                "semester_number": None,
                "delivery_mode": None,
                "resource_snapshots": [],
                "notes": None,
            }
        )
        for row in entry_rows
    ]

    snapshot_hash = compute_timetable_entries_sha256(hash_entries)

    version = mongo_staging.insert_model_document(
        TimetableVersion,
        {
            "timetable_id": timetable.id,
            "version_number": 1,
            "change_type": VersionChangeType.GENERATED,
            "entry_count": len(entry_rows),
            "snapshot_hash": snapshot_hash,
            "snapshot_schema_version": 1,
        },
    )

    # 5. Insert validated entries using the actual version ID.
    saved_entry_ids = []

    for row in entry_rows:
        entry_fields = {
            **row,
            "version_id": version.id,
        }

        saved_entry = mongo_staging.insert_model_document(
            TimetableEntry,
            entry_fields,
        )
        saved_entry_ids.append(saved_entry.id)
 

    # 6. Run the real clash-detection session service.
    session = mongo_staging.run_clash_detection_service(
        "create_session",
        version_ids=[version.id],
        name="Clash Detection Integration Test",
    )

    # 7. Read the records back from the staging database.
    session_document = mongo_staging.get_document(
        "resolution_sessions",
        session.id,
    )

    participants = mongo_staging.find_owned_documents(
        ResolutionSessionTimetable.Settings.name,
        {"session_id": session.id},
    )

    conflicts = mongo_staging.find_owned_documents(
        ResolutionConflict.Settings.name,
        {"session_id": session.id},
    )

    conflict_entries = mongo_staging.find_owned_documents(
        ResolutionConflictEntry.Settings.name,
        {"session_id": session.id},
    )

    # 8. Verify that all expected records were persisted.
    assert session_document is not None
    assert len(participants) == 1
    assert len(conflicts) == 1
    assert len(conflict_entries) == 2

    # Verify the detected conflict.
    conflict = conflicts[0]

    assert conflict["conflict_type"] == ConflictType.FACULTY.value
    assert conflict["resource_type"] == "faculty"
    assert conflict["resource_id"] == faculty_id
    assert conflict["start_minute"] == 570
    assert conflict["end_minute"] == 600

    # Verify both entries are linked to the same conflict.
    assert {
        item["entry_id"] for item in conflict_entries
    } == set(saved_entry_ids)

    assert all(
        item["conflict_id"] == conflict["_id"]
        for item in conflict_entries
    )
