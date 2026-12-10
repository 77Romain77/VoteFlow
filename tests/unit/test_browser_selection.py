"""Installed browser selection stays explicit, deterministic and isolated."""

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

from avr.browser import selection
from avr.browser.diagnostics import check_browser
from avr.browser.playwright_client import PlaywrightTransport
from avr.browser.selection import BrowserSelectionError, resolve_browser
from avr.config.loader import load_settings


@pytest.fixture
def windows_installations(tmp_path, monkeypatch):
    monkeypatch.setattr(selection, "platform", "win32")
    roots = []
    for i, variable in enumerate(
        ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")
    ):
        root = tmp_path / f"installation {i}"
        monkeypatch.setenv(variable, str(root))
        roots.append(root)
    return roots


def install_fixture(root):
    executable = root / "BraveSoftware/Brave-Browser/Application/brave.exe"
    executable.parent.mkdir(parents=True)
    executable.touch()
    return executable


@pytest.mark.parametrize("index", [0, 1, 2])
def test_brave_standard_windows_locations(windows_installations, index):
    executable = install_fixture(windows_installations[index])
    resolved = resolve_browser("brave")
    assert resolved.label == "brave"
    assert resolved.executable_path == executable
    assert resolved.launch_options(headless=False, timeout_ms=1234) == {
        "executable_path": executable,
        "headless": False,
        "timeout": 1234,
    }


def test_brave_location_priority_is_stable(windows_installations):
    executables = [install_fixture(root) for root in windows_installations]
    assert resolve_browser("brave").executable_path == executables[0]


def test_missing_brave_does_not_select_another_browser(windows_installations):
    with pytest.raises(BrowserSelectionError) as error:
        resolve_browser("brave")
    assert error.value.code == "executable_missing"
    assert error.value.label == "brave"
    assert "browser_executable_path" in str(error.value)


def test_other_platform_requires_explicit_brave_path(tmp_path, monkeypatch):
    monkeypatch.setattr(selection, "platform", "linux")
    with pytest.raises(BrowserSelectionError):
        resolve_browser("brave")
    executable = tmp_path / "brave"
    executable.touch()
    assert resolve_browser("brave", executable).executable_path == executable


@pytest.mark.parametrize("channel", [None, "msedge", "brave"])
def test_explicit_executable_overrides_channel(tmp_path, channel):
    executable = tmp_path / "custom browser.exe"
    executable.touch()
    resolved = resolve_browser(channel, executable)
    assert resolved.executable_path == executable
    assert resolved.channel is None
    assert resolved.label == ("brave" if channel == "brave" else "custom")


@pytest.mark.parametrize("kind", ["relative", "missing", "directory"])
def test_invalid_explicit_path_never_falls_back(windows_installations, kind):
    install_fixture(windows_installations[0])
    path = {
        "relative": Path("private-path/browser.exe"),
        "missing": windows_installations[0] / "private-path/missing.exe",
        "directory": windows_installations[0],
    }[kind]
    with pytest.raises(BrowserSelectionError) as error:
        resolve_browser("brave", path)
    assert "private-path" not in str(error.value)
    assert error.value.code == (
        "executable_invalid" if kind == "relative" else "executable_missing"
    )


def test_executable_configuration_environment_overrides_toml(
    tmp_path, monkeypatch
):
    config = tmp_path / "config.toml"
    config.write_text(
        'browser_channel = "brave"\nbrowser_executable_path = "old.exe"'
    )
    executable = tmp_path / "Brave Browser/brave.exe"
    monkeypatch.delenv("AVR_BROWSER_CHANNEL", raising=False)
    monkeypatch.setenv("AVR_BROWSER_EXECUTABLE_PATH", str(executable))
    settings = load_settings(config)
    assert settings.browser_channel == "brave"
    assert settings.browser_executable_path == executable


def test_doctor_brave_selection_does_not_disclose_path(
    windows_installations, monkeypatch
):
    executable = install_fixture(windows_installations[0])
    manager = MagicMock()
    api = manager.__enter__.return_value
    api.chromium.launch.return_value.version = "130.0"
    monkeypatch.setattr("playwright.sync_api.sync_playwright", lambda: manager)
    result = check_browser(channel="brave", headless=False, timeout_ms=7000)
    api.chromium.launch.assert_called_once_with(
        executable_path=executable, headless=False, timeout=7000
    )
    assert result.channel == "brave"
    assert result.error_code is None
    assert str(executable) not in repr(result)


@pytest.mark.parametrize("failure", [False, True])
@pytest.mark.parametrize("captcha_enabled", [False, True])
async def test_execution_uses_selected_binary_and_project_route_state(
    tmp_path, monkeypatch, failure, captcha_enabled
):
    executable = tmp_path / "Brave Browser/brave.exe"
    executable.parent.mkdir()
    executable.touch()
    manager = MagicMock()
    api = manager.__aenter__.return_value
    browser = Mock()
    context = Mock()
    page = Mock()
    browser.close = AsyncMock()
    browser.new_context = AsyncMock(return_value=context)
    context.close = AsyncMock()
    context.new_page = AsyncMock(return_value=page)
    context.storage_state = AsyncMock(
        return_value={"cookies": [], "origins": []}
    )
    api.chromium.launch = AsyncMock(return_value=browser)
    monkeypatch.setattr(
        "avr.browser.playwright_client.async_playwright", lambda: manager
    )
    base = PlaywrightTransport(
        channel="brave",
        executable_path=executable,
        headless=False,
        timeout_ms=7000,
        launch_timeout_ms=7000,
        captcha_enabled=captcha_enabled,
    )
    root = tmp_path / "sessions"
    bound = base.for_project(root, "project-one", "proxy-one")
    assert bound.executable_path == executable
    assert (
        bound.state_path
        != base.for_project(root, "project-one", "proxy-two").state_path
    )
    assert (
        bound.state_path
        != base.for_project(root, "project-two", "proxy-one").state_path
    )

    async def execute():
        async with bound.session(
            proxy_url="http://name:secret@proxy.invalid:8080"
        ):
            if failure:
                raise RuntimeError("fixture error")

    if failure:
        with pytest.raises(RuntimeError, match="fixture error"):
            await execute()
    else:
        await execute()
    api.chromium.launch.assert_awaited_once_with(
        executable_path=executable, headless=False, timeout=7000
    )
    browser.new_context.assert_awaited_once_with(
        service_workers="block" if captcha_enabled else "allow",
        proxy={
            "server": "http://proxy.invalid:8080",
            "username": "name",
            "password": "secret",
        },
        storage_state=None,
        user_agent=None,
    )
    assert bound.state_path.is_file()
    assert not bound.state_path.with_suffix(".tmp").exists()
    context.close.assert_awaited_once()
    browser.close.assert_awaited_once()


async def test_missing_brave_execution_does_not_launch(
    windows_installations, monkeypatch
):
    factory = Mock()
    monkeypatch.setattr(
        "avr.browser.playwright_client.async_playwright", factory
    )
    with pytest.raises(BrowserSelectionError):
        async with PlaywrightTransport(channel="brave").session():
            pytest.fail("Missing executable unexpectedly launched")
    factory.assert_not_called()


def test_settings_reach_inspection_and_voting_services(
    session, tmp_path, monkeypatch
):
    from avr.cli.app import build_engine, build_inspection_service

    executable = tmp_path / "brave.exe"
    monkeypatch.setenv("AVR_CONFIG", str(tmp_path / "config.toml"))
    monkeypatch.setenv("AVR_BROWSER_CHANNEL", "brave")
    monkeypatch.setenv("AVR_BROWSER_EXECUTABLE_PATH", str(executable))
    monkeypatch.setenv("AVR_BROWSER_TIMEOUT_SECONDS", "7")
    for service in (build_engine(session), build_inspection_service(session)):
        assert service.browser.channel == "brave"
        assert service.browser.executable_path == executable
        assert service.browser.launch_timeout_ms == 7000


def test_short_page_timeout_does_not_shorten_default_startup_timeout():
    transport = PlaywrightTransport(timeout_ms=50)
    assert transport.timeout_ms == 50
    assert transport.launch_timeout_ms == 30000
