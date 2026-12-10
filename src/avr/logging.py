"""Logging configuration."""

import logging


def configure_logging(level: str) -> None:
    """Configure concise process logging."""
    logging.basicConfig(
        level=level.upper(), format="%(levelname)s %(name)s: %(message)s"
    )
    # HTTP debug headers can contain cookies and other short-lived secrets.
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
