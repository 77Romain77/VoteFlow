"""Diagnostic viewing preserves finalized results and owns driver cleanup."""

import asyncio
import json
import sys
from contextlib import AsyncExitStack
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from avr.adapters.sites.mock import MockDirectAdapter
from avr.browser.debug import BrowserDebugController
from avr.browser.errors import BrowserError
from avr.browser.playwright_client import PlaywrightTransport
from avr.browser.state import IDENTITY_KEY, session_state_path
from avr.cli.app import app
from avr.cli.runtime import execution_lock
from avr.domain.enums import InspectionStatus, ProxyProtocol, VoteStatus
from avr.domain.errors import AvrError
from avr.domain.results import InspectionResult, VoteResult
from avr.persistence.database import create_database
from avr.persistence.executions import ExecutionRepository
from avr.persistence.models import VoteAttemptRecord
from avr.persistence.repositories import ProjectRepository, project_data
from avr.proxies.pools import PoolService
from avr.proxies.service import ProxyService


@pytest.fixture
def driver(monkeypatch):
    manager = MagicMock()
    browser = Mock()
    context = Mock()
    page = Mock()
    page.is_closed.return_value = False
    page.evaluate = AsyncMock(return_value="Provider Browser/2")
    metadata = Mock()
    metadata.send = AsyncMock(return_value={"userAgent": "Fixture Browser/1"})
    metadata.detach = AsyncMock()
    browser.new_browser_cdp_session = AsyncMock(return_value=metadata)
    browser.close = AsyncMock()
    context.close = AsyncMock()
    browser.new_context = AsyncMock(return_value=context)
    context.new_page = AsyncMock(return_value=page)
    context.storage_state = AsyncMock(
        return_value={"cookies": [], "origins": []}
    )
    manager.__aenter__.return_value.chromium.launch = AsyncMock(
        return_value=browser
    )
    monkeypatch.setattr(
        "avr.browser.playwright_client.async_playwright", lambda: manager
    )
    return manager, browser, context, page


@pytest.mark.parametrize("failure", [None, "operation", "storage"])
async def test_deferred_cleanup_keeps_driver_and_saves_state_before_viewing(
    driver, tmp_path, failure
):
    manager, browser, context, page = driver
    async with BrowserDebugController() as debug:
        transport = PlaywrightTransport(debug=debug).for_project(
            tmp_path, "project", "route"
        )
        if failure == "storage":
            context.storage_state.side_effect = BrowserError("fixture error")

        async def execute():
            async with transport.session():
                if failure == "operation":
                    raise BrowserError("fixture error")

        if failure:
            with pytest.raises(BrowserError, match="fixture error"):
                await execute()
        else:
            await execute()
        context.storage_state.assert_awaited_once_with(indexed_db=True)
        if failure != "storage":
            assert json.loads(transport.state_path.read_text()) == {
                "cookies": [],
                "origins": [],
            }
        browser.close.assert_not_awaited()
        context.close.assert_not_awaited()
        manager.__aexit__.assert_not_awaited()
        assert debug.has_open_pages
        # Closing the original page finishes observation, without another read.
        page.is_closed.return_value = True
        await debug.wait_for_close()
        page.evaluate.assert_not_called()
        page.goto.assert_not_called()
        page.locator.assert_not_called()

    context.storage_state.assert_awaited_once()
    context.close.assert_awaited_once()
    browser.close.assert_awaited_once()
    manager.__aexit__.assert_awaited_once()
    assert not debug.has_open_pages
    await debug.close()  # Cleanup is safe to repeat.
    browser.close.assert_awaited_once()


async def test_cancelling_observation_releases_all_resources(driver):
    manager, browser, context, _ = driver
    started = asyncio.Event()

    async def execute():
        async with BrowserDebugController() as debug:
            async with PlaywrightTransport(debug=debug).session():
                pass
            started.set()
            await debug.wait_for_close()

    task = asyncio.create_task(execute())
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    context.close.assert_awaited_once()
    browser.close.assert_awaited_once()
    manager.__aexit__.assert_awaited_once()


async def test_startup_failure_never_enters_observation(driver):
    manager, browser, context, _ = driver
    context.new_page.side_effect = BrowserError("fixture startup failure")
    async with BrowserDebugController() as debug:
        with pytest.raises(BrowserError, match="fixture startup failure"):
            async with PlaywrightTransport(debug=debug).session():
                pytest.fail("startup unexpectedly succeeded")
        assert not debug.has_open_pages
        await debug.wait_for_close()
    context.close.assert_awaited_once()
    browser.close.assert_awaited_once()
    manager.__aexit__.assert_awaited_once()


async def test_saved_identity_is_restored_before_first_page(driver, tmp_path):
    _, browser, _context, page = driver
    path = tmp_path / "state.json"
    path.write_text(
        json.dumps(
            {"cookies": [], "origins": [], IDENTITY_KEY: "Provider Browser/2"}
        )
    )
    async with PlaywrightTransport(state_path=path).session():
        options = browser.new_context.call_args.kwargs
        assert options["user_agent"] == "Provider Browser/2"
        assert options["storage_state"] == {"cookies": [], "origins": []}
        page.goto.assert_not_called()
    assert json.loads(path.read_text())[IDENTITY_KEY] == "Provider Browser/2"


@pytest.mark.parametrize("closed", [True, False])
async def test_cleanup_errors_never_override_result_or_disclose_logs(
    driver, caplog, closed
):
    manager, browser, context, _ = driver
    context.close.side_effect = BrowserError(
        "Target closed: secret-token" if closed else "secret-token"
    )
    with pytest.raises(ValueError, match="original operation failure"):
        async with BrowserDebugController() as debug:
            async with PlaywrightTransport(debug=debug).session():
                pass
            raise ValueError("original operation failure")
    browser.close.assert_awaited_once()
    manager.__aexit__.assert_awaited_once()
    assert "secret-token" not in caplog.text
    assert ("driver_error" in caplog.text) is (not closed)


@pytest.fixture
def project(tmp_path, monkeypatch):
    path = tmp_path / "state.sqlite"
    monkeypatch.setenv("AVR_DATABASE_PATH", str(path))
    monkeypatch.setenv("AVR_CONFIG", str(tmp_path / "config.toml"))
    monkeypatch.setenv("AVR_BROWSER_HEADLESS", "false")
    monkeypatch.delenv("AVR_BROWSER_CHANNEL", raising=False)
    monkeypatch.delenv("AVR_BROWSER_EXECUTABLE_PATH", raising=False)
    runner = CliRunner()
    assert runner.invoke(app, ["init"]).exit_code == 0
    added = runner.invoke(
        app,
        ["--json", "projects", "add", "https://mock.avr.test/projects/debug"],
    )
    assert added.exit_code == 0
    return runner, path, json.loads(added.stdout)["id"]


@pytest.mark.parametrize("command", ["inspect", "vote"])
def test_headless_option_rejected_before_execution(
    project, monkeypatch, command
):
    runner, path, identifier = project
    monkeypatch.setenv("AVR_BROWSER_HEADLESS", "true")
    factory = Mock(side_effect=AssertionError("must not launch"))
    monkeypatch.setattr(
        "avr.browser.playwright_client.async_playwright", factory
    )
    result = runner.invoke(app, [command, identifier, "--keep-browser-open"])
    assert result.exit_code == 2
    assert "visible browser" in result.output
    factory.assert_not_called()
    engine = create_database(path)
    with Session(engine) as session:
        assert ExecutionRepository(session).list(identifier) == []
        assert session.scalar(select(VoteAttemptRecord)) is None
    engine.dispose()


@pytest.mark.parametrize(
    ("status", "keep_open"),
    [
        (InspectionStatus.MANUAL_ACTION_REQUIRED, True),
        (InspectionStatus.COMPLETED, True),
        (InspectionStatus.NOT_DUE, True),
        (InspectionStatus.NETWORK_ERROR, False),
        (InspectionStatus.NETWORK_ERROR, True),
    ],
)
def test_inspection_observation_follows_json_without_recording_votes(
    project, driver, monkeypatch, status, keep_open
):
    runner, path, identifier = project
    manager, browser, _, page = driver
    inspected = []
    observed = []

    async def inspect(self, context):
        inspected.append(context.project.id)
        with (
            pytest.raises(AvrError, match="another voter"),
            execution_lock(path),
        ):
            pytest.fail("inspection must hold the session lock")
        async with context.browser.session():
            pass
        return InspectionResult(status, "fixture result", context.now)

    async def wait(self):
        observed.append(json.loads(sys.stdout.buffer.getvalue()))
        with (
            pytest.raises(AvrError, match="another voter"),
            execution_lock(path),
        ):
            pytest.fail("observation must keep the session lock")
        assert b"Result finalized" in sys.stderr.buffer.getvalue()
        manager.__aexit__.assert_not_awaited()
        database = create_database(path)
        with Session(database) as session:
            assert session.scalar(select(VoteAttemptRecord)) is None
            assert ExecutionRepository(session).list(identifier) == []
        database.dispose()
        page.is_closed.return_value = True

    monkeypatch.setattr(MockDirectAdapter, "inspect", inspect)
    monkeypatch.setattr(BrowserDebugController, "wait_for_close", wait)
    args = ["--json", "inspect", identifier]
    if keep_open:
        args.append("--keep-browser-open")
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["status"] == status.value
    assert inspected == [identifier]
    assert bool(observed) is (
        keep_open
        and status
        not in (InspectionStatus.COMPLETED, InspectionStatus.NOT_DUE)
    )
    if observed:
        assert observed == [json.loads(result.stdout)]
    else:
        assert "Result finalized" not in result.stderr
    browser.close.assert_awaited_once()
    manager.__aexit__.assert_awaited_once()


@pytest.mark.parametrize("interrupt", [False, True])
def test_vote_persists_uncertainty_and_holds_lock_before_observation(
    project, driver, monkeypatch, interrupt
):
    runner, path, identifier = project
    manager, browser, _, page = driver
    attempts = []
    observed = []

    async def vote(self, context):
        attempts.append(context.project.id)
        async with context.browser.session():
            pass
        return VoteResult(
            VoteStatus.SITE_ERROR,
            "fixture unknown outcome",
            context.now,
            error_code="unconfirmed_submission",
        )

    async def wait(self):
        observed.append(json.loads(sys.stdout.buffer.getvalue()))
        browser.close.assert_not_awaited()
        database = create_database(path)
        with Session(database) as session:
            entries = ExecutionRepository(session).list(identifier)
            assert len(entries) == 1
            assert entries[0].state == "uncertain"
            assert entries[0].resolved_at is None
            record = session.scalar(select(VoteAttemptRecord))
            assert record.status == VoteStatus.SITE_ERROR.value
            assert ProjectRepository(session).get(
                identifier
            ).execution_state == ("recovery_required")
        database.dispose()
        with (
            pytest.raises(AvrError, match="another voter"),
            execution_lock(path),
        ):
            pytest.fail("execution lock released during observation")
        if interrupt:
            raise KeyboardInterrupt
        page.is_closed.return_value = True

    monkeypatch.setattr(MockDirectAdapter, "vote", vote)
    monkeypatch.setattr(BrowserDebugController, "wait_for_close", wait)
    result = runner.invoke(
        app, ["--json", "vote", identifier, "--keep-browser-open"]
    )
    assert result.exit_code == (130 if interrupt else 1), result.output
    assert json.loads(result.stdout)["error_code"] == "unconfirmed_submission"
    assert observed == [json.loads(result.stdout)]
    assert attempts == [identifier]
    browser.close.assert_awaited_once()
    manager.__aexit__.assert_awaited_once()
    retried = runner.invoke(app, ["--json", "vote", identifier, "--force"])
    assert json.loads(retried.stdout)["error_code"] == "recovery_required"
    assert attempts == [identifier]


def test_vote_success_with_flag_closes_without_observation(
    project, driver, monkeypatch
):
    runner, _, identifier = project
    _, browser, _, _ = driver

    async def vote(self, context):
        async with context.browser.session():
            pass
        return VoteResult(VoteStatus.SUCCESS, "fixture accepted", context.now)

    wait = AsyncMock(side_effect=AssertionError("must not wait"))
    monkeypatch.setattr(MockDirectAdapter, "vote", vote)
    monkeypatch.setattr(BrowserDebugController, "wait_for_close", wait)
    result = runner.invoke(
        app, ["--json", "vote", identifier, "--keep-browser-open"]
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["status"] == "success"
    assert "Result finalized" not in result.stderr
    wait.assert_not_awaited()
    browser.close.assert_awaited_once()


async def test_wait_finishes_when_operator_closes_page():
    page = Mock()
    page.is_closed.return_value = False
    async with BrowserDebugController() as debug:
        debug.retain(page, AsyncExitStack())
        waiting = asyncio.create_task(debug.wait_for_close())
        await asyncio.sleep(0)
        assert not waiting.done()
        page.is_closed.return_value = True
        await asyncio.wait_for(waiting, timeout=2)
        page.evaluate.assert_not_called()


@pytest.mark.parametrize(
    ("fresh", "route", "damaged"),
    [
        (False, "direct", False),
        (True, "direct", False),
        (True, "direct", True),
        (False, "fixed", False),
        (True, "fixed", False),
        (True, "pool", False),
    ],
)
def test_fresh_inspection_preserves_saved_session_and_configured_route(
    project, driver, monkeypatch, fresh, route, damaged
):
    runner, path, identifier = project
    _, browser, context, page = driver
    database = create_database(path)
    proxy_id = None
    proxy_url = None
    with Session(database) as session:
        repo = ProjectRepository(session)
        if route != "direct":
            proxies = ProxyService(session)
            profile = proxies.add(
                "fixture", ProxyProtocol.HTTP, "proxy.example", 8080
            )
            proxy_id = profile.id
            proxy_url = proxies.url(proxy_id)
            if route == "fixed":
                repo.assign_proxy(identifier, proxy_id)
            else:
                pools = PoolService(session)
                pool = pools.create("fixture")
                pools.add(pool, proxy_id)
                pools.assign(identifier, pool)
        before = project_data(repo.get(identifier))

    state_path = (
        PlaywrightTransport()
        .for_project(path.parent / "sessions", identifier, proxy_id)
        .state_path
    )
    state_path.parent.mkdir()
    original = (
        b"damaged-json"
        if damaged
        else (
            b'{"cookies": [], "origins": [], '
            b'"_avr_user_agent": "Provider Browser/2"}\n'
        )
    )
    state_path.write_bytes(original)
    observed = []

    async def inspect(self, context):
        observed.append((context.project.source_url, context.proxy_url))
        async with context.browser.session(proxy_url=context.proxy_url):
            pass
        return InspectionResult(
            InspectionStatus.MANUAL_ACTION_REQUIRED,
            "fixture verification",
            context.now,
        )

    async def wait(self):
        browser.close.assert_not_awaited()
        if fresh:
            assert state_path.read_bytes() == original
            context.storage_state.assert_not_awaited()
        page.is_closed.return_value = True

    monkeypatch.setattr(MockDirectAdapter, "inspect", inspect)
    monkeypatch.setattr(BrowserDebugController, "wait_for_close", wait)
    args = ["--json", "inspect", identifier, "--keep-browser-open"]
    if fresh:
        args.append("--fresh-session")
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["status"] == "manual_action_required"
    assert observed == [(before.source_url, proxy_url)]
    browser.new_context.assert_awaited_once_with(
        service_workers="allow",
        proxy=None if route == "direct" else {"server": proxy_url},
        storage_state=None if fresh else {"cookies": [], "origins": []},
        user_agent=None if fresh else "Provider Browser/2",
    )
    if fresh:
        assert state_path.read_bytes() == original
        context.storage_state.assert_not_awaited()
    else:
        context.storage_state.assert_awaited_once()
        assert state_path.read_bytes() != original
    assert list(state_path.parent.iterdir()) == [state_path]
    with Session(database) as session:
        assert (
            project_data(ProjectRepository(session).get(identifier)) == before
        )
        assert ExecutionRepository(session).list(identifier) == []
        assert session.scalar(select(VoteAttemptRecord)) is None
        if route == "pool":
            assert PoolService(session).get("fixture").cursor == 0
    database.dispose()
    browser.close.assert_awaited_once()


def test_fresh_session_is_not_a_vote_or_scheduler_option(project):
    runner, _, identifier = project
    for args in (["vote", identifier], ["run", "--once"]):
        result = runner.invoke(app, [*args, "--fresh-session"])
        assert result.exit_code == 2
        assert "No such option" in result.output


def test_vote_after_reset_starts_clean_and_persists_new_session(
    project, driver, monkeypatch
):
    runner, path, identifier = project
    _, browser, context, _ = driver
    saved = session_state_path(path.parent / "sessions", identifier, None)
    saved.parent.mkdir()
    saved.write_bytes(b"damaged-old-session")
    reset = runner.invoke(
        app, ["--json", "projects", "reset-session", identifier]
    )
    assert reset.exit_code == 0, reset.output
    backup = Path(json.loads(reset.stdout)["backup_path"])
    calls = []

    async def vote(self, vote_context):
        calls.append(vote_context.project.source_url)
        async with vote_context.browser.session():
            pass
        return VoteResult(
            VoteStatus.SUCCESS, "fixture success", vote_context.now
        )

    monkeypatch.setattr(MockDirectAdapter, "vote", vote)
    result = runner.invoke(app, ["--json", "vote", identifier])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["status"] == "success"
    browser.new_context.assert_awaited_once_with(
        service_workers="allow",
        proxy=None,
        storage_state=None,
        user_agent=None,
    )
    assert json.loads(saved.read_text()) == {"cookies": [], "origins": []}
    assert backup.read_bytes() == b"damaged-old-session"
    context.storage_state.assert_awaited_once()
    again = runner.invoke(app, ["--json", "vote", identifier, "--force"])
    assert json.loads(again.stdout)["status"] == "not_due"
    assert len(calls) == 1
    database = create_database(path)
    with Session(database) as session:
        assert len(ExecutionRepository(session).list(identifier)) == 1
        assert len(list(session.scalars(select(VoteAttemptRecord)))) == 1
    database.dispose()
