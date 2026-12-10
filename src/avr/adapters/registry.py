"""Adapter discovery registry."""

from collections.abc import Iterable

from avr.adapters.base import SiteAdapter
from avr.domain.errors import DuplicateAdapterError, UnsupportedSiteError
from avr.domain.models import ParsedProject


class AdapterRegistry:
    """An explicit, duplicate-safe site adapter registry."""

    def __init__(self, adapters: Iterable[SiteAdapter] = ()) -> None:
        self._adapters: dict[str, SiteAdapter] = {}
        for adapter in adapters:
            identifier = adapter.metadata.identifier
            previous = self._adapters.get(identifier)
            if previous is not None:
                raise DuplicateAdapterError(
                    f"duplicate adapter identifier {identifier!r}: "
                    f"{type(previous).__name__} conflicts with "
                    f"{type(adapter).__name__}"
                )
            self._adapters[identifier] = adapter

    def all(self) -> tuple[SiteAdapter, ...]:
        """Return adapters sorted by identifier."""
        return tuple(self._adapters[key] for key in sorted(self._adapters))

    def get(self, identifier: str) -> SiteAdapter:
        """Get an adapter by stable identifier."""
        try:
            return self._adapters[identifier]
        except KeyError as exc:
            raise UnsupportedSiteError(f"unknown site: {identifier}") from exc

    def recognize(self, url: str) -> tuple[SiteAdapter, ParsedProject]:
        """Return the first adapter capable of parsing a URL."""
        for adapter in self.all():
            try:
                return adapter, adapter.parse_url(url)
            except ValueError:
                continue
        raise UnsupportedSiteError(f"unsupported project URL: {url}")
