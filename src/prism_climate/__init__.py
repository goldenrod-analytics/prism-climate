"""prism-climate: an unofficial Python client for PRISM gridded climate data.

This package fetches, caches, and normalizes PRISM grids into documented ``xarray``
objects with provenance sufficient to reproduce a result later. See ``docs/requirements.md``
for the scope and the data contract shared with the sibling package ``gddkit``.

This is a pre-release skeleton: the public API described in the requirements is not yet
implemented.
"""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("prism-climate")
except PackageNotFoundError:  # running from a source checkout that was never installed
    __version__ = "0.0.0+unknown"

__all__ = ["__version__"]
