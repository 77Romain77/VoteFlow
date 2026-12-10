"""Database engine and Alembic migration lifecycle."""

from importlib.resources import as_file, files
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import URL, Engine, event
from sqlalchemy.engine import create_engine
from sqlalchemy.orm import Session, sessionmaker


def create_database(path: Path) -> Engine:
    """Create an SQLite engine without silently modifying its schema."""
    path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(URL.create("sqlite", database=str(path)))

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection: object, _: object) -> None:
        cursor = connection.cursor()  # type: ignore[attr-defined]  # SQLite DB-API boundary.
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    return engine


def _configuration(database_url: str) -> Config:
    """Build an Alembic configuration from packaged migration resources."""
    resource = files("avr.persistence").joinpath("migrations")
    with as_file(resource) as migration_path:
        config = Config()
        # Alembic uses ConfigParser interpolation: literal '%' must be '%%'.
        # Escape after URL encoding so Windows drives and paths survive.
        config.set_main_option(
            "script_location", str(migration_path).replace("%", "%%")
        )
        config.set_main_option(
            "sqlalchemy.url", database_url.replace("%", "%%")
        )
        return config


def upgrade_database(engine: Engine) -> None:
    """Upgrade a database to the packaged migration head."""
    command.upgrade(_configuration(str(engine.url)), "head")


def downgrade_database(engine: Engine, revision: str = "base") -> None:
    """Downgrade a database to a requested revision."""
    command.downgrade(_configuration(str(engine.url)), revision)


def current_revision(engine: Engine) -> str | None:
    """Return the database's current Alembic revision."""
    with engine.connect() as connection:
        return MigrationContext.configure(connection).get_current_revision()


def head_revision(engine: Engine) -> str:
    """Return the single packaged migration head revision."""
    head = ScriptDirectory.from_config(
        _configuration(str(engine.url))
    ).get_current_head()
    if head is None:
        raise RuntimeError(
            "packaged migrations do not contain a head revision"
        )
    return head


def ensure_database_current(engine: Engine) -> None:
    """Reject an uninitialized or incompatible schema."""
    current = current_revision(engine)
    head = head_revision(engine)
    if current != head:
        raise RuntimeError(
            f"database schema revision is {current or 'uninitialized'}, "
            f"expected {head}; run avr init"
        )


def session_factory(engine: Engine) -> sessionmaker[Session]:
    """Build a non-expiring session factory."""
    return sessionmaker(engine, expire_on_commit=False)
