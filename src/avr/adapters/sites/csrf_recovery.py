"""Strict evidence for serveur-minecraft's rejected native form."""

import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from avr.browser.client import BrowserEvidence


def is_csrf_rejection(message: str) -> bool:
    """Match only the observed explicit rejection, not a generic form error."""
    return (
        re.fullmatch(
            r"(?:erreur\s+)?le jeton csrf est invalide\. "
            r"veuillez renvoyer le formulaire\.",
            " ".join(message.casefold().split()),
        )
        is not None
    )


def rejected_post(evidence: BrowserEvidence, url: str) -> bool:
    """Require one completed same-page HTML POST without a challenge."""
    if (
        evidence.final_url != url
        or evidence.page_status_code != 200
        or evidence.requests_truncated
        or len(evidence.post_submit_requests) != 1
    ):
        return False
    request = evidence.post_submit_requests[0]
    return (
        request.method == "POST"
        and request.resource_type == "document"
        and request.status_code == 200
        and request.response_format == "html"
        and request.cloudflare_challenge is False
        and not request.failed
    )


def retry_form_present(evidence: BrowserEvidence, url: str) -> bool:
    """Require the rejected response's sole complete native form and token."""
    soup = BeautifulSoup(evidence.html, "html.parser")
    forms = soup.select('form[name="form"]')
    if len(forms) != 1 or soup.select_one(".alert-success"):
        return False
    form = forms[0]
    fields = form.select('input[name="form[_token]"]')
    nickname = form.select_one("#form_username")
    submit = form.select_one('button[type="submit"]')
    return (
        evidence.final_url == url
        and str(form.get("method", "")).casefold() == "post"
        and urljoin(url, str(form.get("action", ""))) == url
        and len(fields) == 1
        and not fields[0].has_attr("disabled")
        and 0 < len(str(fields[0].get("value", ""))) <= 4096
        and nickname is not None
        and not nickname.has_attr("disabled")
        and not nickname.has_attr("readonly")
        and submit is not None
        and not submit.has_attr("disabled")
    )
