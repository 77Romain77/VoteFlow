"""Canonical TopG adapter import surface."""

from avr.adapters.sites.task_eight import TOPG, TopGExecutableAdapter

TopGAdapter = TopGExecutableAdapter

__all__ = ["TOPG", "TopGAdapter", "TopGExecutableAdapter"]
