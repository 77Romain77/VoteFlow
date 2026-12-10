"""Explicit, scalable adapter collections grouped by migration batch."""

from avr.adapters.base import SiteAdapter
from avr.adapters.sites.browser_catalog import BROWSER_CATALOG
from avr.adapters.sites.mcserver_list import McServerListAdapter
from avr.adapters.sites.mock import MockDirectAdapter
from avr.adapters.sites.priority import PRIORITY_ADAPTERS
from avr.adapters.sites.second_batch import SECOND_BATCH
from avr.adapters.sites.serverpact import ServerPactAdapter
from avr.adapters.sites.task_eight import MINECRAFT_SERVERS
from avr.adapters.sites.topg import TOPG

FOUNDATION_ADAPTERS: tuple[SiteAdapter, ...] = (
    MockDirectAdapter(),
    MINECRAFT_SERVERS,
)

REFERENCE_BATCH_ONE: tuple[SiteAdapter, ...] = (
    McServerListAdapter(),
    ServerPactAdapter(),
    *BROWSER_CATALOG,
)

REFERENCE_BATCH_TWO: tuple[SiteAdapter, ...] = (*SECOND_BATCH, TOPG)

BUILTIN_ADAPTERS = (
    FOUNDATION_ADAPTERS
    + REFERENCE_BATCH_ONE
    + REFERENCE_BATCH_TWO
    + PRIORITY_ADAPTERS
)
