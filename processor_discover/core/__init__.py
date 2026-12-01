"""Processor discovery core APIs."""

from .migration import MigrationError, migrate_core_config

__all__ = ['MigrationError', 'migrate_core_config']
