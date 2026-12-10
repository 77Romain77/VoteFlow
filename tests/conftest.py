from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from avr.persistence.database import (
    create_database,
    session_factory,
    upgrade_database,
)


@pytest.fixture
def session(tmp_path: Path) -> Iterator[Session]:
    engine = create_database(tmp_path / "test.sqlite")
    upgrade_database(engine)
    value = session_factory(engine)()
    yield value
    value.close()
    engine.dispose()
