"""Static parsing for the observed Top Serveurs document form."""

import re
from dataclasses import dataclass, field
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from avr.adapters.sites.top_games_navigation import VoteNavigation
from avr.captcha.base import TurnstileChallenge
from avr.http.client import HttpResponse


class FormUnavailable(ValueError):
    """The bounded static form contract could not be established."""


@dataclass(frozen=True, slots=True)
class VoteForm:
    """Fresh per-execution form state; secret values stay out of repr."""

    csrf: str = field(repr=False)
    challenge: TurnstileChallenge


def browser_challenge(response: HttpResponse) -> bool:
    """Identify a WAF challenge, which this standalone solver cannot handle."""
    soup = BeautifulSoup(response.text, "html.parser")
    return (
        response.headers.get("cf-mitigated") == "challenge"
        or "_cf_chl_opt" in response.text
        or bool(soup.select_one("#challenge-running, #challenge-stage"))
        or bool(
            soup.title and "just a moment" in soup.title.get_text().casefold()
        )
    )


def _literal(config: str, name: str, *, required: bool = False) -> str | None:
    properties = re.findall(rf"\b{name}\b\s*['\"]?\s*:", config)
    matches = re.findall(
        rf"(?:^|[,\s])['\"]?{name}['\"]?\s*:\s*"
        r"(['\"])([^'\"\\]*)\1\s*(?=,|$)",
        config,
    )
    if len(matches) == len(properties) == 1:
        return str(matches[0][1])
    if required or properties:
        raise FormUnavailable("Widget configuration is not a static literal")
    return None


def parse_vote_form(
    html: str, page_url: str, navigation: VoteNavigation
) -> VoteForm:
    """Extract one exact POST form and one static standalone widget."""
    soup = BeautifulSoup(html, "html.parser")
    forms = soup.select("form#voteForm")
    if len(forms) != 1:
        raise FormUnavailable("Expected one vote form")
    form = forms[0]
    if (
        str(form.get("method", "get")).lower() != "post"
        or urljoin(page_url, str(form.get("action", "")))
        != navigation.submit_url
        or str(
            form.get("enctype", "application/x-www-form-urlencoded")
        ).lower()
        != "application/x-www-form-urlencoded"
        or not form.select_one('input[name="playername"]')
        or soup.find("base") is not None
    ):
        raise FormUnavailable("Vote form contract changed")
    csrf_inputs = form.select('input[name="_token"][type="hidden"]')
    if len(csrf_inputs) != 1:
        raise FormUnavailable("Expected one form-scoped CSRF field")
    csrf = str(csrf_inputs[0].get("value", ""))
    if not 0 < len(csrf) <= 4096:
        raise FormUnavailable("Missing or invalid CSRF field")
    widgets = soup.select("[data-sitekey].cf-turnstile")
    configurations: list[tuple[str, str | None, str | None]] = [
        (
            str(widget.get("data-sitekey", "")),
            str(widget["data-action"])
            if widget.has_attr("data-action")
            else None,
            str(widget["data-cdata"])
            if widget.has_attr("data-cdata")
            else None,
        )
        for widget in widgets
    ]
    # Read literal render configuration only. Never execute site JavaScript or
    # fetch arbitrary scripts, and reject dynamic optional values.
    for script in soup.find_all("script", src=False):
        source = script.get_text()
        configs = re.findall(
            r"turnstile\.render\(\s*['\"][^'\"]+['\"]\s*,\s*\{([^{}]*)\}\s*\)",
            source,
        )
        if len(configs) != len(re.findall(r"turnstile\.render\s*\(", source)):
            raise FormUnavailable("Dynamic widget configuration")
        for config in configs:
            if "chlPageData" in config:
                raise FormUnavailable("Browser challenge configuration")
            configurations.append(
                (
                    _literal(config, "sitekey", required=True) or "",
                    _literal(config, "action"),
                    _literal(config, "cData"),
                )
            )
    if len(configurations) != 1:
        raise FormUnavailable("Expected one static Turnstile configuration")
    sitekey, action, data = configurations[0]
    if (
        not re.fullmatch(r"[A-Za-z0-9_-]{3,256}", sitekey)
        or (
            action is not None
            and not re.fullmatch(r"[A-Za-z0-9_-]{0,32}", action)
        )
        or (
            data is not None
            and not re.fullmatch(r"[A-Za-z0-9_-]{0,512}", data)
        )
    ):
        raise FormUnavailable("Unsupported widget configuration")
    return VoteForm(csrf, TurnstileChallenge(page_url, sitekey, action, data))
