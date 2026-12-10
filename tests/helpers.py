"""Shared deterministic test helpers."""

from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures" / "sites"


def site_fixture(site: str, name: str) -> str:
    """Load one minimized synthetic site fixture as UTF-8 text."""
    return (FIXTURES / site / name).read_text(encoding="utf-8")
