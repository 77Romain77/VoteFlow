import asyncio
import json
from collections.abc import Iterator
from contextlib import AsyncExitStack
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import urlparse

import pytest
from playwright.async_api import Page, async_playwright
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from avr.adapters.base import SiteAdapter
from avr.adapters.registry import AdapterRegistry
from avr.browser.debug import BrowserDebugController
from avr.browser.playwright_client import PlaywrightTransport
from avr.domain.enums import InspectionStatus, VoteStatus
from avr.domain.models import (
    AdapterCapabilities,
    ParsedProject,
    SiteMetadata,
    VoteContext,
)
from avr.domain.results import InspectionResult, VoteResult
from avr.persistence.repositories import ProjectRepository
from avr.services import InspectionService


class _FixtureHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = b"""<!doctype html><body>
        <input id="nickname"><button id="vote">Vote</button>
        <div id="result"></div>
        <div id="rendered"></div><div id="mutation">clicks:0</div>
        <script>
        document.querySelector('#rendered').textContent = 'rendered';
        document.querySelector('#nickname').oninput = () => {
          document.querySelector('#mutation').textContent = 'input-modified';
        };
        const cookie = document.cookie || 'no-cookie';
        const local = localStorage.getItem('local') || 'no-local';
        const session = sessionStorage.getItem('session') || 'no-session';
        document.querySelector('#result').textContent =
          `${cookie}|${local}|${session}`;
        document.querySelector('#vote').onclick = () => {
          document.querySelector('#mutation').textContent = 'clicks:1';
          document.cookie = 'scope=one'; localStorage.setItem('local', 'one');
          sessionStorage.setItem('session', 'one');
          const nickname = document.querySelector('#nickname').value;
          document.querySelector('#result').textContent =
            'accepted:' + nickname;
        };
        </script></body>"""
        if self.path == "/identity":
            body = json.dumps(
                {"request_user_agent": self.headers.get("User-Agent")}
            ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        return


@pytest.fixture(scope="module")
def local_page() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FixtureHandler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/fixture"
    finally:
        server.shutdown()
        thread.join()


class _LocalInspectionAdapter(SiteAdapter):
    """Test-only adapter proving the real inspection layering on localhost."""

    metadata = SiteMetadata(
        "local-inspection",
        "Local inspection fixture",
        AdapterCapabilities(browser_required=True),
        timedelta(hours=1),
        ("http://127.0.0.1:{port}/fixture",),
        domains=("127.0.0.1",),
        reference_catalog=False,
    )

    def parse_url(self, url: str) -> ParsedProject:
        """Accept only the test server's localhost fixture path."""
        parsed = urlparse(url)
        if (
            parsed.scheme != "http"
            or parsed.hostname != "127.0.0.1"
            or parsed.path != "/fixture"
        ):
            raise ValueError(url)
        return ParsedProject(str(parsed.port), url)

    async def inspect(self, context: VoteContext) -> InspectionResult:
        """Navigate and read fixture-owned evidence without form
        interaction.
        """
        if context.browser is None:
            return InspectionResult(
                InspectionStatus.CONFIGURATION_ERROR,
                "Browser unavailable",
                context.now,
            )
        async with context.browser.session(
            proxy_url=context.proxy_url
        ) as browser:
            await browser.navigate(context.project.source_url)
            evidence = await browser.snapshot(
                ("#nickname", "#vote", "#rendered", "#mutation")
            )
        if set(evidence.matched_selectors) != {
            "#nickname",
            "#vote",
            "#rendered",
            "#mutation",
        }:
            return InspectionResult(
                InspectionStatus.SITE_CHANGED, "Fixture changed", context.now
            )
        return InspectionResult(
            InspectionStatus.COMPLETED,
            "Local fixture inspected",
            context.now,
            metadata={"visible_text": evidence.visible_text},
        )

    async def vote(self, context: VoteContext) -> VoteResult:
        """Remain unavailable because this adapter exists only for
        inspection testing.
        """
        return VoteResult(
            VoteStatus.SKIPPED, "Test adapter never votes", context.now
        )


class _NoProxy:
    def url(self, identifier: str) -> str:
        raise AssertionError("the localhost fixture has no proxy")


@pytest.mark.asyncio
async def test_real_playwright_inspection_reads_without_form_mutation(
    local_page: str, session
) -> None:
    adapter = _LocalInspectionAdapter()
    repository = ProjectRepository(session)
    project = repository.add(
        adapter.metadata.identifier, adapter.parse_url(local_page)
    )
    service = InspectionService(
        AdapterRegistry((adapter,)),
        repository,
        _NoProxy(),
        object(),
        PlaywrightTransport(timeout_ms=1_000),
        lambda: datetime(2026, 8, 30, tzinfo=UTC),
    )

    result = await service.inspect(project.id)

    assert result.status is InspectionStatus.COMPLETED
    assert result.status.value != VoteStatus.SUCCESS.value
    assert "rendered" in result.metadata["visible_text"]
    assert "clicks:0" in result.metadata["visible_text"]
    assert "input-modified" not in result.metadata["visible_text"]
    assert "clicks:1" not in result.metadata["visible_text"]


@pytest.mark.asyncio
async def test_real_transport_actions_and_execution_storage_isolation(
    local_page: str,
) -> None:
    transport = PlaywrightTransport(timeout_ms=1_000)
    async with transport.session() as first:
        await first.navigate(local_page)
        before = await first.snapshot(("#nickname", "#vote", "#missing"))
        assert before.matched_selectors == ("#nickname", "#vote")
        assert "no-cookie|no-local|no-session" in before.visible_text
        await first.fill("#nickname", "Fixture Player")
        await first.click("#vote")
        after = await first.snapshot(("#result",))
        assert after.action_performed
        assert "accepted:Fixture Player" in after.visible_text
        with pytest.raises(RuntimeError):
            await first.click("#vote")

    async with transport.session() as second:
        isolated = await second.navigate(local_page)
        assert "no-cookie|no-local|no-session" in isolated.visible_text
        assert not isolated.action_performed


async def test_headless_identity_matches_first_request_and_navigator(
    local_page,
):
    transport = PlaywrightTransport(headless=True, timeout_ms=1000)
    async with transport.session() as session:
        evidence = await session.navigate(
            local_page.replace("/fixture", "/identity")
        )
        received = json.loads(evidence.visible_text)["request_user_agent"]
        actual = await session._page.evaluate("() => navigator.userAgent")
        assert received == actual
        assert "Chrome/" in actual and "HeadlessChrome" not in actual
        assert not evidence.action_performed


@pytest.mark.asyncio
async def test_real_transport_missing_selector_times_out_without_mutation(
    local_page: str,
) -> None:
    transport = PlaywrightTransport(timeout_ms=50)
    async with transport.session() as session:
        await session.navigate(local_page)
        with pytest.raises(PlaywrightTimeoutError):
            await session.fill("#not-present", "value")
        evidence = await session.snapshot()
        assert not evidence.action_performed


@pytest.mark.asyncio
async def test_real_transport_closes_failed_execution_before_next_session(
    local_page: str,
) -> None:
    transport = PlaywrightTransport(timeout_ms=1_000)
    with pytest.raises(RuntimeError, match="fixture execution failed"):
        async with transport.session() as failed:
            await failed.navigate(local_page)
            raise RuntimeError("fixture execution failed")

    async with transport.session() as fresh:
        evidence = await fresh.navigate(local_page)
        assert "no-cookie|no-local|no-session" in evidence.visible_text
        assert not evidence.action_performed


@pytest.mark.asyncio
async def test_state_is_scoped_to_project_and_route(local_page, tmp_path):
    base = PlaywrightTransport(timeout_ms=1000)
    bound = base.for_project(tmp_path, "alice", "proxy-one")
    async with bound.session() as first:
        await first.navigate(local_page)
        await first.fill("#nickname", "Alice")
        await first.click("#vote")
    async with bound.session() as resumed:
        evidence = await resumed.navigate(local_page)
        assert "scope=one|one|no-session" in evidence.visible_text
    other = base.for_project(tmp_path, "alice", "proxy-two")
    async with other.session() as isolated:
        evidence = await isolated.navigate(local_page)
        assert "no-cookie|no-local|no-session" in evidence.visible_text


async def test_custom_executable_reads_local_fixture_without_mutation(
    local_page,
):
    async with async_playwright() as api:
        executable = Path(api.chromium.executable_path)
    transport = PlaywrightTransport(
        executable_path=executable, timeout_ms=1000
    )
    async with transport.session() as browser:
        evidence = await browser.navigate(local_page)
        assert not evidence.action_performed
        assert "clicks:0" in evidence.visible_text


async def test_real_debug_window_survives_timeout_until_operator_closes(
    local_page, tmp_path
):
    class CapturingDebug(BrowserDebugController):
        page: Page

        def retain(self, page: Page, resources: AsyncExitStack) -> None:
            self.page = page
            super().retain(page, resources)

    async with CapturingDebug() as debug:
        bound = PlaywrightTransport(timeout_ms=50, debug=debug).for_project(
            tmp_path, "fixture", None
        )
        with pytest.raises(PlaywrightTimeoutError):
            async with bound.session() as session:
                await session.navigate(local_page)
                await session.fill("#missing", "fixture")
        assert debug.has_open_pages
        browser = debug.page.context.browser
        assert browser.is_connected()
        assert await debug.page.locator("#mutation").inner_text() == "clicks:0"
        saved = bound.state_path.read_text()
        assert json.loads(saved)["cookies"] == []
        await debug.page.evaluate("document.cookie = 'late=observation'")
        waiting = asyncio.create_task(debug.wait_for_close())
        await asyncio.sleep(0)
        assert not waiting.done()
        await debug.page.close()
        await asyncio.wait_for(waiting, timeout=5)
    assert not browser.is_connected()
    assert bound.state_path.read_text() == saved
