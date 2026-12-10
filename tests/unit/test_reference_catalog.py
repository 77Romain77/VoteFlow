"""Machine-readable reference catalog integrity tests."""

import re
import tomllib
from collections import Counter
from pathlib import Path

from avr.adapters.sites import default_registry
from avr.domain.enums import MigrationMaturity

CATALOG = Path("docs/reference/site-catalog.toml")
DOMAIN = re.compile(
    r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$"
)
VALID_GROUPS = frozenset("ABCDE")


def load_catalog() -> dict[str, object]:
    """Load the authoritative catalog document."""
    return tomllib.loads(CATALOG.read_text())


def test_reference_catalog_statistics_and_domain_ownership() -> None:
    data = load_catalog()
    sites = data["sites"]
    statistics = data["statistics"]
    assert statistics["logical_integrations"] == len(sites)
    identifiers = [site["identifier"] for site in sites]
    assert len(identifiers) == len(set(identifiers))

    owners: dict[str, str] = {}
    alias_count = 0
    for site in sites:
        for domain in site["domains"]:
            assert DOMAIN.fullmatch(domain)
            assert not domain.startswith("www.")
            assert domain not in owners, f"{domain} owned by two integrations"
            owners[domain] = site["identifier"]
        for alias in site["aliases"]:
            assert DOMAIN.fullmatch(alias)
            assert not alias.startswith("www.")
            assert alias not in owners, (
                f"{alias} conflicts with another integration"
            )
            owners[alias] = site["identifier"]
            alias_count += 1
    assert statistics["distinct_domains"] == len(owners)
    assert statistics["primary_domains"] == sum(
        len(site["domains"]) for site in sites
    )
    assert statistics["alias_domains"] == alias_count


def test_reference_catalog_groups_maturity_and_provenance() -> None:
    data = load_catalog()
    sites = data["sites"]
    statistics = data["statistics"]
    groups = Counter(site["migration_group"] for site in sites)
    maturity = Counter(site["migration_maturity"] for site in sites)
    assert set(groups) <= VALID_GROUPS
    assert groups == statistics["migration_groups"]
    assert maturity == {
        key: value for key, value in statistics["maturity"].items() if value
    }
    assert set(maturity) <= {item.value for item in MigrationMaturity}

    for site in sites:
        assert site["reference_repository"] in {
            "justmordeckai",
            "serega-multivotemv3",
        }
        reference_file = Path(site["reference_file"])
        assert reference_file == Path("projects.js")
        assert not reference_file.is_absolute()
        assert ".." not in reference_file.parts
        assert site["reference_identifier"]
        assert site["capability_source"]
        if site["nickname_required"]:
            assert site["nickname_source"]
        assert not (site["direct_http"] and site["browser_required"])
        cooldown = site["default_cooldown_hours"]
        assert cooldown == "unknown" or float(cooldown) > 0


def test_registered_reference_adapters_match_catalog_maturity() -> None:
    data = load_catalog()
    catalog = {site["identifier"]: site for site in data["sites"]}
    for adapter in default_registry().all():
        identifier = adapter.metadata.identifier
        if not adapter.metadata.reference_catalog:
            assert identifier == "mock-direct"
            continue
        assert identifier in catalog
        assert (
            adapter.metadata.migration_maturity.value
            == catalog[identifier]["migration_maturity"]
        )
        if adapter.metadata.migration_maturity is MigrationMaturity.EXECUTABLE:
            assert (
                adapter.metadata.capabilities.direct_http
                or adapter.metadata.capabilities.browser_required
            )
        if (
            adapter.metadata.migration_maturity
            is MigrationMaturity.MANUAL_ONLY
        ):
            assert adapter.metadata.capabilities.manual_verification_possible


def test_executable_adapters_advertise_their_actual_transport() -> None:
    registry = default_registry()
    for identifier in (
        "mcserver-list-eu",
        "ark-servers-net",
        "rust-servers-net",
    ):
        metadata = registry.get(identifier).metadata
        assert metadata.migration_maturity is MigrationMaturity.EXECUTABLE
        assert metadata.capabilities.direct_http
        assert not metadata.capabilities.browser_required

    for identifier in ("minecraft-server-list-com", "mclist-io"):
        metadata = registry.get(identifier).metadata
        assert metadata.migration_maturity is MigrationMaturity.EXECUTABLE
        assert metadata.capabilities.browser_required
        assert not metadata.capabilities.direct_http
