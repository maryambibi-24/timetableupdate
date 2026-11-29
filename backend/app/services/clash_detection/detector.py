
"""Detect overlapping timetable entries across multiple timetables."""

from dataclasses import dataclass
from typing import Iterable

from beanie import PydanticObjectId

from app.models.resolution import ConflictType
from app.models.timetable import TimetableEntry
from app.models.base import Weekday


@dataclass(frozen=True)
class DetectedClash:
    """Represents one detected overlap between two timetable entries."""

    conflict_key: str
    conflict_type: ConflictType
    resource_type: str
    resource_id: PydanticObjectId
    day_of_week: Weekday
    start_minute: int
    end_minute: int
    entries: tuple[TimetableEntry, TimetableEntry]
    description: str
    severity: str = "error"


class ClashDetector:
    """Detects faculty, room, section, and shared-resource clashes."""

    def detect(
        self,
        entries: Iterable[TimetableEntry],
    ) -> list[DetectedClash]:
        """Return every overlapping pair of entries sharing a resource."""

        resource_groups = {}

        for entry in entries:
            # Section clashes
            self._add_to_group(
                resource_groups,
                ConflictType.SECTION,
                "section",
                entry.section_id,
                entry,
            )

            # Faculty clashes
            for faculty_id in set(entry.faculty_ids):
                self._add_to_group(
                    resource_groups,
                    ConflictType.FACULTY,
                    "faculty",
                    faculty_id,
                    entry,
                )

            # Room clashes
            if entry.room_id is not None:
                self._add_to_group(
                    resource_groups,
                    ConflictType.ROOM,
                    "room",
                    entry.room_id,
                    entry,
                )

            # Shared-resource clashes
            for resource_id in set(entry.other_resource_ids):
                self._add_to_group(
                    resource_groups,
                    ConflictType.RESOURCE,
                    "shared_resource",
                    resource_id,
                    entry,
                )

        findings = []

        for (
            conflict_type,
            resource_type,
            resource_id,
            day,
        ), grouped_entries in resource_groups.items():

            findings.extend(
                self._find_overlaps(
                    grouped_entries,
                    conflict_type,
                    resource_type,
                    resource_id,
                    day,
                )
            )

        return sorted(
            findings,
            key=lambda clash: clash.conflict_key,
        )

    @staticmethod
    def _add_to_group(
        groups: dict,
        conflict_type: ConflictType,
        resource_type: str,
        resource_id: PydanticObjectId,
        entry: TimetableEntry,
    ) -> None:
        """Group entries by resource and weekday."""

        key = (
            conflict_type,
            resource_type,
            resource_id,
            entry.day_of_week,
        )

        groups.setdefault(key, []).append(entry)

    @staticmethod
    def _find_overlaps(
        entries: list[TimetableEntry],
        conflict_type: ConflictType,
        resource_type: str,
        resource_id: PydanticObjectId,
        day: Weekday,
    ) -> list[DetectedClash]:
        """Find all overlapping pairs within one resource group."""

        ordered = sorted(
            entries,
            key=lambda entry: (
                entry.start_minute,
                entry.end_minute,
                str(entry.id),
            ),
        )

        findings = []

        for index, first in enumerate(ordered):
            for second in ordered[index + 1:]:

                # Later entries cannot overlap this entry.
                if second.start_minute >= first.end_minute:
                    break

                # Calculate the actual overlapping interval.
                overlap_start = max(
                    first.start_minute,
                    second.start_minute,
                )
                overlap_end = min(
                    first.end_minute,
                    second.end_minute,
                )

                if overlap_start >= overlap_end:
                    continue

                entry_ids = sorted(
                    [str(first.id), str(second.id)]
                )

                conflict_key = (
                    f"{conflict_type.value}:"
                    f"{resource_type}:"
                    f"{resource_id}:"
                    f"{day.value}:"
                    f"{entry_ids[0]}:"
                    f"{entry_ids[1]}"
                )

                findings.append(
                    DetectedClash(
                        conflict_key=conflict_key,
                        conflict_type=conflict_type,
                        resource_type=resource_type,
                        resource_id=resource_id,
                        day_of_week=day,
                        start_minute=overlap_start,
                        end_minute=overlap_end,
                        entries=(first, second),
                        description=(
                            f"{resource_type.replace('_', ' ').title()} "
                            f"has an overlapping allocation on {day.value}."
                        ),
                    )
                )

        return findings
