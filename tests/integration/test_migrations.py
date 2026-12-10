from importlib.resources import files
from pathlib import Path

import pytest
from sqlalchemy import URL, inspect
from sqlalchemy.engine import make_url

from avr.persistence.database import (
    _configuration,
    create_database,
    current_revision,
    downgrade_database,
    ensure_database_current,
    head_revision,
    upgrade_database,
)


@pytest.mark.parametrize(
    "relative_path",
    ["migration.sqlite", "données 100% #1.sqlite", "%(here)s/state.sqlite"],
)
def test_migration_upgrade_downgrade_cycle(
    tmp_path: Path, relative_path: str
) -> None:
    path = tmp_path / relative_path
    engine = create_database(path)
    assert current_revision(engine) is None
    with pytest.raises(RuntimeError, match="run avr init"):
        ensure_database_current(engine)
    assert head_revision(engine) == "0002_execution_journal"
    upgrade_database(engine)
    assert current_revision(engine) == "0002_execution_journal"
    assert path.is_file()
    ensure_database_current(engine)
    assert set(inspect(engine).get_table_names()) >= {
        "alembic_version",
        "projects",
        "proxy_profiles",
        "vote_attempts",
        "execution_journal",
    }
    upgrade_database(engine)
    assert current_revision(engine) == "0002_execution_journal"
    downgrade_database(engine)
    assert current_revision(engine) is None
    assert "projects" not in inspect(engine).get_table_names()
    upgrade_database(engine)
    assert current_revision(engine) == "0002_execution_journal"
    engine.dispose()


@pytest.mark.parametrize(
    "database_path",
    [
        r"C:\Users\Test User\AppData\Local\auto-vote\state.sqlite",
        r"C:\Users\100%\%(here)s\state.sqlite",
        r"\\server\shared folder\auto-vote\state.sqlite",
    ],
)
def test_windows_database_url_survives_alembic_config(
    database_path: str,
) -> None:
    """Exercise Windows URL escaping even when tests run on Linux."""
    url = URL.create("sqlite", database=database_path)
    config = _configuration(str(url))
    configured_url = config.get_main_option("sqlalchemy.url")
    assert configured_url is not None
    assert make_url(configured_url).database == database_path


def test_migration_resources_are_package_resources() -> None:
    resource = files("avr.persistence").joinpath("migrations", "env.py")
    assert resource.is_file()
    assert (
        files("avr.persistence")
        .joinpath("migrations", "versions", "0001_initial.py")
        .is_file()
    )


def test_upgrade_from_alpha_preserves_projects_and_attempts(tmp_path):
    from datetime import UTC, datetime, timedelta

    from alembic import command
    from sqlalchemy.orm import Session

    from avr.domain.enums import (
        ProjectExecutionState,
        ProxyProtocol,
        VoteStatus,
    )
    from avr.domain.models import ParsedProject
    from avr.domain.results import VoteResult
    from avr.persistence.models import ExecutionRecord, VoteAttemptRecord
    from avr.persistence.repositories import ProjectRepository
    from avr.proxies.service import ProxyService

    engine = create_database(tmp_path / "existing.sqlite")
    command.upgrade(_configuration(str(engine.url)), "0001_cli")
    now = datetime(2026, 10, 13, tzinfo=UTC)
    deadline = now + timedelta(hours=2)
    with Session(engine) as session:
        repo = ProjectRepository(session)
        item = repo.add(
            "mock-direct", ParsedProject("existing", "https://fixture.invalid")
        )
        proxy = ProxyService(session).add(
            "original", ProxyProtocol.HTTP, "proxy.invalid", 8080
        )
        proxy_id = proxy.id
        repo.assign_proxy(item.id, proxy_id)
        repo.record(
            item.id,
            VoteResult(VoteStatus.SUCCESS, "confirmed", now),
            now,
            now,
            10,
            next_eligible_at=deadline,
            next_attempt_at=deadline,
            execution_state=ProjectExecutionState.WAITING,
            consecutive_failures=0,
        )
    upgrade_database(engine)
    with Session(engine) as session:
        data = ProjectRepository(session).list()[0]
        assert data.id == item.id
        assert data.proxy_profile_id == proxy_id
        assert data.next_eligible_at == deadline
        assert session.query(VoteAttemptRecord).count() == 1
        assert session.query(ExecutionRecord).count() == 0
    downgrade_database(engine, "0001_cli")
    assert "execution_journal" not in inspect(engine).get_table_names()
    upgrade_database(engine)
    with Session(engine) as session:
        assert ProjectRepository(session).list()[0].id == item.id
        assert session.query(VoteAttemptRecord).count() == 1
    engine.dispose()


def test_downgrade_cannot_discard_unresolved_execution(tmp_path):
    from datetime import UTC, datetime

    from sqlalchemy.orm import Session

    from avr.domain.models import ParsedProject
    from avr.persistence.executions import ExecutionRepository
    from avr.persistence.repositories import ProjectRepository

    engine = create_database(tmp_path / "guard.sqlite")
    upgrade_database(engine)
    with Session(engine) as session:
        repo = ProjectRepository(session)
        item = repo.add(
            "mock-direct", ParsedProject("guard", "https://fixture.invalid")
        )
        journal = ExecutionRepository(session)
        journal.begin(item.id, None, datetime.now(UTC))
        with pytest.raises(RuntimeError, match="resolve unfinished"):
            downgrade_database(engine, "0001_cli")
        assert current_revision(engine) == "0002_execution_journal"
        assert journal.unfinished(item.id) is not None
        journal.recover(item.id, not_submitted=True)
    downgrade_database(engine, "0001_cli")
    engine.dispose()
