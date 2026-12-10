"""Renewal preserves session bytes and does not affect unrelated files."""

import os
import stat
from pathlib import Path
from unittest.mock import Mock

import pytest

from avr.browser.state import archive_session_state, session_state_path
from avr.domain.errors import AvrError


def test_missing_state_is_a_noop(tmp_path):
    root = tmp_path / "sessions"
    path = session_state_path(root, "project", None)
    assert archive_session_state(path) is None
    assert not root.exists()


def test_archives_preserve_damaged_bytes_permissions_and_previous_backups(
    tmp_path,
):
    path = session_state_path(tmp_path, "project", None)
    original = b"damaged-json\x00secret-cookie"
    path.write_bytes(original)
    path.chmod(0o600)
    before_mode = stat.S_IMODE(path.stat().st_mode)
    backup = archive_session_state(path)
    assert not path.exists()
    assert backup.read_bytes() == original
    assert stat.S_IMODE(backup.stat().st_mode) == before_mode
    assert archive_session_state(path) is None
    path.write_bytes(b"new-session")
    second = archive_session_state(path)
    assert second != backup
    assert second.read_bytes() == b"new-session"
    assert backup.read_bytes() == original
    # Operator recovery needs only a rename; no JSON reserialization occurs.
    backup.rename(path)
    assert path.read_bytes() == original


@pytest.mark.parametrize("operation", ["rename", "lstat"])
def test_failed_io_preserves_source_and_sanitizes_error(
    tmp_path, monkeypatch, operation
):
    path = session_state_path(tmp_path, "project", None)
    path.write_bytes(b"saved-state")
    monkeypatch.setattr(
        Path, operation, Mock(side_effect=PermissionError("secret-cookie"))
    )
    with pytest.raises(AvrError, match="could not archive") as error:
        archive_session_state(path)
    assert "secret-cookie" not in str(error.value)
    assert path.read_bytes() == b"saved-state"
    assert list(tmp_path.iterdir()) == [path]


def test_directory_at_state_path_is_rejected(tmp_path):
    path = session_state_path(tmp_path, "project", None)
    path.mkdir()
    with pytest.raises(AvrError, match="regular file"):
        archive_session_state(path)
    assert path.is_dir()


@pytest.mark.skipif(os.name == "nt", reason="symlinks may require elevation")
def test_symlink_is_not_followed_or_archived(tmp_path):
    original = tmp_path / "original"
    original.write_bytes(b"private-state")
    path = session_state_path(tmp_path, "project", None)
    path.symlink_to(original)
    with pytest.raises(AvrError, match="symlink"):
        archive_session_state(path)
    assert path.is_symlink()
    assert original.read_bytes() == b"private-state"
