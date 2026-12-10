"""Validate proxy import files without ever printing credential material."""

from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

from avr.domain.enums import ProxyProtocol


@dataclass(frozen=True, slots=True)
class ImportedProxy:
    """A validated credential-bearing import value; never log its repr."""

    protocol: ProxyProtocol
    host: str
    port: int
    username: str | None
    password: str | None


def parse_proxy_lines(text: str) -> list[ImportedProxy]:
    """Parse URLs or host:port lines, rejecting the entire malformed input."""
    result = []
    for number, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            url = urlsplit(line if "://" in line else "http://" + line)
            protocol = ProxyProtocol(url.scheme)
            if not url.hostname or not url.port or url.path not in ("", "/"):
                raise ValueError
            if url.query or url.fragment:
                raise ValueError
            result.append(
                ImportedProxy(
                    protocol,
                    url.hostname,
                    url.port,
                    unquote(url.username)
                    if url.username is not None
                    else None,
                    unquote(url.password)
                    if url.password is not None
                    else None,
                )
            )
        except ValueError:
            raise ValueError(f"invalid proxy on line {number}") from None
    if not result:
        raise ValueError("import file contains no proxies")
    return result
