"""Domain enumerations."""

from enum import StrEnum


class VoteStatus(StrEnum):
    """Possible vote outcomes."""

    SUCCESS = "success"
    NOT_DUE = "not_due"
    MANUAL_ACTION_REQUIRED = "manual_action_required"
    NETWORK_ERROR = "network_error"
    SITE_ERROR = "site_error"
    CONFIGURATION_ERROR = "configuration_error"
    DISABLED = "disabled"
    SKIPPED = "skipped"


class InspectionStatus(StrEnum):
    """Possible outcomes of a non-mutating compatibility inspection."""

    COMPLETED = "completed"
    NOT_DUE = "not_due"
    MANUAL_ACTION_REQUIRED = "manual_action_required"
    CONFIGURATION_ERROR = "configuration_error"
    NETWORK_ERROR = "network_error"
    SITE_CHANGED = "site_changed"
    UNSUPPORTED = "unsupported"


class ProxyProtocol(StrEnum):
    """Supported proxy protocols."""

    HTTP = "http"
    HTTPS = "https"
    SOCKS5 = "socks5"


class HealthStatus(StrEnum):
    """Proxy health states."""

    UNKNOWN = "unknown"
    HEALTHY = "healthy"
    UNHEALTHY = "unhealthy"


class ProjectExecutionState(StrEnum):
    """Whether and why a project is schedulable."""

    READY = "ready"
    WAITING = "waiting"
    MANUAL_ACTION_REQUIRED = "manual_action_required"
    CONFIGURATION_REQUIRED = "configuration_required"
    RETRY_EXHAUSTED = "retry_exhausted"
    RECOVERY_REQUIRED = "recovery_required"


class SiteCategory(StrEnum):
    """Broad project categories represented by rating sites."""

    GAME_SERVER = "game_server"
    DISCORD = "discord"
    GAME_SERVICE = "game_service"


class MigrationMaturity(StrEnum):
    """Implementation maturity exposed through site discovery."""

    INVENTORY_ONLY = "inventory_only"
    METADATA = "metadata"
    PARSING = "parsing"
    FIXTURE_VALIDATED = "fixture_validated"
    MANUAL_ONLY = "manual_only"
    EXECUTABLE = "executable"
    DEFERRED = "deferred"
