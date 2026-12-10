"""Evidence-bounded Task #8 browser adapters and inspections."""

import re
from dataclasses import dataclass
from datetime import timedelta
from html.parser import HTMLParser
from types import MappingProxyType
from typing import override
from urllib.parse import urlparse

from avr.adapters.families import BrowserSiteConfig, PathBrowserAdapter
from avr.domain.enums import InspectionStatus, MigrationMaturity, VoteStatus
from avr.domain.models import ParsedProject, VoteContext
from avr.domain.results import InspectionResult, VoteResult


def _exact_destination(
    adapter: PathBrowserAdapter,
    url: str,
    external_id: str,
    *,
    fragment: str = "",
) -> bool:
    try:
        parsed = urlparse(url)
        project = adapter.parse_url(url)
        canonical = urlparse(project.canonical_url)
        return (
            parsed.scheme == "https"
            and parsed.hostname == canonical.hostname
            and parsed.port is None
            and parsed.username is None
            and parsed.password is None
            and not parsed.params
            and not parsed.query
            and parsed.fragment == fragment
            and project.external_id == external_id
            and project.canonical_url == url
        )
    except ValueError:
        return False


def _inspection(
    status: InspectionStatus, message: str, context: VoteContext
) -> InspectionResult:
    return InspectionResult(status, message, context.now)


@dataclass(frozen=True, slots=True)
class OwnedTextEvidence:
    """Text markers that are meaningful only inside an adapter-owned
    selector.
    """

    selector: str
    markers: tuple[str, ...]


class HistoricalReadOnlyAdapter(PathBrowserAdapter):
    """Inspect one fixture-backed historical form without performing
    mutations.
    """

    def __init__(
        self,
        config: BrowserSiteConfig,
        *,
        selectors: tuple[str, ...],
        required: frozenset[str],
        not_due: tuple[OwnedTextEvidence, ...],
        manual_text: tuple[str, ...],
        manual_selectors: frozenset[str] = frozenset(),
        fragment: str = "",
    ) -> None:
        super().__init__(config)
        self._selectors = selectors
        self._required = required
        self._not_due = not_due
        self._manual_text = manual_text
        self._manual_selectors = manual_selectors
        self._fragment = fragment

    async def inspect(self, context: VoteContext) -> InspectionResult:
        """Navigate and snapshot only adapter-owned historical selectors."""
        if not context.project.nickname:
            return _inspection(
                InspectionStatus.CONFIGURATION_ERROR,
                "Nickname is required",
                context,
            )
        if context.browser is None:
            return _inspection(
                InspectionStatus.CONFIGURATION_ERROR,
                "Browser transport unavailable",
                context,
            )
        try:
            async with context.browser.session(
                proxy_url=context.proxy_url
            ) as session:
                try:
                    destination = await session.navigate(
                        context.project.source_url
                    )
                except Exception:
                    return _inspection(
                        InspectionStatus.NETWORK_ERROR,
                        "Browser navigation failed",
                        context,
                    )
                if not _exact_destination(
                    self,
                    destination.final_url,
                    context.project.external_id,
                    fragment=self._fragment,
                ):
                    return _inspection(
                        InspectionStatus.SITE_CHANGED,
                        "Unexpected browser destination",
                        context,
                    )
                evidence = await session.snapshot(self._selectors)
        except Exception:
            return _inspection(
                InspectionStatus.NETWORK_ERROR,
                "Browser initialization failed",
                context,
            )
        folded = evidence.visible_text.casefold()
        matched = set(evidence.matched_selectors)
        if self._manual_selectors & matched or any(
            marker in folded for marker in self._manual_text
        ):
            return _inspection(
                InspectionStatus.MANUAL_ACTION_REQUIRED,
                "Historical verification or authentication is present",
                context,
            )
        if any(
            state.selector in matched
            and any(marker in folded for marker in state.markers)
            for state in self._not_due
        ):
            return _inspection(
                InspectionStatus.NOT_DUE,
                "An existing vote was reported",
                context,
            )
        if not self._required <= set(evidence.matched_selectors):
            return _inspection(
                InspectionStatus.SITE_CHANGED,
                "Expected vote form is absent",
                context,
            )
        return _inspection(
            InspectionStatus.COMPLETED,
            "Vote form compatibility inspection completed",
            context,
        )


class ManualOnlyHistoricalAdapter(HistoricalReadOnlyAdapter):
    """Expose read-only inspection while refusing historically unsafe
    voting.
    """

    async def vote(self, context: VoteContext) -> VoteResult:
        """Require manual voting without opening a browser session."""
        return VoteResult(
            VoteStatus.MANUAL_ACTION_REQUIRED,
            (
                "Historical evidence disables CraftList a"
                "utomation because of blocking risk"
            ),
            context.now,
            error_code="manual_only",
        )


class MinecraftServersAdapter(HistoricalReadOnlyAdapter):
    """Execute the independently proven MinecraftServers.org browser recipe."""

    _selectors = (
        "#vote-form #username",
        '#vote-form button[type="submit"]',
        ".auth-msg",
    )

    def __init__(self) -> None:
        super().__init__(
            BrowserSiteConfig(
                "minecraftservers-org",
                "MinecraftServers.org",
                ("minecraftservers.org", "www.minecraftservers.org"),
                r"/vote/(?P<id>\d+)",
                "https://minecraftservers.org/vote/{id}",
                timedelta(hours=24),
                maturity=MigrationMaturity.EXECUTABLE,
            ),
            selectors=self._selectors,
            required=frozenset(self._selectors[:2]),
            not_due=(
                OwnedTextEvidence(
                    ".auth-msg", ("already voted", "daily voting limit")
                ),
            ),
            manual_text=("captcha", "verification required"),
        )

    async def vote(self, context: VoteContext) -> VoteResult:
        """Fill the proven username field, click once, and verify the
        exact result.
        """
        if not context.project.nickname:
            return VoteResult(
                VoteStatus.CONFIGURATION_ERROR,
                "Nickname is required",
                context.now,
            )
        if context.browser is None:
            return VoteResult(
                VoteStatus.CONFIGURATION_ERROR,
                "Browser transport unavailable",
                context.now,
            )
        try:
            async with context.browser.session(
                proxy_url=context.proxy_url
            ) as session:
                initial = await session.navigate(context.project.source_url)
                if not _exact_destination(
                    self, initial.final_url, context.project.external_id
                ):
                    return VoteResult(
                        VoteStatus.SITE_ERROR,
                        "Unsafe destination",
                        context.now,
                    )
                initial = await session.snapshot(self._selectors)
                folded = initial.visible_text.casefold()
                matched = set(initial.matched_selectors)
                if "captcha" in folded or "verification required" in folded:
                    return VoteResult(
                        VoteStatus.MANUAL_ACTION_REQUIRED,
                        "Manual verification is required",
                        context.now,
                    )
                if ".auth-msg" in matched and (
                    "already voted" in folded or "daily voting limit" in folded
                ):
                    cooldown = parse_minecraftservers_cooldown(
                        initial.visible_text
                    )
                    return VoteResult(
                        VoteStatus.NOT_DUE,
                        "MinecraftServers.org reports an existing vote",
                        context.now,
                        detected_cooldown=cooldown,
                        next_eligible_at=context.now + cooldown
                        if cooldown is not None
                        else None,
                    )
                if not set(self._selectors[:2]) <= set(
                    initial.matched_selectors
                ):
                    return VoteResult(
                        VoteStatus.SITE_ERROR,
                        "Expected vote form is absent",
                        context.now,
                    )
                try:
                    await session.fill(
                        "#vote-form #username", context.project.nickname
                    )
                    await session.click('#vote-form button[type="submit"]')
                    result = await session.wait_for_any((".auth-msg",))
                except Exception:
                    return VoteResult(
                        VoteStatus.SITE_ERROR,
                        "Vote result is ambiguous",
                        context.now,
                    )
        except Exception:
            return VoteResult(
                VoteStatus.NETWORK_ERROR,
                "Browser operation failed",
                context.now,
            )
        if not _exact_destination(
            self, result.final_url, context.project.external_id
        ):
            return VoteResult(
                VoteStatus.SITE_ERROR,
                "Unsafe post-action destination",
                context.now,
            )
        text = result.visible_text.casefold()
        if (
            result.action_performed
            and ".auth-msg" in set(result.matched_selectors)
            and (
                "vote recorded for this server" in text
                or "thanks for voting" in text
            )
        ):
            return VoteResult(
                VoteStatus.SUCCESS,
                "MinecraftServers.org recorded the vote",
                context.now,
            )
        if ".auth-msg" in set(result.matched_selectors) and (
            "already voted" in text or "daily voting limit" in text
        ):
            return VoteResult(
                VoteStatus.NOT_DUE,
                "An existing vote was reported",
                context.now,
            )
        return VoteResult(
            VoteStatus.SITE_ERROR, "Vote result is ambiguous", context.now
        )


class TopGExecutableAdapter(HistoricalReadOnlyAdapter):
    """Execute TopG's independent, challenge-gated browser workflow."""

    _topg_path = re.compile(r"/(?P<game>[a-z0-9-]+)/(?P<id>server-\d+)/?")
    _selectors = (
        "#vote",
        "#game_user",
        "#submit",
        ".alert.alert-success",
        ".alert.alert-danger",
        ".alert.alert-warning",
        "#vote .h-captcha",
    )

    def __init__(self) -> None:
        super().__init__(
            BrowserSiteConfig(
                "topg-org",
                "TopG",
                ("topg.org",),
                r"/invalid/(?P<id>never)",
                "https://topg.org/{id}",
                timedelta(hours=12),
                maturity=MigrationMaturity.EXECUTABLE,
            ),
            selectors=self._selectors,
            required=frozenset(("#vote", "#game_user", "#submit")),
            not_due=(
                OwnedTextEvidence(".alert.alert-warning", ("already voted",)),
            ),
            manual_text=(
                "verification required",
                "login to vote",
                "connect with a social network",
            ),
            manual_selectors=frozenset(("#vote .h-captcha",)),
        )

    @override
    def parse_url(self, url: str) -> ParsedProject:
        """Parse TopG's exact game namespace and server identifier."""
        parsed = urlparse(url)
        if (
            parsed.scheme not in {"http", "https"}
            or parsed.hostname != "topg.org"
        ):
            raise ValueError(url)
        match = self._topg_path.fullmatch(parsed.path)
        if match is None:
            raise ValueError(url)
        game, identifier = match.group("game"), match.group("id")
        return ParsedProject(
            identifier,
            f"https://topg.org/{game}/{identifier}",
            MappingProxyType({"game": game}),
        )

    async def vote(self, context: VoteContext) -> VoteResult:
        """Submit once only when no historical login or challenge marker
        is present.
        """
        if not context.project.nickname:
            return VoteResult(
                VoteStatus.CONFIGURATION_ERROR,
                "Nickname is required",
                context.now,
            )
        if context.browser is None:
            return VoteResult(
                VoteStatus.CONFIGURATION_ERROR,
                "Browser transport unavailable",
                context.now,
            )
        try:
            async with context.browser.session(
                proxy_url=context.proxy_url
            ) as session:
                initial = await session.navigate(context.project.source_url)
                if not _exact_destination(
                    self, initial.final_url, context.project.external_id
                ):
                    return VoteResult(
                        VoteStatus.SITE_ERROR,
                        "Unsafe destination",
                        context.now,
                    )
                initial = await session.snapshot(self._selectors)
                folded = initial.visible_text.casefold()
                matched = set(initial.matched_selectors)
                if (
                    any(
                        x in folded
                        for x in (
                            "verification required",
                            "login to vote",
                            "connect with a social network",
                        )
                    )
                    or "#vote .h-captcha" in initial.matched_selectors
                ):
                    return VoteResult(
                        VoteStatus.MANUAL_ACTION_REQUIRED,
                        "Manual verification or login is required",
                        context.now,
                    )
                if (
                    ".alert.alert-warning" in matched
                    and "already voted" in folded
                ):
                    cooldown = parse_topg_cooldown(initial.visible_text)
                    if cooldown is None:
                        return VoteResult(
                            VoteStatus.SITE_ERROR,
                            "TopG cooldown evidence is ambiguous",
                            context.now,
                        )
                    return VoteResult(
                        VoteStatus.NOT_DUE,
                        "TopG reports an existing vote",
                        context.now,
                        detected_cooldown=cooldown,
                        next_eligible_at=context.now + cooldown,
                    )
                if not {"#vote", "#game_user", "#submit"} <= set(
                    initial.matched_selectors
                ):
                    return VoteResult(
                        VoteStatus.SITE_ERROR,
                        "Expected vote form is absent",
                        context.now,
                    )
                try:
                    await session.fill("#game_user", context.project.nickname)
                    await session.click("#submit")
                    result = await session.wait_for_any(
                        (
                            ".alert.alert-success",
                            ".alert.alert-danger",
                            ".alert.alert-warning",
                        )
                    )
                except Exception:
                    return VoteResult(
                        VoteStatus.SITE_ERROR,
                        "Vote result is ambiguous",
                        context.now,
                    )
        except Exception:
            return VoteResult(
                VoteStatus.NETWORK_ERROR,
                "Browser operation failed",
                context.now,
            )
        if not _exact_destination(
            self, result.final_url, context.project.external_id
        ):
            return VoteResult(
                VoteStatus.SITE_ERROR,
                "Unsafe post-action destination",
                context.now,
            )
        matched = set(result.matched_selectors)
        folded = result.visible_text.casefold()
        if (
            result.action_performed
            and ".alert.alert-success" in matched
            and "voted successfully" in folded
        ):
            return VoteResult(
                VoteStatus.SUCCESS, "TopG recorded the vote", context.now
            )
        if "already voted" in folded and ".alert.alert-warning" in matched:
            return VoteResult(
                VoteStatus.NOT_DUE,
                "TopG reports an existing vote",
                context.now,
            )
        if "verification required" in folded:
            return VoteResult(
                VoteStatus.MANUAL_ACTION_REQUIRED,
                "Manual verification is required",
                context.now,
            )
        return VoteResult(
            VoteStatus.SITE_ERROR, "Vote result is ambiguous", context.now
        )


MINECRAFT_SERVERS = MinecraftServersAdapter()
TOPG = TopGExecutableAdapter()


def parse_minecraftservers_cooldown(text: str) -> timedelta | None:
    """Parse only the historical hours/minutes remaining-vote grammar."""
    if not (
        "already voted" in text.casefold()
        or "daily voting limit" in text.casefold()
    ):
        return None
    hours = re.search(r"(?<!\d)(\d{1,2})\s+hours?\b", text, re.IGNORECASE)
    minutes = re.search(r"(?<!\d)(\d{1,2})\s+minutes?\b", text, re.IGNORECASE)
    if hours is None and minutes is None:
        return None
    return timedelta(
        hours=int(hours.group(1)) if hours else 0,
        minutes=int(minutes.group(1)) if minutes else 0,
    )


def parse_topg_cooldown(text: str) -> timedelta | None:
    """Parse TopG's bounded relative hour/min/sec already-voted grammar."""
    folded = " ".join(text.casefold().split())
    if "already voted" not in folded:
        return None
    matches = re.findall(r"(?<!\d)(\d{1,2})\s+(hour|min|sec)\b", folded)
    if not matches:
        return None
    values: dict[str, int] = {}
    for value, unit in matches:
        if unit in values:
            return None
        values[unit] = int(value)
    return timedelta(
        hours=values.get("hour", 0),
        minutes=values.get("min", 0),
        seconds=values.get("sec", 0),
    )


class _FixtureParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.ids: set[str] = set()
        self.classes: set[str] = set()
        self.names: set[str] = set()
        self.text: list[str] = []
        self.submit_in_vote_form = False
        self.submit_button = False
        self._vote_form_depth = 0

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        values = dict(attrs)
        identifier = values.get("id")
        if identifier:
            self.ids.add(identifier)
        if name := values.get("name"):
            self.names.add(name)
        self.classes.update((values.get("class") or "").split())
        if tag == "button" and values.get("type") == "submit":
            self.submit_button = True
        if tag == "form" and identifier == "vote-form":
            self._vote_form_depth = 1
        elif self._vote_form_depth:
            self._vote_form_depth += 1
            if tag == "button" and values.get("type") == "submit":
                self.submit_in_vote_form = True

    def handle_endtag(self, tag: str) -> None:
        if self._vote_form_depth:
            self._vote_form_depth -= 1

    def handle_data(self, data: str) -> None:
        self.text.append(data)


def assess_task_eight_fixture(identifier: str, html: str) -> str:
    """Classify minimized historical Task #8 evidence without side effects."""
    parser = _FixtureParser()
    parser.feed(html)
    text = " ".join(" ".join(parser.text).split()).casefold()
    if identifier == "minecraftservers-org":
        owned = "auth-msg" in parser.classes
        if "captcha" in parser.classes or "captcha" in text:
            return "manual"
        if owned and ("already voted" in text or "daily voting limit" in text):
            return "not_due"
        if owned and (
            "thanks for voting" in text
            or "vote recorded for this server" in text
        ):
            return "success"
        if owned and text:
            return "failure"
        if {
            "vote-form",
            "username",
        } <= parser.ids and parser.submit_in_vote_form:
            return "eligible"
    evidence = {
        "topcraft-ru": ("tooltip-inner", "already voted"),
        "mctop-su": ("tooltip-inner", "already voted"),
        "craftlist-org": ("vote-status", "next vote"),
        "topservers-com": ("alert-warning", "must wait until tomorrow"),
    }
    if identifier in evidence:
        selector_class, marker = evidence[identifier]
        if selector_class in parser.classes and marker in text:
            return "not_due"
        if (
            "captcha" in text
            or "robot" in text
            or "second anti-bot validation" in text
        ):
            return "manual"
        if identifier in {"topcraft-ru", "mctop-su"} and (
            {"userLoginWrap"} <= parser.ids
            and "nick" in parser.names
            and "voteBtn" in parser.classes
        ):
            return "eligible"
        if (
            identifier == "craftlist-org"
            and {
                "sidebar",
                "card-body",
                "btn",
            }
            <= parser.classes
        ):
            return "eligible"
        if identifier == "topservers-com":
            if "alert-error" in parser.classes:
                return "failure"
            if "alert-success" in parser.classes:
                return "success"
            if {"voteForm", "username"} <= parser.ids and parser.submit_button:
                return "eligible"
        return "unknown"
    if identifier == "topg-org":
        if "h-captcha" in parser.classes:
            return "manual"
        if "alert-warning" in parser.classes and "already voted" in text:
            return "not_due"
        if "alert-success" in parser.classes and "voted successfully" in text:
            return "success"
        if (
            "alert-danger" in parser.classes
            or "login to vote" in text
            or "connect with a social network" in text
        ):
            return "manual"
        if {"vote", "game_user", "submit"} <= parser.ids:
            return "eligible"
    return "unknown"
