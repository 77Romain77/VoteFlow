"""Cross-origin form results require known routes and actual site evidence."""

from dataclasses import replace

import pytest

from avr.adapters.sites.priority import PRIORITY_ADAPTERS, PriorityAdapter
from avr.domain.enums import InspectionStatus, VoteStatus
from tests.adapters.test_priority import URLS, FakeBrowser, context_for
from tests.adapters.test_priority_inspection import clock as clock

SUBMIT = "https://vote.top-serveurs.net/vote/minecraft/example"
SUCCESS = "https://vote.top-serveurs.net/minecraft/vote/example/success"


class NavigationBrowser(FakeBrowser):
    def __init__(self, adapter, target, *, before_submit=False, **kwargs):
        super().__init__(adapter, URLS[0], **kwargs)
        self.target = target
        self.before_submit = before_submit

    async def snapshot(self, selectors=()):
        evidence = await super().snapshot(selectors)
        if self.clicks or self.before_submit:
            return replace(evidence, final_url=self.target)
        return evidence


@pytest.mark.parametrize("target", [SUBMIT, SUCCESS])
async def test_known_destination_accepts_confirmed_result(target, clock):
    adapter = PRIORITY_ADAPTERS[0]
    browser = NavigationBrowser(adapter, target)
    result = await adapter.vote(context_for(adapter, 0, browser))
    assert result.status is VoteStatus.SUCCESS
    assert result.metadata["page_host"] == "vote.top-serveurs.net"
    assert browser.clicks == 1
    assert browser.document_post_urls == (SUBMIT,)


@pytest.mark.parametrize(
    "target",
    [
        SUCCESS.replace("example", "another-project"),
        SUCCESS.replace("minecraft", "another-game"),
        SUCCESS.replace("/success", "/login"),
        SUCCESS.replace("vote.top-serveurs.net", "vote.top-games.net"),
        SUCCESS.replace("vote.top-serveurs.net", "other.top-serveurs.net"),
        SUCCESS.replace(".net/", ".net.invalid/"),
        SUCCESS.replace("https://", "http://"),
        SUCCESS.replace(".net/", ".net:444/"),
        SUCCESS.replace("https://", "https://user:private@"),
        SUCCESS + "?unrecognized=private",
    ],
)
async def test_unrecognized_result_keeps_submission_uncertain(target, clock):
    adapter = PRIORITY_ADAPTERS[0]
    browser = NavigationBrowser(adapter, target)
    result = await adapter.vote(context_for(adapter, 0, browser))
    assert result.status is VoteStatus.MANUAL_ACTION_REQUIRED
    assert result.error_code == "unconfirmed_submission"
    assert not result.retryable
    assert browser.clicks == 1
    assert "private" not in repr(result)


async def test_success_url_without_success_dom_is_unconfirmed(clock):
    adapter = PriorityAdapter(PRIORITY_ADAPTERS[0].recipe, result_timeout=1)
    browser = NavigationBrowser(adapter, SUCCESS, after="loading")
    result = await adapter.vote(context_for(adapter, 0, browser))
    assert result.status is VoteStatus.SITE_ERROR
    assert result.error_code == "unconfirmed_submission"
    assert not result.retryable
    assert browser.clicks == 1


@pytest.mark.parametrize("operation", ["inspect", "vote"])
async def test_result_host_is_not_trusted_before_submission(operation, clock):
    adapter = PRIORITY_ADAPTERS[0]
    browser = NavigationBrowser(
        adapter, SUCCESS, before_submit=True, start="success"
    )
    result = await getattr(adapter, operation)(
        context_for(adapter, 0, browser)
    )
    assert result.status.value == "manual_action_required"
    assert result.error_code == "external_redirect"
    assert not browser.clicks and not browser.fills


async def test_unverified_alias_does_not_inherit_form_destinations(clock):
    adapter = PRIORITY_ADAPTERS[0]
    browser = NavigationBrowser(adapter, SUCCESS)
    browser.url = URLS[0].replace("top-serveurs.net", "top-games.net")
    context = context_for(adapter, 0, browser)
    context = replace(
        context, project=replace(context.project, source_url=browser.url)
    )
    result = await adapter.vote(context)
    assert result.error_code == "unconfirmed_submission"
    assert not browser.document_post_urls
    assert browser.clicks == 1


def test_vote_destination_is_not_a_project_alias():
    adapter = PRIORITY_ADAPTERS[0]
    assert "vote.top-serveurs.net" not in adapter.metadata.domains
    with pytest.raises(ValueError, match="unsupported host"):
        adapter.parse_url(SUCCESS)


async def test_inspection_keeps_the_original_project_identity(clock):
    adapter = PRIORITY_ADAPTERS[0]
    browser = FakeBrowser(adapter, URLS[0])
    result = await adapter.inspect(context_for(adapter, 0, browser))
    assert result.status is InspectionStatus.COMPLETED
    assert not browser.document_post_urls
    assert not browser.clicks
