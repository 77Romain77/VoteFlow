import inspect
from datetime import timedelta
from urllib.parse import urlparse

import pytest

from avr.adapters.sites import default_registry


@pytest.mark.parametrize(
    "adapter",
    default_registry().all(),
    ids=lambda item: item.metadata.identifier,
)
def test_registered_adapter_metadata_conformance(adapter: object) -> None:
    metadata = adapter.metadata
    assert metadata.identifier
    assert metadata.name
    assert metadata.default_cooldown > timedelta(0)
    assert metadata.url_patterns
    for domain in metadata.domains:
        assert (
            domain
            and "://" not in domain
            and urlparse(f"https://{domain}").hostname
        )
    capabilities = metadata.capabilities
    assert not (capabilities.direct_http and capabilities.browser_required)
    module_source = inspect.getsource(inspect.getmodule(type(adapter)))
    if capabilities.direct_http:
        assert "httpx" not in module_source.casefold()
    if capabilities.browser_required:
        assert "playwright" not in module_source.casefold()


def test_registry_construction_is_deterministic_and_side_effect_free() -> None:
    first = [
        adapter.metadata.identifier for adapter in default_registry().all()
    ]
    second = [
        adapter.metadata.identifier for adapter in default_registry().all()
    ]
    assert first == sorted(first) == second
    assert len(first) == len(set(first))
