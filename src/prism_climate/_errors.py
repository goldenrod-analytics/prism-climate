"""The exception hierarchy (design.md §5).

Every failure raises a clear, typed error that names what was requested. The library never
returns an empty grid, a placeholder, or an all-``NaN`` array in place of data it could not
fetch. The transient/permanent split tells a caller whether a retry is even sensible.
"""

from __future__ import annotations


class ProvenanceWarning(UserWarning):
    """A grid was stored without complete version provenance.

    Not an error: the grid download succeeded, but PRISM's metadata service could not supply the
    release date, grid count, or provisional cutoff, so those fields are absent from the output.
    Warned loudly rather than dropped silently, because missing provenance is easy to overlook.
    """


class ReplaceWarning(UserWarning):
    """A ``replace=True`` fetch overwrote a stored grid with a *different* PRISM vintage.

    The stored copy has been replaced by a newer release. This changes the numbers a later analysis
    reads, with nothing else to show it, so the swap is warned (old release date → new).
    """


class AlreadyPresentWarning(UserWarning):
    """A fetch found every requested grid already stored, so nothing was downloaded.

    Not an error: this is the normal served-from-disk path. Warned so that a caller who meant to
    refresh (but forgot ``replace=True``) notices that nothing was re-fetched.
    """


class PrismClimateError(Exception):
    """Base class for every error this library raises."""


class TransientError(PrismClimateError):
    """A failure worth a backed-off retry: a 5xx, a timeout, a dropped connection."""


class PermanentError(PrismClimateError):
    """A failure that will not change on retry: a bad request or missing data."""


class DateOutOfRange(PermanentError):
    """A date before PRISM's record for its timestep (daily < 1981, monthly/annual < 1895)."""


class GridUnavailable(PermanentError):
    """No grid for the requested date, or none after retries — the terminal case.

    A future date, a gap in PRISM's record, or a file absent from the tree. The library raises
    this rather than returning an empty grid; gap tolerance and imputation are the caller's job.
    """


class UnknownElement(PermanentError):
    """An element PRISM does not serve (or, for solar, not as this product in this release)."""


class UnknownRegion(PermanentError):
    """A region PRISM does not serve, or one it serves that this library does not yet implement."""


class UnknownResolution(PermanentError):
    """A resolution PRISM does not serve, or one it defines but does not yet serve (400m)."""


class MalformedPackage(PermanentError):
    """A grid package missing its ``.tif`` or an expected ancillary file."""
