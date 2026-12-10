"""Narrow application exceptions."""


class AvrError(Exception):
    """Base expected application error."""


class NotFoundError(AvrError):
    """Requested entity was not found."""


class DuplicateProjectError(AvrError):
    """A canonical project already exists."""


class DuplicateAdapterError(AvrError):
    """Two adapters declared the same stable identifier."""


class AmbiguousProjectError(AvrError):
    """An external identifier matches multiple configured projects."""


class CredentialError(AvrError):
    """A proxy credential operation failed safely."""


class UnsupportedSiteError(AvrError):
    """No adapter recognizes a URL."""


class TransportError(AvrError):
    """A transport operation failed."""


class ProxyTransportError(TransportError):
    """The transport specifically identified a proxy failure."""


class RecoveryRequiredError(AvrError):
    """An unfinished execution must be reviewed before another attempt."""


class ResponseTooLargeError(TransportError):
    """An HTTP response exceeded the configured bound."""
