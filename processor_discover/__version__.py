"""Discover package version with fallback for source checkouts."""

try:
    from importlib.metadata import version as _version
    __version__ = _version("processor_discover")
except Exception:
    __version__ = "dev"
