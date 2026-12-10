"""Project/route storage paths and explicit, reversible session renewal."""

import json
from hashlib import sha256
from pathlib import Path
from stat import S_ISLNK, S_ISREG
from typing import cast
from uuid import uuid4

from playwright.async_api import StorageState

from avr.browser.errors import BrowserError
from avr.browser.identity import valid_user_agent
from avr.domain.errors import AvrError

IDENTITY_KEY = "_avr_user_agent"


def load_browser_state(
    path: Path | None,
) -> tuple[StorageState | None, str | None]:
    """Restore storage and its optional identity from one atomic snapshot."""
    if path is None or not path.exists():
        return None, None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        raise BrowserError("Could not read saved browser state") from None
    if not isinstance(value, dict):
        raise BrowserError("Saved browser state is invalid")
    user_agent = value.pop(IDENTITY_KEY, None)
    if user_agent is not None and not valid_user_agent(user_agent):
        raise BrowserError("Saved browser identity is invalid")
    return cast(StorageState, value), user_agent


def state_with_identity(
    state: StorageState, user_agent: str | None
) -> dict[str, object]:
    """Add identity metadata without changing the driver's storage object."""
    result: dict[str, object] = dict(state)
    if user_agent is not None:
        if not valid_user_agent(user_agent):
            raise BrowserError("Browser identity is invalid")
        result[IDENTITY_KEY] = user_agent
    return result


def session_state_path(root: Path, project: str, route: str | None) -> Path:
    """Locate the existing storage file for exactly one project and route."""
    key = sha256(f"{project}:{route or 'direct'}".encode()).hexdigest()
    return root / f"{key}.json"


def archive_session_state(path: Path) -> Path | None:
    """Move saved state to a unique backup while the caller holds the lock.

    Renaming within the same directory preserves bytes and file permissions,
    including invalid JSON. The next browser context starts without this file.
    """
    try:
        try:
            mode = path.lstat().st_mode
        except FileNotFoundError:
            return None
        if S_ISLNK(mode):
            raise AvrError("saved browser session must not be a symlink")
        if not S_ISREG(mode):
            raise AvrError("saved browser session is not a regular file")
        backup = path.with_name(f"{path.stem}.{uuid4().hex}.json.bak")
        path.rename(backup)
        return backup
    except OSError:
        raise AvrError(
            "could not archive the browser session; close active browsers "
            "and check session directory permissions"
        ) from None
