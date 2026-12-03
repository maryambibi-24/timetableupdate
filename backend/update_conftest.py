
from pathlib import Path
import shutil

path = Path("tests/conftest.py")
source = path.read_text(encoding="utf-8")

backup = path.with_name("conftest.py.backup")
if not backup.exists():
    shutil.copy2(path, backup)

replacements = [
    (
        '''    _run_off_day_service_impl: (
        Callable[[str, dict[str, Any]], Any] | None
    ) = field(default=None, repr=False)
''',
        '''    _run_off_day_service_impl: (
        Callable[[str, dict[str, Any]], Any] | None
    ) = field(default=None, repr=False)
    _run_clash_resolution_service_impl: (
        Callable[[str, dict[str, Any]], Any] | None
    ) = field(default=None, repr=False)
'''
    ),
    (
        '''        return self._run_off_day_service_impl(operation, kwargs)

    def cleanup_generation_alternative_records(self) -> None:
''',
        '''        return self._run_off_day_service_impl(operation, kwargs)

    def run_clash_resolution_service(
        self,
        operation: str,
        **kwargs: Any,
    ) -> Any:
        """Run an allowlisted clash-resolution service with tracked writes."""
        if operation not in _CLASH_RESOLUTION_SERVICE_OPERATIONS:
            raise ValueError(
                "The staging fixture does not allow this service operation."
            )
        if self._run_clash_resolution_service_impl is None:
            raise StagingTestConfigurationError(
                "Clash resolution service access is not available."
            )
        return self._run_clash_resolution_service_impl(operation, kwargs)

    def cleanup_generation_alternative_records(self) -> None:
'''
    ),
    (
        '''        return loop.run_until_complete(invoke())

    api = MongoStaging(
''',
        '''        return loop.run_until_complete(invoke())

    def run_clash_resolution_service(
        operation: str,
        kwargs: dict[str, Any],
    ) -> Any:
        if database_manager is None or beanie_access is None:
            raise StagingTestConfigurationError(
                "Clash resolution service access is not configured."
            )

        from app.services.clash_resolution.service import (
            ClashResolutionService,
        )

        service = ClashResolutionService(database_manager)

        async def invoke() -> Any:
            if operation != "create_suggestions":
                raise ValueError(
                    "The staging fixture does not allow this operation."
                )

            with beanie_access.temporarily_allow(DOCUMENT_MODELS):
                with _track_generation_service_writes(
                    owned_ids,
                    service_owned_ids,
                    fixture_owner_token,
                    models=DOCUMENT_MODELS,
                    writable_models=frozenset(
                        _CLASH_RESOLUTION_SERVICE_MODELS
                    ),
                    service_cleanup_models=frozenset(
                        _CLASH_RESOLUTION_SERVICE_MODELS
                    ),
                ):
                    return await service.create_suggestions(**kwargs)

        return loop.run_until_complete(invoke())

    api = MongoStaging(
'''
    ),
    (
        '''        _run_generation_service_impl=run_generation_service,
        _run_off_day_service_impl=run_off_day_service,
        _cleanup_generation_records_impl=cleanup_generation_records,
''',
        '''        _run_generation_service_impl=run_generation_service,
        _run_off_day_service_impl=run_off_day_service,
        _run_clash_resolution_service_impl=run_clash_resolution_service,
        _cleanup_generation_records_impl=cleanup_generation_records,
'''
    ),
]

for old, new in replacements:
    count = source.count(old)
    if count != 1:
        raise SystemExit(
            "Update stopped safely: expected exactly one matching section, "
            f"but found {count}. Original file was not changed. "
            "Backup, if created, is conftest.py.backup."
        )
    source = source.replace(old, new, 1)

path.write_text(source, encoding="utf-8", newline="")
print("Updated tests/conftest.py successfully.")
print("Backup: tests/conftest.py.backup")
