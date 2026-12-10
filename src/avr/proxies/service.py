"""Static proxy profile service and credential storage."""

from urllib.parse import quote
from uuid import uuid4

import keyring
from keyring.errors import KeyringError, PasswordDeleteError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from avr.domain.enums import HealthStatus, ProxyProtocol
from avr.domain.errors import AvrError, CredentialError, NotFoundError
from avr.persistence.models import ProjectRecord, ProxyRecord
from avr.proxies.models import ProxyProfile

SERVICE = "auto-vote"


def as_profile(row: ProxyRecord) -> ProxyProfile:
    """Map a proxy persistence record without exposing its secret."""
    return ProxyProfile(
        row.id,
        row.name,
        ProxyProtocol(row.protocol),
        row.host,
        row.port,
        row.username,
        row.secret_reference,
        row.enabled,
        HealthStatus(row.health_status),
        row.last_health_check_at,
    )


class ProxyService:
    """CRUD for explicitly selected proxy routes with keyring consistency."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def add(
        self,
        name: str,
        protocol: ProxyProtocol,
        host: str,
        port: int,
        *,
        username: str | None = None,
        password: str | None = None,
    ) -> ProxyProfile:
        """Add a validated profile, compensating if database persistence
        fails.
        """
        if not name.strip():
            raise ValueError("proxy name must not be blank")
        if not host.strip():
            raise ValueError("proxy host must not be blank")
        if any(c in host for c in "/@?# "):
            raise ValueError("proxy host must be a hostname or IP address")
        if not host.strip():
            raise ValueError("proxy host must not be blank")
        if not 1 <= port <= 65535:
            raise ValueError("port must be between 1 and 65535")
        if password is not None and username is None:
            raise ValueError("a proxy password requires a username")
        identifier = str(uuid4())
        reference = f"proxy:{identifier}" if password is not None else None
        if reference is not None:
            try:
                keyring.set_password(SERVICE, reference, password or "")
            except KeyringError as exc:
                raise CredentialError(
                    "could not store proxy password in the system keyring"
                ) from exc
        row = ProxyRecord(
            id=identifier,
            name=name,
            protocol=protocol.value,
            host=host.strip(),
            port=port,
            username=username,
            secret_reference=reference,
            enabled=True,
            health_status=HealthStatus.UNKNOWN.value,
        )
        self.session.add(row)
        try:
            self.session.commit()
        except SQLAlchemyError as exc:
            self.session.rollback()
            if reference is not None:
                try:
                    keyring.delete_password(SERVICE, reference)
                except (KeyringError, PasswordDeleteError) as cleanup_error:
                    raise CredentialError(
                        "database insert failed and the keyring s"
                        "ecret could not be cleaned up"
                    ) from cleanup_error
            raise ValueError(
                "could not save proxy profile; check for duplicate names"
            ) from exc
        return as_profile(row)

    def get(self, identifier: str) -> ProxyRecord:
        """Resolve a proxy by UUID or unique profile name."""
        row = self.session.scalar(
            select(ProxyRecord).where(
                (ProxyRecord.id == identifier)
                | (ProxyRecord.name == identifier)
            )
        )
        if row is None:
            raise NotFoundError(f"proxy not found: {identifier}")
        return row

    def list(self) -> list[ProxyProfile]:
        """Return profiles in deterministic name order."""
        return [
            as_profile(row)
            for row in self.session.scalars(
                select(ProxyRecord).order_by(ProxyRecord.name)
            )
        ]

    def url(self, identifier: str) -> str:
        """Build a proxy URL with fully percent-encoded credentials."""
        row = self.get(identifier)
        auth = ""
        if row.username is not None:
            password: str | None = None
            if row.secret_reference is not None:
                try:
                    password = keyring.get_password(
                        SERVICE, row.secret_reference
                    )
                except KeyringError as exc:
                    raise CredentialError(
                        "could not read proxy password from keyring"
                    ) from exc
                if password is None:
                    raise CredentialError(
                        "proxy password is missing from keyring"
                    )
            encoded_username = quote(row.username, safe="")
            encoded_password = (
                f":{quote(password, safe='')}" if password is not None else ""
            )
            auth = f"{encoded_username}{encoded_password}@"
        host = f"[{row.host}]" if ":" in row.host else row.host
        return f"{row.protocol}://{auth}{host}:{row.port}"

    def remove(self, identifier: str) -> None:
        """Commit database removal before deleting the now-unreferenced
        secret.
        """
        row = self.get(identifier)
        if self.session.scalar(
            select(ProjectRecord.id)
            .where(ProjectRecord.proxy_profile_id == row.id)
            .limit(1)
        ):
            raise AvrError("proxy is assigned; unassign its projects first")
        reference = row.secret_reference
        self.session.delete(row)
        self.session.commit()
        if reference is not None:
            try:
                keyring.delete_password(SERVICE, reference)
            except (KeyringError, PasswordDeleteError) as exc:
                raise CredentialError(
                    "proxy was removed but its unreferenced k"
                    "eyring secret could not be deleted"
                ) from exc
