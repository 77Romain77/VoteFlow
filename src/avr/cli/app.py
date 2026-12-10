"""Typer command surface; business behavior is delegated to services."""

import asyncio
import json
import os
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from avr import __version__
from avr.adapters.registry import AdapterRegistry
from avr.adapters.sites import default_registry
from avr.adapters.sites.priority import PriorityAdapter
from avr.adapters.sites.top_games_http import TopGamesHttpAdapter
from avr.browser.debug import BrowserDebugController
from avr.browser.diagnostics import check_browser
from avr.browser.playwright_client import PlaywrightTransport
from avr.captcha import credentials as captcha_credentials
from avr.captcha.budget import BudgetedCaptchaSolver
from avr.captcha.twocaptcha import TwoCaptchaSolver
from avr.cli.runtime import execution_lock, shutdown_signals
from avr.config.loader import DEFAULT_CONFIG, load_settings, write_default
from avr.domain.enums import InspectionStatus, ProxyProtocol, VoteStatus
from avr.domain.errors import AvrError
from avr.engine.retry import RetryPolicy
from avr.engine.scheduler import Scheduler
from avr.engine.voting import VotingEngine
from avr.http.httpx_client import HttpxTransport
from avr.logging import configure_logging
from avr.persistence.database import (
    create_database,
    ensure_database_current,
    session_factory,
    upgrade_database,
)
from avr.persistence.executions import ExecutionRepository
from avr.persistence.models import ProxyPoolRecord, VoteAttemptRecord
from avr.persistence.repositories import (
    ProjectRepository,
    StatisticsRepository,
    project_data,
)
from avr.proxies.importing import parse_proxy_lines
from avr.proxies.pools import PoolService
from avr.proxies.service import ProxyService
from avr.proxies.validation import validate_proxy
from avr.services import InspectionService, ProjectService, SessionStateService

app = typer.Typer(
    help="Auto Vote — persistent voting CLI with proxy pools.",
    no_args_is_help=True,
)
projects_app = typer.Typer(
    help="Configure voting projects.", no_args_is_help=True
)
sites_app = typer.Typer(help="Inspect site adapters.", no_args_is_help=True)
proxies_app = typer.Typer(
    help="Manage proxy profiles and connectivity.", no_args_is_help=True
)
app.add_typer(projects_app, name="projects")
app.add_typer(sites_app, name="sites")
app.add_typer(proxies_app, name="proxies")
console = Console()
json_output = False
pools_app = typer.Typer(
    help="Manage round-robin proxy pools.", no_args_is_help=True
)
app.add_typer(pools_app, name="pools")
captcha_app = typer.Typer(help="Manage the optional 2Captcha credential.")
app.add_typer(captcha_app, name="captcha")


@captcha_app.command("set-key")
def captcha_set_key() -> None:
    """Store a 2Captcha API key using a hidden prompt, never a CLI argument."""
    try:
        value = typer.prompt("2Captcha API key", hide_input=True)
        captcha_credentials.store_key(value)
        emit(
            {"provider": "2captcha", "configured": True}, "CAPTCHA key stored"
        )
    except AvrError as exc:
        fail(exc)


@captcha_app.command("status")
def captcha_status() -> None:
    """Show local credential presence without contacting the provider."""
    try:
        configured = bool(captcha_credentials.read_key())
        emit({"provider": "2captcha", "configured": configured})
    except AvrError as exc:
        fail(exc)


@captcha_app.command("delete-key")
def captcha_delete_key() -> None:
    """Remove the stored 2Captcha API key."""
    try:
        captcha_credentials.delete_key()
        emit(
            {"provider": "2captcha", "configured": False},
            "CAPTCHA key removed",
        )
    except AvrError as exc:
        fail(exc)


def show_version(value: bool) -> None:
    """Print package version without loading configuration."""
    if value:
        typer.echo(__version__)
        raise typer.Exit()


@app.callback()
def configure(
    config: Annotated[
        Path | None, typer.Option(help="TOML configuration path.")
    ] = None,
    as_json: Annotated[
        bool, typer.Option("--json", help="Emit machine-readable JSON.")
    ] = False,
    version: Annotated[
        bool, typer.Option("--version", callback=show_version, is_eager=True)
    ] = False,
) -> None:
    """Apply configuration and output options."""
    global json_output
    json_output = as_json
    if config is not None:
        os.environ["AVR_CONFIG"] = str(config)
    configure_logging(load_settings().logging_level)


def emit(data: object, message: str | None = None) -> None:
    """Emit plain JSON for automation or a human-readable message."""
    if json_output:
        typer.echo(json.dumps(data, default=str, ensure_ascii=False))
    elif message is not None:
        console.print(message, markup=False)
    else:
        console.print_json(json.dumps(data, default=str, ensure_ascii=False))


@contextmanager
def session_scope() -> Iterator[Session]:
    settings = load_settings()
    configure_logging(settings.logging_level)
    engine = create_database(settings.database_path)
    ensure_database_current(engine)
    session = session_factory(engine)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def fail(exc: Exception) -> None:
    typer.echo(
        json.dumps({"error": str(exc)}) if json_output else f"Error: {exc}",
        err=True,
    )
    raise typer.Exit(2)


def table(
    title: str, columns: tuple[str, ...], rows: Sequence[tuple[object, ...]]
) -> None:
    if json_output:
        emit([dict(zip(columns, row, strict=True)) for row in rows])
        return
    result = Table(title=title)
    for column in columns:
        result.add_column(column)
    for row in rows:
        result.add_row(
            *(str(value) if value is not None else "—" for value in row)
        )
    console.print(result)


@app.command("init")
def initialize(
    config: Annotated[
        Path, typer.Option(help="Configuration file path.")
    ] = DEFAULT_CONFIG,
) -> None:
    """Create configuration and initialize the SQLite database."""
    path = write_default(Path(os.environ.get("AVR_CONFIG", config)))
    settings = load_settings(path)
    engine = create_database(settings.database_path)
    try:
        with execution_lock(settings.database_path):
            upgrade_database(engine)
    finally:
        engine.dispose()
    emit(
        {"config": str(path), "database": str(settings.database_path)},
        f"Initialized {path}",
    )


@sites_app.command("list")
def sites_list() -> None:
    """List installed site adapters and capabilities."""
    rows = [
        (
            a.metadata.identifier,
            a.metadata.name,
            (
                "HTTP"
                if a.metadata.capabilities.direct_http
                else "browser"
                if a.metadata.capabilities.browser_required
                else "manual"
            ),
            "yes" if a.metadata.capabilities.nickname_required else "no",
            "yes"
            if a.metadata.capabilities.manual_verification_possible
            else "no",
            a.metadata.default_cooldown,
            a.metadata.migration_maturity.value,
        )
        for a in default_registry().all()
    ]
    table(
        "Sites",
        ("ID", "Name", "Mode", "Nickname", "Manual", "Cooldown", "Maturity"),
        rows,
    )


@sites_app.command("catalog")
def sites_catalog() -> None:
    """Show the full upstream inventory and implementation status."""
    import tomllib
    from importlib.resources import files

    resource = files("avr.data").joinpath("site-catalog.toml")
    if resource.is_file():
        content = resource.read_text(encoding="utf-8")
    else:
        content = (
            Path(__file__).parents[3] / "docs/reference/site-catalog.toml"
        ).read_text(encoding="utf-8")
    catalog = tomllib.loads(content)
    installed = {a.metadata.identifier: a for a in default_registry().all()}
    rows = []
    for site in catalog["sites"]:
        adapter = installed.get(site["identifier"])
        status = (
            adapter.metadata.migration_maturity.value
            if adapter
            else "not implemented"
        )
        rows.append(
            (
                site["identifier"],
                ", ".join(site["domains"] + site["aliases"]),
                status,
            )
        )
    table("Full catalog", ("ID", "Domains", "Implementation"), rows)


@sites_app.command("show")
def sites_show(
    site: Annotated[str, typer.Argument(help="Stable adapter identifier.")],
) -> None:
    """Show detailed adapter metadata."""
    try:
        metadata = default_registry().get(site).metadata
    except AvrError as exc:
        fail(exc)
        return
    emit(
        {
            "identifier": metadata.identifier,
            "name": metadata.name,
            "capabilities": {
                name: getattr(metadata.capabilities, name)
                for name in metadata.capabilities.__slots__
            },
            "url_patterns": metadata.url_patterns,
            "domains": metadata.domains,
            "categories": [category.value for category in metadata.categories],
            "supported_project_types": metadata.supported_project_types,
            "migration_maturity": metadata.migration_maturity.value,
            "reference_catalog": metadata.reference_catalog,
            (
                "default_cooldown_seconds"
            ): metadata.default_cooldown.total_seconds(),
        }
    )


@projects_app.command("add")
def project_add(
    url: Annotated[str, typer.Argument(help="Supported project/vote URL.")],
    nickname: Annotated[
        str | None, typer.Option(help="Nickname when required.")
    ] = None,
    priority: Annotated[
        int, typer.Option(help="Lower values run first.")
    ] = 100,
) -> None:
    """Recognize a URL and persist a new project."""
    try:
        with session_scope() as session:
            item = ProjectService(
                default_registry(), ProjectRepository(session)
            ).add(url, nickname=nickname, priority=priority)
        emit(asdict(item), f"Added {item.id} ({item.adapter_id})")
    except (AvrError, ValueError) as exc:
        fail(exc)


@projects_app.command("list")
def project_list() -> None:
    """List configured projects."""
    with session_scope() as session:
        rows = [
            (
                p.id,
                p.adapter_id,
                p.external_id,
                p.enabled,
                p.priority,
                p.execution_state.value,
                p.next_eligible_at,
                p.next_attempt_at,
            )
            for p in ProjectRepository(session).list()
        ]
    table(
        "Projects",
        (
            "ID",
            "Site",
            "External ID",
            "Enabled",
            "Priority",
            "State",
            "Next eligible",
            "Next attempt",
        ),
        rows,
    )


@projects_app.command("show")
def project_show(project: str) -> None:
    """Show one project by UUID or external ID."""
    try:
        with session_scope() as session:
            row = ProjectRepository(session).get(project)
            emit(
                {
                    "id": row.id,
                    "adapter": row.adapter_id,
                    "url": row.source_url,
                    "external_id": row.external_id,
                    "enabled": row.enabled,
                    "priority": row.priority,
                    "next_eligible_at": str(row.next_eligible_at),
                    "next_attempt_at": str(row.next_attempt_at),
                    "execution_state": row.execution_state,
                    "proxy_profile_id": row.proxy_profile_id,
                    "proxy_pool_id": row.proxy_pool_id,
                    "nickname": row.nickname,
                    "unresolved_execution": next(
                        (
                            asdict(entry)
                            for entry in ExecutionRepository(session).list(
                                row.id
                            )
                            if entry.resolved_at is None
                        ),
                        None,
                    ),
                }
            )
    except AvrError as exc:
        fail(exc)


def toggle_project(project: str, enabled: bool) -> None:
    try:
        with session_scope() as session:
            ProjectRepository(session).set_enabled(project, enabled)
        emit({"enabled": enabled}, "Enabled" if enabled else "Disabled")
    except AvrError as exc:
        fail(exc)


@projects_app.command("enable")
def project_enable(project: str) -> None:
    """Enable a project."""
    toggle_project(project, True)


@projects_app.command("disable")
def project_disable(project: str) -> None:
    """Disable a project."""
    toggle_project(project, False)


@projects_app.command("remove")
def project_remove(project: str) -> None:
    """Permanently remove a project and its history."""
    try:
        with session_scope() as session:
            ProjectRepository(session).remove(project)
        emit({"removed": True}, "Removed")
    except AvrError as exc:
        fail(exc)


@projects_app.command("reset-session")
def project_reset_session(
    project: str,
    proxy: Annotated[
        str | None,
        typer.Option(help="Pool member name or UUID; required for pools."),
    ] = None,
) -> None:
    """Archive one saved browser session so the next run starts clean."""
    settings = load_settings()
    try:
        with (
            execution_lock(settings.database_path),
            session_scope() as session,
        ):
            result = SessionStateService(
                ProjectRepository(session),
                settings.database_path.parent / "sessions",
            ).reset(project, proxy=proxy)
        emit(
            asdict(result),
            f"Session archived to {result.backup_path}"
            if result.reset
            else "No saved session for this project and route",
        )
    except AvrError as exc:
        fail(exc)


@projects_app.command("recover")
def project_recover(
    project: str,
    not_submitted: Annotated[
        bool,
        typer.Option(help="Confirm you checked that no vote was submitted."),
    ] = False,
    not_before: Annotated[
        str | None,
        typer.Option(help="Safe future retry time, ISO 8601 with offset."),
    ] = None,
) -> None:
    """Resolve an interrupted/uncertain execution after checking the site."""
    try:
        deadline = datetime.fromisoformat(not_before) if not_before else None
        with (
            execution_lock(load_settings().database_path),
            session_scope() as session,
        ):
            item = ExecutionRepository(session).recover(
                project,
                not_submitted=not_submitted,
                not_before=deadline,
            )
        emit(
            asdict(item),
            f"Recovered {item.id}; state: {item.execution_state.value}",
        )
    except (AvrError, ValueError) as exc:
        fail(exc)


@app.command("executions")
def executions(
    project: Annotated[
        str | None, typer.Argument(help="Optional project UUID.")
    ] = None,
) -> None:
    """Show execution intents and recovery decisions."""
    try:
        with session_scope() as session:
            identifier = (
                ProjectRepository(session).get(project).id if project else None
            )
            entries = ExecutionRepository(session).list(identifier)
        if json_output:
            emit([asdict(entry) for entry in entries])
        else:
            table(
                "Executions",
                ("ID", "Project", "State", "Started", "Resolved", "Decision"),
                [
                    (
                        e.id,
                        e.project_id,
                        e.state,
                        e.started_at,
                        e.resolved_at,
                        e.resolution,
                    )
                    for e in entries
                ],
            )
    except AvrError as exc:
        fail(exc)


def build_engine(
    session: Session,
    *,
    debug: BrowserDebugController | None = None,
    http_mode: bool = False,
    solve_captcha: bool = False,
    retry_csrf: bool = False,
) -> VotingEngine:
    """Compose voting services with optional command-owned browser cleanup."""
    settings = load_settings()
    projects = ProjectRepository(session)
    proxies = ProxyService(session)
    return VotingEngine(
        AdapterRegistry([TopGamesHttpAdapter()])
        if http_mode
        else default_registry(),
        projects,
        captcha=TwoCaptchaSolver(
            timeout_seconds=settings.captcha.timeout_seconds,
            poll_interval_seconds=settings.captcha.poll_interval_seconds,
        )
        if (http_mode or solve_captcha)
        and settings.captcha.provider == "2captcha"
        else None,
        retry_csrf=retry_csrf,
        http=HttpxTransport(settings.http_timeout_seconds),
        browser=None
        if http_mode
        else PlaywrightTransport(
            headless=settings.browser_headless,
            timeout_ms=int(settings.browser_timeout_seconds * 1000),
            launch_timeout_ms=int(settings.browser_timeout_seconds * 1000),
            channel=settings.browser_channel,
            executable_path=settings.browser_executable_path,
            manual_timeout_seconds=settings.manual_timeout_seconds,
            debug=debug,
            captcha_enabled=solve_captcha,
        ),
        proxies=proxies,
        state_root=settings.database_path.parent / "sessions",
        retry=RetryPolicy(
            settings.retry.maximum_attempts,
            settings.retry.base_delay_seconds,
            settings.retry.maximum_delay_seconds,
        ),
    )


def build_inspection_service(
    session: Session,
    *,
    debug: BrowserDebugController | None = None,
    fresh_session: bool = False,
    http_mode: bool = False,
    solve_captcha: bool = False,
) -> InspectionService:
    """Compose the non-mutating operator inspection service."""
    settings = load_settings()
    return InspectionService(
        AdapterRegistry([TopGamesHttpAdapter()])
        if http_mode
        else default_registry(),
        ProjectRepository(session),
        ProxyService(session),
        HttpxTransport(settings.http_timeout_seconds),
        None
        if http_mode
        else PlaywrightTransport(
            headless=settings.browser_headless,
            timeout_ms=int(settings.browser_timeout_seconds * 1000),
            launch_timeout_ms=int(settings.browser_timeout_seconds * 1000),
            channel=settings.browser_channel,
            executable_path=settings.browser_executable_path,
            manual_timeout_seconds=settings.manual_timeout_seconds,
            debug=debug,
            captcha_enabled=solve_captcha,
        ),
        captcha=TwoCaptchaSolver(
            timeout_seconds=settings.captcha.timeout_seconds,
            poll_interval_seconds=settings.captcha.poll_interval_seconds,
        )
        if solve_captcha
        else None,
        state_root=None
        if fresh_session
        else settings.database_path.parent / "sessions",
    )


def validate_http_project(session: Session, project: str) -> None:
    """Reject unrelated adapters before opening an execution journal."""
    row = ProjectRepository(session).get(project)
    if row.adapter_id != "top-games-net":
        raise AvrError("--http currently supports only top-serveurs.net")
    try:
        TopGamesHttpAdapter().parse_url(row.source_url)
    except ValueError:
        raise AvrError(
            "--http currently supports only top-serveurs.net"
        ) from None


def validate_browser_captcha(session: Session, project: str) -> None:
    """Reject unsupported projects and missing providers before startup."""
    row = ProjectRepository(session).get(project)
    adapter = default_registry().get(row.adapter_id)
    try:
        supported = (
            isinstance(adapter, PriorityAdapter)
            and adapter.browser_captcha_target(row.source_url) is not None
        )
    except ValueError:
        supported = False
    if not supported:
        raise AvrError(
            "--solve-captcha currently supports top-serveurs.net, "
            "serveur-prive.net and serveur-minecraft.com"
        )
    if load_settings().captcha.provider != "2captcha":
        raise AvrError(
            "--solve-captcha requires AVR_CAPTCHA__PROVIDER=2captcha"
        )


def validate_browser_debug(enabled: bool) -> None:
    """Reject invisible observation before starting a project operation."""
    if enabled and load_settings().browser_headless:
        raise typer.BadParameter(
            "requires a visible browser; set AVR_BROWSER_HEADLESS=false",
            param_hint="--keep-browser-open",
        )


async def observe_browser(debug: BrowserDebugController) -> None:
    """Explain the finished operation before waiting for explicit closure."""
    if debug.has_open_pages:
        typer.echo(
            "Result finalized; automation has stopped. Browser kept open "
            "for observation only. Do not click Vote. Close the debug "
            "window or press Ctrl+C to finish. Later page changes will not "
            "update the result or saved session.",
            err=True,
        )
        await debug.wait_for_close()


@app.command()
def inspect(
    project: Annotated[
        str, typer.Argument(help="Project UUID or external ID.")
    ],
    keep_browser_open: Annotated[
        bool,
        typer.Option(
            "--keep-browser-open",
            help="Keep a failed inspection's visible browser open to inspect.",
        ),
    ] = False,
    fresh_session: Annotated[
        bool,
        typer.Option(
            "--fresh-session",
            help="Inspect without loading or saving browser session state.",
        ),
    ] = False,
    http_mode: Annotated[
        bool,
        typer.Option(
            "--http",
            help="Experimental HTTP inspection; no CAPTCHA charge.",
        ),
    ] = False,
    solve_captcha: Annotated[
        bool,
        typer.Option(
            "--solve-captcha",
            help=(
                "Use 2Captcha for at most one paid browser page challenge; "
                "never submit."
            ),
        ),
    ] = False,
) -> None:
    """Inspect one configured workflow without casting or recording a vote."""
    if solve_captcha and http_mode:
        raise typer.BadParameter(
            "--solve-captcha cannot be combined with --http"
        )
    validate_browser_debug(keep_browser_open)
    if http_mode and fresh_session:
        raise typer.BadParameter("--http already uses a fresh HTTP session")
    if http_mode and keep_browser_open:
        raise typer.BadParameter(
            "--http cannot be combined with --keep-browser-open"
        )

    async def execute() -> None:
        with execution_lock(load_settings().database_path):
            async with BrowserDebugController() as debug:
                with session_scope() as session:
                    if http_mode:
                        validate_http_project(session, project)
                        service = build_inspection_service(
                            session, http_mode=True
                        )
                    else:
                        if solve_captcha:
                            validate_browser_captcha(session, project)
                        service = build_inspection_service(
                            session,
                            debug=debug if keep_browser_open else None,
                            fresh_session=fresh_session,
                            **(
                                {"solve_captcha": True}
                                if solve_captcha
                                else {}
                            ),
                        )
                    result = await service.inspect(project)
                    emit(
                        asdict(result),
                        f"{result.status.value}: {result.message}",
                    )
                if keep_browser_open and result.status not in (
                    InspectionStatus.COMPLETED,
                    InspectionStatus.NOT_DUE,
                ):
                    await observe_browser(debug)

    try:
        asyncio.run(execute())
    except AvrError as exc:
        fail(exc)


@app.command()
def vote(
    project: Annotated[
        str, typer.Argument(help="Project UUID or external ID.")
    ],
    force: Annotated[
        bool,
        typer.Option(
            help=(
                "Retry local failures; never bypass cooldowns "
                "or unresolved executions."
            )
        ),
    ] = False,
    keep_browser_open: Annotated[
        bool,
        typer.Option(
            "--keep-browser-open",
            help="Keep a failed attempt's visible browser open to inspect.",
        ),
    ] = False,
    http_mode: Annotated[
        bool,
        typer.Option(
            "--http",
            help=(
                "Experimental Top Serveurs HTTP voting "
                "with one paid CAPTCHA task."
            ),
        ),
    ] = False,
    solve_captcha: Annotated[
        bool,
        typer.Option(
            "--solve-captcha",
            help=(
                "Use 2Captcha for at most two paid tasks: "
                "page challenge and form widget."
            ),
        ),
    ] = False,
    retry_csrf: Annotated[
        bool,
        typer.Option(
            "--retry-csrf",
            help="Allow one extra form CAPTCHA task after CSRF rejection.",
        ),
    ] = False,
) -> None:
    """Execute one configured project."""
    if retry_csrf and not solve_captcha:
        raise typer.BadParameter("--retry-csrf requires --solve-captcha")
    if solve_captcha and http_mode:
        raise typer.BadParameter(
            "--solve-captcha cannot be combined with --http"
        )
    validate_browser_debug(keep_browser_open)
    if http_mode and keep_browser_open:
        raise typer.BadParameter(
            "--http cannot be combined with --keep-browser-open"
        )

    async def execute() -> None:
        with (
            execution_lock(load_settings().database_path),
            session_scope() as session,
        ):
            async with BrowserDebugController() as debug:
                repo = ProjectRepository(session)
                if http_mode:
                    validate_http_project(session, project)
                    engine = build_engine(session, http_mode=True)
                else:
                    if solve_captcha:
                        validate_browser_captcha(session, project)
                    engine = build_engine(
                        session,
                        debug=debug if keep_browser_open else None,
                        **({"solve_captcha": True} if solve_captcha else {}),
                        **({"retry_csrf": True} if retry_csrf else {}),
                    )
                result = await engine.execute(
                    project_data(repo.get(project)), force=force
                )
                emit(
                    asdict(result), f"{result.status.value}: {result.message}"
                )
                if result.status not in (
                    VoteStatus.SUCCESS,
                    VoteStatus.NOT_DUE,
                    VoteStatus.DISABLED,
                ):
                    if keep_browser_open:
                        await observe_browser(debug)
                    raise typer.Exit(1)

    try:
        asyncio.run(execute())
    except AvrError as exc:
        fail(exc)


@app.command("run")
def run_scheduler(
    once: Annotated[
        bool,
        typer.Option(
            "--once", help="Process the current due snapshot and exit."
        ),
    ] = False,
    projects: Annotated[
        list[str] | None,
        typer.Option(
            "--project",
            help="Limit execution to this project; repeat to select more.",
        ),
    ] = None,
    solve_captcha: Annotated[
        bool,
        typer.Option(
            "--solve-captcha",
            help="Enable bounded 2Captcha assistance for selected projects.",
        ),
    ] = False,
    max_captcha_tasks: Annotated[
        int | None,
        typer.Option(
            "--max-captcha-tasks",
            min=1,
            help="Required with --solve-captcha; total task limit until exit.",
        ),
    ] = None,
    retry_csrf: Annotated[
        bool,
        typer.Option(
            "--retry-csrf",
            help="Allow one supported CSRF retry within the task budget.",
        ),
    ] = False,
) -> None:
    """Run the persistent scheduler once or until interrupted."""
    if retry_csrf and not solve_captcha:
        raise typer.BadParameter("--retry-csrf requires --solve-captcha")
    if solve_captcha != (max_captcha_tasks is not None):
        raise typer.BadParameter(
            "--solve-captcha and --max-captcha-tasks must be used together"
        )

    async def execute() -> None:
        with (
            execution_lock(load_settings().database_path),
            session_scope() as session,
        ):
            settings = load_settings()
            repo = ProjectRepository(session)
            selected_ids = (
                frozenset(repo.get(identifier).id for identifier in projects)
                if projects
                else None
            )
            if solve_captcha:
                # Freeze the paid scope before starting: newly added projects
                # must not silently enter this invocation's spending budget.
                if selected_ids is None:
                    selected_ids = frozenset(
                        project.id
                        for project in repo.list()
                        if project.enabled
                    )
                if not selected_ids:
                    raise AvrError(
                        "No projects selected for CAPTCHA assistance"
                    )
                for identifier in sorted(selected_ids):
                    validate_browser_captcha(session, identifier)
            engine = (
                build_engine(
                    session,
                    solve_captcha=True,
                    retry_csrf=retry_csrf,
                )
                if solve_captcha
                else build_engine(session)
            )
            budget = None
            if max_captcha_tasks is not None:
                if engine.captcha is None:
                    raise AvrError(
                        "The configured CAPTCHA provider is unavailable"
                    )
                budget = BudgetedCaptchaSolver(
                    engine.captcha, max_tasks=max_captcha_tasks
                )
                engine.captcha = budget
            stop = asyncio.Event()
            scheduler = Scheduler(
                repo,
                engine,
                poll_interval=settings.poll_interval_seconds,
                project_ids=selected_ids,
                stop_requested=lambda: (
                    stop.is_set() or (budget is not None and budget.exhausted)
                ),
            )
            with shutdown_signals(stop):
                if once:
                    results = await scheduler.run_once()
                    emit(
                        [asdict(result) for result in results],
                        f"Processed {len(results)} due project(s)",
                    )
                else:
                    await scheduler.run(stop)
            if budget is not None:
                print(
                    f"CAPTCHA task attempts: {budget.used}/{budget.limit}. "
                    + (
                        "Budget exhausted; scheduler stopped."
                        if budget.exhausted
                        else "Scheduler stopped."
                    ),
                    file=sys.stderr,
                )

    try:
        asyncio.run(execute())
    except AvrError as exc:
        fail(exc)


@app.command("history")
def history(
    project: Annotated[
        str | None, typer.Argument(help="Optional project UUID.")
    ] = None,
) -> None:
    """Show persisted vote attempts, newest first."""
    from sqlalchemy import select

    with session_scope() as session:
        query = (
            select(VoteAttemptRecord)
            .order_by(VoteAttemptRecord.started_at.desc())
            .limit(100)
        )
        if project:
            query = query.where(
                VoteAttemptRecord.project_id
                == ProjectRepository(session).get(project).id
            )
        rows = [
            (r.id, r.project_id, r.status, r.started_at, r.message)
            for r in session.scalars(query)
        ]
    table("History", ("ID", "Project", "Status", "Started", "Message"), rows)


@app.command("status")
def status() -> None:
    """Show project and attempt-derived aggregate statistics."""
    with session_scope() as session:
        stats = StatisticsRepository(session).get(datetime.now(UTC))
    table(
        "Status",
        ("Metric", "Value"),
        [
            (name.replace("_", " ").title(), getattr(stats, name))
            for name in stats.__dataclass_fields__
        ],
    )


@proxies_app.command("add")
def proxy_add(
    name: str,
    host: str,
    port: int,
    protocol: Annotated[
        ProxyProtocol, typer.Option(help="http, https, or socks5.")
    ] = ProxyProtocol.HTTP,
    username: Annotated[str | None, typer.Option()] = None,
    password: Annotated[
        bool, typer.Option(help="Prompt securely for a password.")
    ] = False,
) -> None:
    """Add a named static proxy profile."""
    try:
        with session_scope() as session:
            profile = ProxyService(session).add(
                name,
                protocol,
                host,
                port,
                username=username,
                password=typer.prompt("Proxy password", hide_input=True)
                if password
                else None,
            )
        emit({"id": profile.id, "name": profile.name}, f"Added {profile.id}")
    except ValueError as exc:
        fail(exc)


@proxies_app.command("list")
def proxy_list() -> None:
    """List static proxy profiles (never secrets)."""
    with session_scope() as session:
        rows = [
            (p.id, p.name, p.protocol, p.host, p.port, p.health_status)
            for p in ProxyService(session).list()
        ]
    table(
        "Proxies", ("ID", "Name", "Protocol", "Host", "Port", "Health"), rows
    )


@proxies_app.command("show")
def proxy_show(proxy: str) -> None:
    """Show one profile without credential material."""
    try:
        with session_scope() as session:
            row = ProxyService(session).get(proxy)
            emit(
                {
                    "id": row.id,
                    "name": row.name,
                    "protocol": row.protocol,
                    "host": row.host,
                    "port": row.port,
                    "username": row.username,
                    "enabled": row.enabled,
                    "health": row.health_status,
                }
            )
    except AvrError as exc:
        fail(exc)


@proxies_app.command("test")
def proxy_test(proxy: str) -> None:
    """Perform a basic connectivity request through one profile."""

    async def execute() -> None:
        with session_scope() as session:
            settings = load_settings()
            service = ProxyService(session)
            check = await validate_proxy(
                HttpxTransport(settings.http_timeout_seconds),
                service.url(proxy),
            )
            if check.healthy or check.proxy_failure:
                PoolService(session).health(proxy, check.healthy)
            emit(
                asdict(check),
                f"{('healthy') if check.healthy else ('unhealthy')} {
                    check.latency_ms
                }ms: {check.message}",
            )
            if not check.healthy:
                raise typer.Exit(1)

    try:
        asyncio.run(execute())
    except AvrError as exc:
        fail(exc)


@proxies_app.command("assign")
def proxy_assign(project: str, proxy: str) -> None:
    """Assign exactly one static proxy profile to a project."""
    try:
        with session_scope() as session:
            proxy_id = ProxyService(session).get(proxy).id
            ProjectRepository(session).assign_proxy(project, proxy_id)
        emit({"assigned": True}, "Assigned")
    except AvrError as exc:
        fail(exc)


@proxies_app.command("unassign")
def proxy_unassign(project: str) -> None:
    """Remove a project's static proxy assignment."""
    try:
        with session_scope() as session:
            ProjectRepository(session).assign_proxy(project, None)
        emit({"assigned": False}, "Unassigned")
    except AvrError as exc:
        fail(exc)


@proxies_app.command("remove")
def proxy_remove(proxy: str) -> None:
    """Remove a proxy profile; assigned projects are unassigned by SQLite."""
    try:
        with session_scope() as session:
            ProxyService(session).remove(proxy)
        emit({"removed": True}, "Removed")
    except AvrError as exc:
        fail(exc)


@app.command("doctor")
def doctor() -> None:
    """Check actual database and browser availability."""
    settings = load_settings()
    checks: list[tuple[object, ...]] = []
    checks.append(("Python", "OK", sys.version.split()[0]))
    checks.append(
        ("Configuration", "OK", os.environ.get("AVR_CONFIG", DEFAULT_CONFIG))
    )
    engine = create_database(settings.database_path)
    try:
        ensure_database_current(engine)
        checks.append(("Database", "OK", settings.database_path))
    except RuntimeError as exc:
        checks.append(("Database", "FAIL", str(exc)))
    finally:
        engine.dispose()
    browser = check_browser(
        channel=settings.browser_channel,
        executable_path=settings.browser_executable_path,
        headless=settings.browser_headless,
        timeout_ms=int(settings.browser_timeout_seconds * 1000),
    )
    mode = "headless" if browser.headless else "headed"
    detail = f"{browser.channel}; {mode}; "
    if browser.version:
        detail += f"version {browser.version}; "
    if browser.error_code:
        detail += f"{browser.error_code}: "
    detail += browser.detail
    checks.append(("Browser", "FAIL" if browser.error_code else "OK", detail))
    checks.append(("Adapters", "OK", len(default_registry().all())))
    if json_output:
        rows = [
            {"Check": name, "Result": result, "Detail": value}
            for name, result, value in checks
        ]
        for row in rows:
            if row["Check"] == "Browser":
                row.update(
                    {
                        "Channel": browser.channel,
                        "Mode": mode,
                        "Version": browser.version,
                        "Error code": browser.error_code,
                    }
                )
        emit(rows)
    else:
        table("Doctor", ("Check", "Result", "Detail"), checks)
    if any(check[1] == "FAIL" for check in checks):
        raise typer.Exit(1)


@pools_app.command("create")
def pool_create(name: str) -> None:
    """Create an empty proxy pool."""
    with session_scope() as session:
        identifier = PoolService(session).create(name)
    emit({"id": identifier, "name": name}, f"Created {name} ({identifier})")


@pools_app.command("list")
def pool_list() -> None:
    """List pools and persisted selection cursors."""
    with session_scope() as session:
        rows = [
            (p.id, p.name, p.cursor, len(PoolService(session).members(p.id)))
            for p in session.scalars(
                select(ProxyPoolRecord).order_by(ProxyPoolRecord.name)
            )
        ]
    table("Pools", ("ID", "Name", "Cursor", "Members"), rows)


@pools_app.command("show")
def pool_show(pool: str) -> None:
    """List a pool's members and quarantine deadlines."""
    with session_scope() as session:
        rows = [
            (
                p.id,
                p.name,
                p.host,
                p.port,
                p.enabled,
                p.health_status,
                p.quarantine_until,
            )
            for p in PoolService(session).members(pool)
        ]
    table(
        "Pool members",
        (
            "ID",
            "Name",
            "Host",
            "Port",
            "Enabled",
            "Health",
            "Quarantine until",
        ),
        rows,
    )


@pools_app.command("add")
def pool_add(pool: str, proxy: str) -> None:
    """Add an existing proxy profile to a pool."""
    with session_scope() as session:
        PoolService(session).add(pool, proxy)
    emit({"added": True}, "Added")


@pools_app.command("remove-member")
def pool_remove_member(pool: str, proxy: str) -> None:
    """Remove one proxy from a pool."""
    with session_scope() as session:
        PoolService(session).remove_member(pool, proxy)
    emit({"removed": True}, "Removed")


@pools_app.command("assign")
def pool_assign(project: str, pool: str) -> None:
    """Assign a pool instead of a fixed proxy."""
    with session_scope() as session:
        PoolService(session).assign(project, pool)
    emit({"assigned": True}, "Assigned")


@pools_app.command("remove")
def pool_remove(pool: str) -> None:
    """Remove an unassigned pool."""
    with session_scope() as session:
        PoolService(session).remove(pool)
    emit({"removed": True}, "Removed")


@proxies_app.command("import")
def proxy_import(path: Path, pool: str, prefix: str = "imported") -> None:
    """Import URL lines into an existing pool; passwords go to OS keyring."""
    imported = parse_proxy_lines(path.read_text(encoding="utf-8-sig"))
    identifiers = []
    with session_scope() as session:
        pools = PoolService(session)
        pools.get(pool)
        service = ProxyService(session)
        try:
            for index, value in enumerate(imported, 1):
                profile = service.add(
                    f"{prefix}-{index}",
                    value.protocol,
                    value.host,
                    value.port,
                    username=value.username,
                    password=value.password,
                )
                identifiers.append(profile.id)
                pools.add(pool, profile.id)
        except Exception:
            for identifier in reversed(identifiers):
                service.remove(identifier)
            raise
    emit(
        {"imported": len(identifiers)}, f"Imported {len(identifiers)} proxies"
    )


def main() -> None:
    """Present expected operational failures without tracebacks or secrets."""
    try:
        app()
    except (AvrError, ValueError, RuntimeError, OSError) as exc:
        typer.echo(
            json.dumps({"error": str(exc)})
            if json_output
            else f"Error: {exc}",
            err=True,
        )
        raise SystemExit(2) from None
    except SQLAlchemyError:
        typer.echo(
            (
                "Error: database operation failed; check "
                "configuration and initialization"
            ),
            err=True,
        )
        raise SystemExit(2) from None
