from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from avr.config.loader import load_settings, write_default
from avr.domain.enums import ProxyProtocol
from avr.domain.errors import NotFoundError
from avr.persistence.repositories import ProjectRepository
from avr.proxies.service import ProxyService


def test_config_loading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "config.toml"
    write_default(path)
    assert load_settings(path).http_timeout_seconds == 20
    path.write_text(
        "http_timeout_seconds = 5\n[retry]\nmaximum_attempts = 2\n"
    )
    assert load_settings(path).retry.maximum_attempts == 2
    monkeypatch.setenv("AVR_HTTP_TIMEOUT_SECONDS", "7")
    assert load_settings(path).http_timeout_seconds == 7


def test_proxy_crud_assignment(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    secrets = {}
    monkeypatch.setattr(
        "keyring.set_password",
        lambda service, key, value: secrets.__setitem__(key, value),
    )
    monkeypatch.setattr(
        "keyring.get_password", lambda service, key: secrets.get(key)
    )
    monkeypatch.setattr(
        "keyring.delete_password", lambda service, key: secrets.pop(key)
    )
    service = ProxyService(session)
    profile = service.add(
        "work",
        ProxyProtocol.HTTP,
        "localhost",
        8080,
        username="u",
        password="p",
    )
    assert (
        service.url(profile.id) == "http://u:p@localhost:8080"
        and len(service.list()) == 1
    )
    repo = ProjectRepository(session)
    project = repo.add(
        "mock-direct",
        __import__(
            "avr.domain.models", fromlist=["ParsedProject"]
        ).ParsedProject("x", "https://mock.avr.test/projects/x"),
    )
    repo.assign_proxy(project.id, profile.id)
    assert repo.get(project.id).proxy_profile_id == profile.id
    repo.assign_proxy(project.id, None)
    service.remove(profile.id)
    with pytest.raises(NotFoundError):
        service.get(profile.id)
    with pytest.raises(ValueError):
        service.add("bad", ProxyProtocol.HTTP, "x", 0)


def test_nested_environment_precedence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "config.toml"
    path.write_text(
        "[retry]\nmaximum_attempts = 5\nbase_delay_"
        "seconds = 10\nmaximum_delay_seconds = 120"
        "\n"
    )
    monkeypatch.setenv("AVR_RETRY__MAXIMUM_ATTEMPTS", "2")
    settings = load_settings(path)
    assert settings.retry.maximum_attempts == 2
    assert settings.retry.base_delay_seconds == 10
    assert settings.retry.maximum_delay_seconds == 120


def test_proxy_encoding_and_validation(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("keyring.set_password", lambda *_: None)
    monkeypatch.setattr("keyring.get_password", lambda *_: "p@:/% word")
    profile = ProxyService(session).add(
        "encoded",
        ProxyProtocol.HTTP,
        "proxy",
        80,
        username="u@:/% name",
        password="x",
    )
    assert ProxyService(session).url(profile.id) == (
        "http://u%40%3A%2F%25%20name:p%40%3A%2F%25%20word@proxy:80"
    )
    with pytest.raises(ValueError, match="requires a username"):
        ProxyService(session).add(
            "bad", ProxyProtocol.HTTP, "proxy", 80, password="x"
        )
    with pytest.raises(ValueError, match="must not be blank"):
        ProxyService(session).add("blank", ProxyProtocol.HTTP, " ", 80)


def test_keyring_failures_are_domain_errors(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from keyring.errors import KeyringError

    from avr.domain.errors import CredentialError

    def fail(*args: object) -> None:
        raise KeyringError("unavailable")

    monkeypatch.setattr("keyring.set_password", fail)
    with pytest.raises(CredentialError, match="store proxy password"):
        ProxyService(session).add(
            "failure",
            ProxyProtocol.HTTP,
            "proxy",
            80,
            username="u",
            password="p",
        )


def test_database_failure_compensates_keyring_secret(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    deleted: list[str] = []
    monkeypatch.setattr("keyring.set_password", lambda *_: None)
    monkeypatch.setattr(
        "keyring.delete_password", lambda _service, key: deleted.append(key)
    )
    service = ProxyService(session)
    service.add("duplicate", ProxyProtocol.HTTP, "proxy", 80)
    with pytest.raises(ValueError, match="could not save"):
        service.add(
            "duplicate",
            ProxyProtocol.HTTP,
            "proxy",
            81,
            username="u",
            password="p",
        )
    assert len(deleted) == 1


def test_missing_and_delete_failed_secrets_are_domain_errors(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from keyring.errors import KeyringError

    from avr.domain.errors import CredentialError, NotFoundError

    monkeypatch.setattr("keyring.set_password", lambda *_: None)
    profile = ProxyService(session).add(
        "missing", ProxyProtocol.HTTP, "proxy", 80, username="u", password="p"
    )
    monkeypatch.setattr("keyring.get_password", lambda *_: None)
    with pytest.raises(CredentialError, match="missing"):
        ProxyService(session).url(profile.id)

    def fail_delete(*args: object) -> None:
        raise KeyringError("locked")

    monkeypatch.setattr("keyring.delete_password", fail_delete)
    with pytest.raises(CredentialError, match="was removed"):
        ProxyService(session).remove(profile.id)
    with pytest.raises(NotFoundError):
        ProxyService(session).get(profile.id)
