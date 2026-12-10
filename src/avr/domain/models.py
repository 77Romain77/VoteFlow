"""Transport-independent domain value objects."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from avr.browser.client import BrowserTransport
    from avr.captcha.base import CaptchaSolver
    from avr.domain.enums import ProjectExecutionState
    from avr.http.client import HttpTransport

from avr.domain.enums import MigrationMaturity, SiteCategory


@dataclass(frozen=True, slots=True)
class AdapterCapabilities:
    """Describes adapter requirements and supported behavior."""

    direct_http: bool = False
    browser_required: bool = False
    nickname_required: bool = False
    manual_verification_possible: bool = False
    authentication_required: bool = False


@dataclass(frozen=True, slots=True)
class SiteMetadata:
    """Human- and machine-readable site metadata."""

    identifier: str
    name: str
    capabilities: AdapterCapabilities
    default_cooldown: timedelta
    url_patterns: tuple[str, ...]
    domains: tuple[str, ...] = ()
    categories: tuple[SiteCategory, ...] = (SiteCategory.GAME_SERVER,)
    supported_project_types: tuple[str, ...] = ("server",)
    migration_maturity: MigrationMaturity = MigrationMaturity.INVENTORY_ONLY
    reference_catalog: bool = True


@dataclass(frozen=True, slots=True)
class ParsedProject:
    """Canonical project data parsed from a URL."""

    external_id: str
    canonical_url: str
    adapter_config: Mapping[str, Any] = field(
        default_factory=lambda: MappingProxyType({})
    )


@dataclass(frozen=True, slots=True)
class ProjectData:
    """Persistence-neutral project representation."""

    id: str
    adapter_id: str
    source_url: str
    external_id: str
    nickname: str | None
    enabled: bool
    priority: int
    next_eligible_at: datetime | None
    next_attempt_at: datetime | None
    execution_state: ProjectExecutionState
    consecutive_failures: int
    proxy_profile_id: str | None
    proxy_pool_id: str | None = None


@dataclass(frozen=True, slots=True)
class VoteContext:
    """Dependencies and project information supplied to an adapter."""

    project: ProjectData
    now: datetime
    http: HttpTransport | None = None
    browser: BrowserTransport | None = None
    proxy_url: str | None = None
    captcha: CaptchaSolver | None = None
    retry_csrf: bool = False
