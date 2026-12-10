"""Built-in site adapter implementations."""

from avr.adapters.registry import AdapterRegistry


def default_registry() -> AdapterRegistry:
    """Build the deterministic explicit built-in adapter catalog."""
    from avr.adapters.collections import BUILTIN_ADAPTERS

    return AdapterRegistry(BUILTIN_ADAPTERS)
