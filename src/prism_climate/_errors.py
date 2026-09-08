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
    """PRISM's file tree would not serve a grid we had reason to expect — a ``550`` or a ``404``.

    Two things can produce this, and they are worth telling apart when you see one:

    1. **A request built wrong** — an element, region, resolution or dataset combination PRISM
       does not serve. Permanent in the strict sense: the same request will fail forever.
    2. **A fault in the file tree or the mirror**, including an FTP failure that fell back to an
       HTTPS mirror that is lagging or incomplete. May well clear on its own.

    That is the whole list, and both are anomalies. Two conditions that used to end up here no
    longer do:

    - **A date PRISM has not published yet.** Those are capped off before a fetch attempts them,
      warned about with :class:`NotYetPublishedWarning`, and never raised — a date that is not out
      yet is early, not missing.
    - **A transfer that failed.** Both transports retry with backoff and raise
      :class:`TransientError` when the attempts run out (``_fetch.py``), so exhausted retries
      never arrive here.

    And one condition never existed: **PRISM's record has no gaps.**
    ``probe_record_completeness.py`` enumerated every day of the daily record from 1981 for
    ``tmax``, and every day of five spread years for all seven elements — 29,218 element-days,
    every one served (findings.md §7). This class used to be documented as "no grid for the
    requested date", which described a condition that does not occur, and both this library and a
    downstream consumer built on that assumption before anyone checked it.

    **Why it stays a ``PermanentError``.** Case 2 may clear, so "permanent" is not strictly true
    of it — but the two cases are indistinguishable at the point of failure, and classifying them
    as transient would have the transport retry a request that is simply wrong. Nothing retries
    this for you, deliberately. If you have reason to believe the grid should exist, a later
    re-run is the right response, and a fetch resumes where it left off.
    """


class FileTreeUnavailable(GridUnavailable):
    """Several dates in a row were not served, so something is broken beyond one file.

    PRISM's record has no gaps (findings.md §7) and every request parameter is validated before a
    request goes out, so a *run* of unserved dates is not data. It means the file tree was
    restructured, the mirror is down or badly behind, or the request names a combination PRISM does
    not serve — ``lt`` with a daily date, say, where each part is valid and the pair is not.

    The fetch stops rather than attempting the rest, because finding out after sixteen thousand
    futile requests helps nobody. Scattered absences are collected and reported together instead,
    as :class:`IncompleteFetch`.

    Subclasses :class:`GridUnavailable`: it is a fetch failing to get grids, only a worse one, so
    an existing guard around a fetch keeps working.
    """


class IncompleteFetch(GridUnavailable):
    """A fetch ran to the end, but the file tree would not serve some of the dates asked for.

    Every date was attempted and everything that could be fetched is on disk, so there is nothing
    left to retry: ``stored`` names what landed on this call and ``missing`` names what the tree
    would not serve, both as ``(element, region, resolution, date)`` keys. Missing is per element
    — a date served for ``tmin`` and not for ``tmax`` is one missing key, not a missing date.

    Raised rather than returned because deciding what an absent date means is the caller's job,
    and a destination with holes in it should only be reachable through code that visibly caught
    something.

    Raised for **every** fetch that ends with one, single-date included, so a caller never has to
    know how many dates it asked for before it can read the failure. On a single date, ``missing``
    simply has one element.

    **What this does not mean.** Not that PRISM lacks those grids — its record has no gaps
    (findings.md §7) — and not that the dates are unpublished, which are capped off before a fetch
    attempts them. Each absence is one of the two anomalies in :class:`GridUnavailable`. A
    transient failure is neither, and still aborts on the spot rather than being collected here.

    Subclasses :class:`GridUnavailable` rather than :class:`PermanentError` directly: this *is* a
    requested grid not being served, only plural, so a caller that already writes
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


class ElementNotStored(PermanentError):
    """This destination holds no grids for the variable asked for.

    Nothing to do with PRISM: the fetch worked, and the read asked for something else. It used to
    raise :class:`GridUnavailable`, so a caller guarding a read against PRISM problems caught their
    own typo instead — and an error named for a missing grid described a folder on their disk.

    Fetch the variable into this destination, or open the destination that has it.
    """


class DateNotStored(PermanentError):
    """A read asked for a date this destination does not hold.

    Sibling to :class:`ElementNotStored`, and nothing to do with PRISM: the dates are simply not in
    this directory. It names which ones are missing and what the destination does hold, because the
    usual cause is a range that runs past what was fetched, and the useful next step is knowing
    where the stored dates stop.

    **It refuses rather than returning the dates it has.** Handing back 149 days when 150 were
    asked for is a wrong answer that looks like a right one, and a sum accumulated over it is
    quietly short with nothing in the caller's code to show it. To read whatever is there, ask for
    that: filter your dates against ``Destination.dates()`` first, which says in the code that a
    partial answer is wanted.
    """


class DateNotYetPublished(PermanentError):
    """Every date asked for is one PRISM has not published yet, so there was nothing to fetch.

    PRISM runs about a day behind. When only *some* of a range is unpublished those dates are
    dropped with a :class:`NotYetPublishedWarning` and the rest is fetched; this is the case where
    nothing is left.

    Not a missing grid, and not permanent in the way the base class suggests: re-running once PRISM
    publishes is the fix, and a fetch resumes where it stopped. It is classified as permanent
    because the request *as written* cannot be satisfied now, and because retrying it in seconds —
    which is what the transient class invites — would not help.
    """


class ProvisionalCutoffUnavailable(PermanentError):
    """The metadata service could not say which dates have finished PRISM's revision climb.

    ``provisional_boundary`` walks ``releaseDate`` for the newest grid at the maximum count. An
    empty or unreadable answer means the service could not tell us — not that a grid is missing,
    which is what raising :class:`GridUnavailable` here used to imply.

    A fetch treats this as best-effort: the grid still downloads and stores, and the missing
    ``prism_provisional_cutoff`` is warned about rather than fatal.
    """


class UnknownDataset(PermanentError):
    """A dataset segment PRISM does not serve.

    PRISM's tree carries an ``an``/``lt`` segment before the resolution (§2). This library fetches
    ``an``, the modeled all-networks dataset, and **refuses** ``lt`` — requirements §2 says twice
    that we want ``an`` and never ``lt``, and ``lt`` is 800m monthly only, so most combinations of
    it are not served at all.

    Validated up front, like every other path parameter. It was the one that was not: a typo went
    straight into the URL and came back as a ``404``, which is indistinguishable from a fault in
    PRISM's file tree — and on a range, once per date.
    """


class UnknownRegion(PermanentError):
    """A region PRISM does not serve, or one it serves that this library does not yet implement."""


class UnknownResolution(PermanentError):
    """A resolution PRISM does not serve, or one it defines but does not yet serve (400m)."""


class MalformedPackage(PermanentError):
    """A grid package missing its ``.tif`` or an expected ancillary file."""
