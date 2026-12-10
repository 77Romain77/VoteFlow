"""Fixture-backed parsers and bounded workflows for the Task #6 sites."""

from dataclasses import dataclass
from datetime import timedelta
from html.parser import HTMLParser
from urllib.parse import urlparse

from avr.adapters.families.path_browser import (
    BrowserSiteConfig,
    PathBrowserAdapter,
)
from avr.browser.client import BrowserEvidence
from avr.domain.enums import InspectionStatus, MigrationMaturity, VoteStatus
from avr.domain.models import VoteContext
from avr.domain.results import InspectionResult, VoteResult


@dataclass(frozen=True, slots=True)
class TaskSixEvidence:
    """Parsed form and outcome facts from one minimized fixture."""

    nickname_control: bool
    submit_control: bool
    outcome: str


class _FixtureParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.controls: list[tuple[str, dict[str, str | None]]] = []
        self.containers: list[set[str]] = []
        self.text: list[str] = []

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        values = dict(attrs)
        if tag in {"input", "button"}:
            self.controls.append((tag, values))
        self.containers.append(set((values.get("class") or "").split()))

    def handle_data(self, data: str) -> None:
        self.text.append(data)


def assess_task_six_fixture(identifier: str, html: str) -> TaskSixEvidence:
    """Interpret only the selectors and exact messages established by
    legacy evidence.
    """
    parser = _FixtureParser()
    parser.feed(html)
    text = " ".join(" ".join(parser.text).split())
    folded = text.casefold()
    if identifier == "minecraftiplist-com":
        nickname = any(
            tag == "input" and attrs.get("id") == "username"
            for tag, attrs in parser.controls
        )
        submit = any(
            tag == "button"
            and attrs.get("type") == "submit"
            and attrs.get("data-login") == "true"
            for tag, attrs in parser.controls
        )
        success_classes = {"vue-notification", "success"}
        success_text = "vote accepted"
        failure_classes = {"vue-notification", "error"}
    elif identifier in {
        "trackingservers-cloud",
        "minecraftsurvivalservers-net",
    }:
        nickname = any(
            tag == "input"
            and attrs.get("name") == "username"
            and attrs.get("data-main-content") == "true"
            for tag, attrs in parser.controls
        )
        submit = any(
            tag == "button"
            and attrs.get("type") == "submit"
            and attrs.get("data-main-content") == "true"
            for tag, attrs in parser.controls
        )
        success_classes = {"success", "message"}
        success_text = "vote accepted"
        failure_classes = {
            "red" if identifier == "trackingservers-cloud" else "error",
            "message",
        }
    else:
        raise ValueError(identifier)
    if success_text in folded and any(
        success_classes <= classes for classes in parser.containers
    ):
        outcome = "success"
    elif any(failure_classes <= classes for classes in parser.containers):
        outcome = (
            "not_due"
            if "must wait until tomorrow" in folded
            or "already voted" in folded
            else "failure"
        )
    elif "captcha" in folded or "verification required" in folded:
        outcome = "manual"
    else:
        outcome = "eligible" if nickname and submit else "unknown"
    return TaskSixEvidence(nickname, submit, outcome)


def _result(
    context: VoteContext,
    status: VoteStatus,
    message: str,
    code: str | None = None,
) -> VoteResult:
    return VoteResult(status, message, context.now, error_code=code)


@dataclass(frozen=True, slots=True)
class _Workflow:
    nickname: str
    submit: str
    success: str
    success_text: str
    failure: str
    already_voted: str


class TaskSixBrowserAdapter(PathBrowserAdapter):
    """Execute one independently proven Task #6 browser interaction."""

    def __init__(self, config: BrowserSiteConfig, workflow: _Workflow) -> None:
        super().__init__(config)
        self.workflow = workflow

    def _safe(self, evidence: BrowserEvidence, external_id: str) -> bool:
        try:
            parsed_url = urlparse(evidence.final_url)
            parsed_project = self.parse_url(evidence.final_url)
            return (
                parsed_url.scheme == "https"
                and parsed_url.hostname == self.config.domains[0]
                and parsed_url.port is None
                and parsed_url.username is None
                and parsed_url.password is None
                and not parsed_url.params
                and not parsed_url.query
                and not parsed_url.fragment
                and parsed_project.external_id == external_id
                and parsed_project.canonical_url == evidence.final_url
            )
        except ValueError:
            return False

    async def inspect(self, context: VoteContext) -> InspectionResult:
        """Navigate and snapshot the fixture-proven controls without
        mutating the page.
        """
        if not context.project.nickname:
            return InspectionResult(
                InspectionStatus.CONFIGURATION_ERROR,
                "Nickname is required",
                context.now,
                error_code="nickname",
            )
        if context.browser is None:
            return InspectionResult(
                InspectionStatus.CONFIGURATION_ERROR,
                "Browser transport unavailable",
                context.now,
                error_code="browser_missing",
            )
        selectors = (
            self.workflow.nickname,
            self.workflow.submit,
            self.workflow.success,
            self.workflow.failure,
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
                    return InspectionResult(
                        InspectionStatus.NETWORK_ERROR,
                        "Browser navigation failed",
                        context.now,
                        error_code="navigation",
                    )
                if not self._safe(initial, context.project.external_id):
                    return InspectionResult(
                        InspectionStatus.SITE_CHANGED,
                        "Unexpected browser destination",
                        context.now,
                        error_code="unsafe_navigation",
                    )
                evidence = await session.snapshot(selectors)
        except Exception:
            return InspectionResult(
                InspectionStatus.NETWORK_ERROR,
                "Browser initialization failed",
                context.now,
                error_code="browser_launch",
            )
        folded = evidence.visible_text.casefold()
        matched = set(evidence.matched_selectors)
        if "captcha" in folded or "verification required" in folded:
            return InspectionResult(
                InspectionStatus.MANUAL_ACTION_REQUIRED,
                "Manual verification is required",
                context.now,
                error_code="verification",
            )
        if (
            self.workflow.failure in matched
            and self.workflow.already_voted in folded
        ):
            return InspectionResult(
                InspectionStatus.NOT_DUE,
                f"{self.metadata.name} reports an existing vote",
                context.now,
            )
        if not {self.workflow.nickname, self.workflow.submit} <= matched:
            return InspectionResult(
                InspectionStatus.SITE_CHANGED,
                "Expected vote form is absent",
                context.now,
                error_code="form_changed",
            )
        return InspectionResult(
            InspectionStatus.COMPLETED,
            "Vote form compatibility inspection completed",
            context.now,
        )

    async def vote(self, context: VoteContext) -> VoteResult:
        """Fill the proven nickname control, click once, and require
        exact result evidence.
        """
        nickname = context.project.nickname
        if not nickname:
            return _result(
                context,
                VoteStatus.CONFIGURATION_ERROR,
                "Nickname is required",
                "nickname",
            )
        if context.browser is None:
            return _result(
                context,
                VoteStatus.CONFIGURATION_ERROR,
                "Browser transport unavailable",
                "browser_missing",
            )
        selectors = (
            self.workflow.nickname,
            self.workflow.submit,
            self.workflow.success,
            self.workflow.failure,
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
                        context,
                        VoteStatus.NETWORK_ERROR,
                        "Browser navigation failed",
                        "navigation",
                    )
                if not self._safe(initial, context.project.external_id):
                    return _result(
                        context,
                        VoteStatus.SITE_ERROR,
                        "Unexpected browser destination",
                        "unsafe_navigation",
                    )
                initial = await session.snapshot(selectors)
                folded = initial.visible_text.casefold()
                if "captcha" in folded or "verification required" in folded:
                    return _result(
                        context,
                        VoteStatus.MANUAL_ACTION_REQUIRED,
                        "Manual verification is required",
                        "verification",
                    )
                if not {self.workflow.nickname, self.workflow.submit} <= set(
                    initial.matched_selectors
                ):
                    return _result(
                        context,
                        VoteStatus.SITE_ERROR,
                        "Expected vote form is absent",
                        "form_changed",
                    )
                try:
                    await session.fill(self.workflow.nickname, nickname)
                    await session.click(self.workflow.submit)
                    outcome = await session.wait_for_any(
                        (self.workflow.success, self.workflow.failure)
                    )
                except Exception:
                    return _result(
                        context,
                        VoteStatus.SITE_ERROR,
                        "Vote result is ambiguous",
                        "ambiguous_after_action",
                    )
        except Exception:
            return _result(
                context,
                VoteStatus.NETWORK_ERROR,
                "Browser initialization failed",
                "browser_launch",
            )
        if not self._safe(outcome, context.project.external_id):
            return _result(
                context,
                VoteStatus.SITE_ERROR,
                "Unexpected post-action destination",
                "unsafe_redirect",
            )
        matched = set(outcome.matched_selectors)
        folded = outcome.visible_text.casefold()
        if (
            outcome.action_performed
            and self.workflow.success in matched
            and self.workflow.success_text.casefold() in folded
        ):
            return _result(
                context,
                VoteStatus.SUCCESS,
                f"{self.metadata.name} accepted the vote",
            )
        if self.workflow.failure in matched:
            if self.workflow.already_voted in folded:
                return _result(
                    context,
                    VoteStatus.NOT_DUE,
                    f"{self.metadata.name} reports an existing vote",
                )
            return _result(
                context,
                VoteStatus.SITE_ERROR,
                f"{self.metadata.name} rejected the vote",
                "site_failure",
            )
        if "captcha" in folded or "verification required" in folded:
            return _result(
                context,
                VoteStatus.MANUAL_ACTION_REQUIRED,
                "Manual verification is required",
                "verification",
            )
        return _result(
            context,
            VoteStatus.SITE_ERROR,
            "Vote result is ambiguous",
            "ambiguous_after_action",
        )


def _adapter(
    identifier: str,
    name: str,
    domain: str,
    path: str,
    canonical: str,
    workflow: _Workflow,
) -> TaskSixBrowserAdapter:
    return TaskSixBrowserAdapter(
        BrowserSiteConfig(
            identifier,
            name,
            (domain,),
            path,
            canonical,
            timedelta(hours=24),
            maturity=MigrationMaturity.EXECUTABLE,
        ),
        workflow,
    )


MINECRAFT_IP_LIST = _adapter(
    "minecraftiplist-com",
    "Minecraft IP List",
    "minecraftiplist.com",
    r"/server/(?P<id>[A-Za-z0-9-]+)/?(?:vote/?)?",
    "https://minecraftiplist.com/server/{id}/vote",
    _Workflow(
        "#username",
        'button[type="submit"]:has(img[alt="Login"])',
        ".vue-notification.success",
        "Vote accepted",
        ".vue-notification.error",
        "already voted",
    ),
)
TRACKING_SERVERS = _adapter(
    "trackingservers-cloud",
    "Tracking Servers",
    "trackingservers.cloud",
    r"/server/(?:vote/)?(?P<id>[a-z0-9-]+)/?",
    "https://trackingservers.cloud/server/vote/{id}",
    _Workflow(
        '#main-content input[name="username"]',
        '#main-content button[type="submit"]',
        "div.success.message",
        "Vote accepted",
        "div.red.message",
        "must wait until tomorrow",
    ),
)
SURVIVAL_SERVERS = _adapter(
    "minecraftsurvivalservers-net",
    "Minecraft Survival Servers",
    "minecraftsurvivalservers.net",
    r"/server/(?P<id>\d+)/?(?:vote/?)?",
    "https://minecraftsurvivalservers.net/server/{id}/vote",
    _Workflow(
        '#main-content input[name="username"][required]',
        '#main-content button[name="submit"][type="submit"]',
        "div.success.message",
        "Vote accepted",
        "div.error.message",
        "must wait until tomorrow",
    ),
)
