"""Pure parsers for historical Task #4 browser evidence."""

import re
from dataclasses import dataclass
from datetime import timedelta
from html.parser import HTMLParser


@dataclass(frozen=True, slots=True)
class BrowserVoteEvidence:
    """Narrow browser form and outcome evidence discovered in a fixture."""

    nickname_field: str | None
    submit_control: str | None
    outcome: str
    cooldown: timedelta | None = None


class _EvidenceParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.ids: set[str] = set()
        self.classes: set[str] = set()
        self.text: list[str] = []

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        values = dict(attrs)
        if value := values.get("id"):
            self.ids.add(value)
        self.classes.update((values.get("class") or "").split())

    def handle_data(self, data: str) -> None:
        self.text.append(data)


def _parsed(html: str) -> tuple[_EvidenceParser, str]:
    parser = _EvidenceParser()
    parser.feed(html)
    return parser, " ".join(" ".join(parser.text).split())


def assess_minecraft_server_list(html: str) -> BrowserVoteEvidence:
    """Assess only the IDs and messages demonstrated by historical
    browser behavior.
    """
    parser, text = _parsed(html)
    if (
        "Vote Registered" in text
        or "Vote saved. But could not connect to Votifier" in text
    ):
        outcome = "success"
    elif "already voted" in text.casefold():
        outcome = "not_due"
    elif (
        "captcha" in text.casefold()
        or "verification required" in text.casefold()
    ):
        outcome = "manual"
    elif "voteerror" in parser.ids:
        outcome = "failure"
    else:
        outcome = (
            "eligible" if {"ignnn", "voteButton"} <= parser.ids else "unknown"
        )
    return BrowserVoteEvidence(
        "ignnn" if "ignnn" in parser.ids else None,
        "voteButton" if "voteButton" in parser.ids else None,
        outcome,
    )


def assess_mclist(html: str) -> BrowserVoteEvidence:
    """Assess MCList's fixture-proven nickname, result, and verification
    states.
    """
    parser, text = _parsed(html)
    folded = text.casefold()
    if "vote has been added" in folded:
        outcome = "success"
    elif "already voted" in folded:
        outcome = "not_due"
    elif "captcha" in folded or "verification required" in folded:
        outcome = "manual"
    elif "vue-toastification__toast-body" in parser.classes:
        outcome = "failure"
    else:
        outcome = (
            "eligible" if {"nickname", "submit"} <= parser.ids else "unknown"
        )
    return BrowserVoteEvidence(
        "nickname" if "nickname" in parser.ids else None,
        "submit" if "submit" in parser.ids else None,
        outcome,
    )


def assess_topg(html: str) -> BrowserVoteEvidence:
    """Assess TopG alerts and relative cooldown without implying family
    membership.
    """
    parser, text = _parsed(html)
    folded = text.casefold()
    cooldown = None
    if "already voted" in folded:
        outcome = "not_due"
        amounts = {
            unit: int(value)
            for value, unit in re.findall(r"(\d+)\s+(hour|min|sec)", folded)
        }
        cooldown = timedelta(
            hours=amounts.get("hour", 0),
            minutes=amounts.get("min", 0),
            seconds=amounts.get("sec", 0),
        )
    elif "verification required" in folded or "login to vote" in folded:
        outcome = "manual"
    elif (
        "voted successfully" in folded
        and {"alert", "alert-success"} <= parser.classes
    ):
        outcome = "success"
    elif "alert-danger" in parser.classes:
        outcome = "failure"
    else:
        outcome = (
            "eligible" if {"game_user", "submit"} <= parser.ids else "unknown"
        )
    return BrowserVoteEvidence(
        "game_user" if "game_user" in parser.ids else None,
        "submit" if "submit" in parser.ids else None,
        outcome,
        cooldown,
    )


def assess_topservers(html: str) -> BrowserVoteEvidence:
    """Assess TopServers' structurally distinct historical browser contract."""
    parser, text = _parsed(html)
    folded = text.casefold()
    if "must wait until tomorrow" in folded:
        outcome = "not_due"
    elif "second anti-bot validation" in folded:
        outcome = "manual"
    elif "alert-success" in parser.classes:
        outcome = "success"
    elif "alert-error" in parser.classes:
        outcome = "failure"
    else:
        outcome = (
            "eligible" if {"username", "voteForm"} <= parser.ids else "unknown"
        )
    return BrowserVoteEvidence(
        "username" if "username" in parser.ids else None,
        "voteForm" if "voteForm" in parser.ids else None,
        outcome,
    )
