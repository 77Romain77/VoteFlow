"""Retain completed browser sessions for explicit operator observation."""

import asyncio
import logging
from contextlib import AsyncExitStack
from types import TracebackType

from playwright.async_api import Page

from avr.browser.errors import BrowserError, browser_error_kind

logger = logging.getLogger(__name__)


class BrowserDebugController:
    """Own deferred browser cleanup without repeating adapter actions."""

    def __init__(self) -> None:
        self._resources = AsyncExitStack()
        self._pages: list[Page] = []

    async def __aenter__(self) -> BrowserDebugController:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.close()

    def retain(self, page: Page, resources: AsyncExitStack) -> None:
        """Take ownership of a session's page, context, browser and driver."""
        self._pages.append(page)
        self._resources.push_async_callback(resources.aclose)

    @property
    def has_open_pages(self) -> bool:
        """Report whether an operation's original page remains open."""
        return any(not page.is_closed() for page in self._pages)

    async def wait_for_close(self) -> None:
        """Wait for window closure or cancellation without reading the DOM."""
        while self.has_open_pages:
            await asyncio.sleep(0.25)

    async def close(self) -> None:
        """Release resources without revising the completed result."""
        self._pages.clear()
        try:
            await self._resources.aclose()
        except BrowserError as exc:
            kind = browser_error_kind(exc)
            if kind != "closed":
                logger.warning("Browser debug cleanup failed (%s)", kind)
