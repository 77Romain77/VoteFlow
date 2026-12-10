"""Independent executable browser workflows for the Task #5 targets."""

from datetime import timedelta
from urllib.parse import urlparse

from avr.adapters.families.path_browser import (
    BrowserSiteConfig,
    PathBrowserAdapter,
)
from avr.domain.enums import InspectionStatus, MigrationMaturity, VoteStatus
from avr.domain.models import VoteContext
from avr.domain.results import InspectionResult, VoteResult

_MSL_SELECTORS = ("#ignnn", "#voteButton", "#voteerror > font")
_MCLIST_SELECTORS = (
    "#nickname",
    "#submit",
    "div.xl\\:container.text-center",
    "div.Vue-Toastification__toast-body",
)


def _is_exact_project_destination(
    adapter: PathBrowserAdapter, url: str, external_id: str
) -> bool:
    """Require the adapter's exact credential-free canonical HTTPS
    project URL.
    """
    try:
        parsed = urlparse(url)
        project = adapter.parse_url(url)
        return (
            parsed.scheme == "https"
            and parsed.hostname == adapter.config.domains[0]
            and parsed.port is None
            and parsed.username is None
            and parsed.password is None
            and not parsed.params
            and not parsed.query
            and not parsed.fragment
            and project.external_id == external_id
            and project.canonical_url == url
        )
    except ValueError:
        return False


def _result(
    status: VoteStatus,
    message: str,
    context: VoteContext,
    code: str | None = None,
) -> VoteResult:
    return VoteResult(status, message, context.now, error_code=code)


def _inspection(
    status: InspectionStatus,
    message: str,
    context: VoteContext,
    code: str | None = None,
) -> InspectionResult:
    return InspectionResult(status, message, context.now, error_code=code)


async def _inspect_browser(
    adapter: PathBrowserAdapter,
    context: VoteContext,
    *,
    selectors: tuple[str, ...],
    required: set[str],
    not_due_selector: str,
) -> InspectionResult:
    """Navigate and snapshot an executable workflow without exposing
    mutation methods.
    """
    if not context.project.nickname:
        return _inspection(
            InspectionStatus.CONFIGURATION_ERROR,
            "Nickname is required",
            context,
            "nickname",
        )
    if context.browser is None:
        return _inspection(
            InspectionStatus.CONFIGURATION_ERROR,
            "Browser transport unavailable",
            context,
            "browser_missing",
        )
    try:
        async with context.browser.session(
            proxy_url=context.proxy_url
        ) as session:
            try:
                initial = await session.navigate(context.project.source_url)
            except Exception:
                return _inspection(
                    InspectionStatus.NETWORK_ERROR,
                    "Browser navigation failed",
                    context,
                    "navigation",
                )
            if not _is_exact_project_destination(
                adapter, initial.final_url, context.project.external_id
            ):
                return _inspection(
                    InspectionStatus.SITE_CHANGED,
                    "Unexpected browser destination",
                    context,
                    "unsafe_navigation",
                )
            evidence = await session.snapshot(selectors)
    except Exception:
        return _inspection(
            InspectionStatus.NETWORK_ERROR,
            "Browser initialization failed",
            context,
            "browser_launch",
        )
    folded = evidence.visible_text.casefold()
    if "captcha" in folded or "verification required" in folded:
        return _inspection(
            InspectionStatus.MANUAL_ACTION_REQUIRED,
            "Manual verification is required",
            context,
            "verification",
        )
    if "already voted" in folded and not_due_selector in set(
        evidence.matched_selectors
    ):
        return _inspection(
            InspectionStatus.NOT_DUE,
            f"{adapter.metadata.name} reports an existing vote",
            context,
        )
    if not required <= set(evidence.matched_selectors):
        return _inspection(
            InspectionStatus.SITE_CHANGED,
            "Expected vote form is absent",
            context,
            "form_changed",
        )
    return _inspection(
        InspectionStatus.COMPLETED,
        "Vote form compatibility inspection completed",
        context,
    )


class MinecraftServerListAdapter(PathBrowserAdapter):
    """Execute Minecraft-Server-List's fixture-proven browser workflow."""

    def __init__(self) -> None:
        super().__init__(
            BrowserSiteConfig(
                identifier="minecraft-server-list-com",
                name="Minecraft Server List",
                domains=("minecraft-server-list.com",),
                path_pattern=r"/server/(?P<id>\d+)/?(?:vote/?)?",
                canonical_template="https://minecraft-server-list.com/server/{id}/vote/",
                cooldown=timedelta(hours=24),
                maturity=MigrationMaturity.EXECUTABLE,
            )
        )

    async def inspect(self, context: VoteContext) -> InspectionResult:
        """Inspect the canonical form using navigation and selector
        reads only.
        """
        return await _inspect_browser(
            self,
            context,
            selectors=_MSL_SELECTORS,
            required={"#ignnn", "#voteButton"},
            not_due_selector="#voteerror > font",
        )

    async def vote(self, context: VoteContext) -> VoteResult:
        """Fill and click once, then require the historical accepted
        result message.
        """
        if not context.project.nickname:
            return _result(
                VoteStatus.CONFIGURATION_ERROR,
                "Nickname is required",
                context,
                "nickname",
            )
        if context.browser is None:
            return _result(
                VoteStatus.CONFIGURATION_ERROR,
                "Browser transport unavailable",
                context,
                "browser_missing",
            )
        try:
            async with context.browser.session(
                proxy_url=context.proxy_url
            ) as session:
                try:
                    initial = await session.navigate(
                        context.project.source_url
                    )
                except Exception:
                    return _result(
                        VoteStatus.NETWORK_ERROR,
                        "Browser navigation failed",
                        context,
                        "navigation",
                    )
                if not _is_exact_project_destination(
                    self, initial.final_url, context.project.external_id
                ):
                    return _result(
                        VoteStatus.SITE_ERROR,
                        "Unexpected browser destination",
                        context,
                        "unsafe_navigation",
                    )
                initial = await session.snapshot(_MSL_SELECTORS)
                folded = initial.visible_text.casefold()
                if "captcha" in folded or "verification required" in folded:
                    return _result(
                        VoteStatus.MANUAL_ACTION_REQUIRED,
                        "Manual verification is required",
                        context,
                        "verification",
                    )
                if not {"#ignnn", "#voteButton"} <= set(
                    initial.matched_selectors
                ):
                    return _result(
                        VoteStatus.SITE_ERROR,
                        "Expected vote form is absent",
                        context,
                        "form_changed",
                    )
                try:
                    await session.fill("#ignnn", context.project.nickname)
                    await session.click("#voteButton")
                    evidence = await session.wait_for_any(
                        ("#voteerror > font",)
                    )
                except Exception:
                    return _result(
                        VoteStatus.SITE_ERROR,
                        "Vote result is ambiguous",
                        context,
                        "ambiguous_after_action",
                    )
        except Exception:
            return _result(
                VoteStatus.NETWORK_ERROR,
                "Browser initialization failed",
                context,
                "browser_launch",
            )
        if not _is_exact_project_destination(
            self, evidence.final_url, context.project.external_id
        ):
            return _result(
                VoteStatus.SITE_ERROR,
                "Unexpected post-action destination",
                context,
                "unsafe_redirect",
            )
        text = evidence.visible_text
        if evidence.action_performed and (
            "Vote Registered" in text
            or "Vote saved. But could not connect to Votifier" in text
        ):
            return _result(
                VoteStatus.SUCCESS,
                "Minecraft Server List accepted the vote",
                context,
            )
        if "already voted" in text.casefold():
            return _result(
                VoteStatus.NOT_DUE,
                "Minecraft Server List reports an existing vote",
                context,
            )
        if (
            "captcha" in text.casefold()
            or "verification required" in text.casefold()
        ):
            return _result(
                VoteStatus.MANUAL_ACTION_REQUIRED,
                "Manual verification is required",
                context,
                "verification",
            )
        return _result(
            VoteStatus.SITE_ERROR,
            "Vote result is ambiguous",
            context,
            "ambiguous_after_action",
        )


class McListAdapter(PathBrowserAdapter):
    """Execute MCList's distinct fixture-proven browser workflow."""

    def __init__(self) -> None:
        super().__init__(
            BrowserSiteConfig(
                identifier="mclist-io",
                name="MCList.io",
                domains=("mclist.io",),
                path_pattern=r"/server/(?P<id>\d+)/?(?:vote/?)?",
                canonical_template="https://mclist.io/server/{id}/vote",
                cooldown=timedelta(hours=24),
                maturity=MigrationMaturity.EXECUTABLE,
            )
        )

    async def inspect(self, context: VoteContext) -> InspectionResult:
        """Inspect the canonical form using navigation and selector
        reads only.
        """
        return await _inspect_browser(
            self,
            context,
            selectors=_MCLIST_SELECTORS,
            required={"#nickname", "#submit"},
            not_due_selector="div.Vue-Toastification__toast-body",
        )

    async def vote(self, context: VoteContext) -> VoteResult:
        """Submit MCList once and interpret only its proven result
        containers.
        """
        if not context.project.nickname:
            return _result(
                VoteStatus.CONFIGURATION_ERROR,
                "Nickname is required",
                context,
                "nickname",
            )
        if context.browser is None:
            return _result(
                VoteStatus.CONFIGURATION_ERROR,
                "Browser transport unavailable",
                context,
                "browser_missing",
            )
        try:
            async with context.browser.session(
                proxy_url=context.proxy_url
            ) as session:
                try:
                    initial = await session.navigate(
                        context.project.source_url
                    )
                except Exception:
                    return _result(
                        VoteStatus.NETWORK_ERROR,
                        "Browser navigation failed",
                        context,
                        "navigation",
                    )
                if not _is_exact_project_destination(
                    self, initial.final_url, context.project.external_id
                ):
                    return _result(
                        VoteStatus.SITE_ERROR,
                        "Unexpected browser destination",
                        context,
                        "unsafe_navigation",
                    )
                initial = await session.snapshot(_MCLIST_SELECTORS)
                folded = initial.visible_text.casefold()
                if "captcha" in folded or "verification required" in folded:
                    return _result(
                        VoteStatus.MANUAL_ACTION_REQUIRED,
                        "Manual verification is required",
                        context,
                        "verification",
                    )
                if not {"#nickname", "#submit"} <= set(
                    initial.matched_selectors
                ):
                    return _result(
                        VoteStatus.SITE_ERROR,
                        "Expected vote form is absent",
                        context,
                        "form_changed",
                    )
                try:
                    await session.fill("#nickname", context.project.nickname)
                    await session.click("#submit")
                    evidence = await session.wait_for_any(
                        (
                            "div.xl\\:container.text-center",
                            "div.Vue-Toastification__toast-body",
                        )
                    )
                except Exception:
                    return _result(
                        VoteStatus.SITE_ERROR,
                        "Vote result is ambiguous",
                        context,
                        "ambiguous_after_action",
                    )
        except Exception:
            return _result(
                VoteStatus.NETWORK_ERROR,
                "Browser initialization failed",
                context,
                "browser_launch",
            )
        if not _is_exact_project_destination(
            self, evidence.final_url, context.project.external_id
        ):
            return _result(
                VoteStatus.SITE_ERROR,
                "Unexpected post-action destination",
                context,
                "unsafe_redirect",
            )
        text = evidence.visible_text
        matched = set(evidence.matched_selectors)
        if (
            evidence.action_performed
            and "div.xl\\:container.text-center" in matched
            and "vote has been added" in text.casefold()
        ):
            return _result(
                VoteStatus.SUCCESS, "MCList accepted the vote", context
            )
        if "div.Vue-Toastification__toast-body" in matched:
            if "already voted" in text.casefold():
                return _result(
                    VoteStatus.NOT_DUE,
                    "MCList reports an existing vote",
                    context,
                )
            return _result(
                VoteStatus.SITE_ERROR,
                "MCList rejected the vote",
                context,
                "site_failure",
            )
        if (
            "captcha" in text.casefold()
            or "verification required" in text.casefold()
        ):
            return _result(
                VoteStatus.MANUAL_ACTION_REQUIRED,
                "Manual verification is required",
                context,
                "verification",
            )
        return _result(
            VoteStatus.SITE_ERROR,
            "Vote result is ambiguous",
            context,
            "ambiguous_after_action",
        )


MINECRAFT_SERVER_LIST = MinecraftServerListAdapter()
MC_LIST = McListAdapter()
