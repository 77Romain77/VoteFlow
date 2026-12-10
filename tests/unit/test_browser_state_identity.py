"""Identity and cookies share one private project/route snapshot."""

import json

import pytest

from avr.browser.errors import BrowserError
from avr.browser.state import (
    IDENTITY_KEY,
    archive_session_state,
    load_browser_state,
    session_state_path,
    state_with_identity,
)


@pytest.mark.parametrize("agent", [None, "Provider Browser/2"])
def test_old_and_new_state_restore_without_metadata_reaching_driver(
    tmp_path, agent
):
    path = session_state_path(tmp_path, "project", None)
    state = {"cookies": [], "origins": []}
    path.write_text(json.dumps(state_with_identity(state, agent)))
    assert load_browser_state(path) == (state, agent)
    assert IDENTITY_KEY not in state
    assert load_browser_state(session_state_path(tmp_path, "other", None)) == (
        None,
        None,
    )
    assert load_browser_state(
        session_state_path(tmp_path, "project", "proxy")
    ) == (None, None)
    archived = archive_session_state(path)
    assert load_browser_state(path) == (None, None)
    assert load_browser_state(archived) == (state, agent)


@pytest.mark.parametrize("value", [[], "", 42, "private\nsecret", "x" * 1025])
def test_invalid_state_or_identity_stops_without_echoing_values(
    tmp_path, value
):
    path = tmp_path / "state.json"
    data = value if isinstance(value, list) else {IDENTITY_KEY: value}
    path.write_text(json.dumps(data))
    with pytest.raises(BrowserError) as error:
        load_browser_state(path)
    assert "private" not in str(error.value)


def test_invalid_json_does_not_echo_session_content(tmp_path):
    path = tmp_path / "state.json"
    path.write_text("private-cookie invalid json")
    with pytest.raises(BrowserError, match="Could not read") as error:
        load_browser_state(path)
    assert "private-cookie" not in str(error.value)


def test_invalid_identity_cannot_be_saved():
    with pytest.raises(BrowserError):
        state_with_identity({"cookies": [], "origins": []}, "bad\nidentity")
