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


class NotYetPublishedWarning(UserWarning):
    """A fetch asked for dates PRISM has not published yet; they were skipped, not fetched.

    Not an error: PRISM runs about a day behind, so a range ending "today" routinely reaches past
    the newest published grid. Those dates are *early*, not missing — the same request succeeds
    once PRISM publishes them, and the fetch resumes there.

    Warned rather than silent, because a partial result delivered as if it were whole is the thing
    this library refuses everywhere else. Warned rather than raised, because raising on a normal
    daily condition teaches a caller to swallow the exception, and then a real fault goes with it.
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
    """The server answered that the file is not there — an FTP ``550`` or an HTTP ``404``.

    In practice, one of three things — none of which is "PRISM never published this day":

    1. A date PRISM has not published yet: today, or a future date. Recurring, but "not yet"
       rather than "never" — the same request succeeds tomorrow.
    2. A request built wrong — an element, region, resolution or dataset combination PRISM does
       not serve.
    3. A fault in the file tree or the mirror, including an FTP failure that fell back to a
       lagging HTTPS mirror.

    **There are no gaps in PRISM's record.** ``probe_record_completeness.py`` enumerated every
    date of six years for ``tmax`` and of 1981 for all seven elements: every one is served
    (findings.md §7). The docstring used to say "a gap in PRISM's record", which is not a
    condition that occurs.

    **Nor is this a transfer that failed.** Both transports retry with backoff and raise
    :class:`TransientError` when the attempts run out (``_fetch.py``), so exhausted retries never
    arrive here. The docstring used to say "or none after retries", which described behaviour the
    code has never had, and led a consumer to plan around an ambiguity that does not exist.

    Between them those two corrections leave the name looking wrong: cases 1 and 3 are closer to
    *transient* than to permanent. Whether this error should be renamed, reclassified or split is
    open — see ``docs/todo.md``. The library raises rather than returning an empty grid either
    way; gap tolerance and imputation remain the caller's job.
    """


class IncompleteFetch(GridUnavailable):
    """A fetch finished, but PRISM had no grid for one or more of the dates asked for.

    Every date was attempted and everything PRISM does have is on disk, so there is nothing left
    to retry — ``stored`` names what landed on this call and ``missing`` names the gaps, both as
    ``(element, region, resolution, date)`` keys. A gap is per element: a date PRISM has for
    ``tmin`` and not for ``tmax`` is one missing key, not a missing date.

    This is raised rather than returned because gap tolerance is the caller's job. What a hole
    means depends on what the numbers are for — imputation for one caller, stopping for another —
    and a destination with holes in it should only be reachable through code that visibly caught
    something.

    Raised for **every** fetch that ends with a gap, single-date included, so a caller never has
    to know how many dates it asked for before it can read the failure. On a single date,
    ``missing`` simply has one element.

    A *transient* failure is not a gap and still aborts on the spot, unreported here: an outage is
    not evidence that PRISM lacks a grid.

    Subclasses :class:`GridUnavailable` rather than :class:`PermanentError` directly: this *is* a
    requested grid being unavailable, only plural, so a caller that already writes
    ``except GridUnavailable`` keeps working. Catching it precisely still works, and is what a
    caller wants when it means to read ``missing``.
    """

    def __init__(
        self,
        message: str,
        *,
        stored: list[tuple[str, str, str, str]] | None = None,
        missing: list[tuple[str, str, str, str]] | None = None,
    ) -> None:
        super().__init__(message)
        self.stored = stored or []
        self.missing = missing or []


class UnknownElement(PermanentError):
    """An element PRISM does not serve (or, for solar, not as this product in this release)."""


class UnknownRegion(PermanentError):
    """A region PRISM does not serve, or one it serves that this library does not yet implement."""


class UnknownResolution(PermanentError):
    """A resolution PRISM does not serve, or one it defines but does not yet serve (400m)."""


class MalformedPackage(PermanentError):
    """A grid package missing its ``.tif`` or an expected ancillary file."""
