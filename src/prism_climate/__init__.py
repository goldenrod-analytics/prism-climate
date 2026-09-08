"""prism-climate: an unofficial Python client for PRISM gridded climate data.

Fetches, stores, and normalizes PRISM grids into documented ``xarray`` objects with provenance
sufficient to reproduce a result later (the data contract shared with ``gddkit`` is in
``docs/requirements.md`` §3). A **fetch defines a destination** — an area plus dates written to a
directory — and everything else reads from that destination handle (design.md §2 ``__init__``).

The public surface: module-level :func:`fetch`, :func:`open`, and :func:`provisional_boundary`, plus
the :class:`Destination` handle they return.
"""

from __future__ import annotations

import calendar
import hashlib
import json
import re
import time
import warnings
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from datetime import date as _date
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _dist_version
from pathlib import Path
from typing import Any, Literal, Protocol, TypeAlias, cast

import numpy as np
import rioxarray  # noqa: F401  (registers the .rio accessor)
import xarray as xr
from rasterio.io import MemoryFile
from shapely.geometry import mapping, shape
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from . import _endpoints

# Published so downstream tests can build a realistic grid instead of faking at a seam.
from . import testing as testing
from ._endpoints import _digits
from ._errors import (
    AlreadyPresentWarning,
    DateNotStored,
    DateNotYetPublished,
    DateOutOfRange,
    ElementNotStored,
    FileTreeUnavailable,
    GridUnavailable,
    IncompleteFetch,
    MalformedPackage,
    NotYetPublishedWarning,
    PermanentError,
    PrismClimateError,
    ProvenanceWarning,
    ProvisionalCutoffUnavailable,
    ReplaceWarning,
    TransientError,
    UnknownDataset,
    UnknownElement,
    UnknownRegion,
    UnknownResolution,
)
from ._fetch import (
    DEFAULT_MIN_INTERVAL,
    Fetched,
    FtpTransport,
    ReleaseRecord,
    fetch_metadata,
    fetch_mirror,
)
from ._fetch import parse_release_records as _parse_release_records
from ._normalize import (
    _token_to_datetime64,
    assemble_cube,
    stack_time,
    to_dataarray,
    to_dataset,
)
from ._package import parse_package
from ._store import GridKey, IntegrityIssue, Store, is_provisional, is_stale
from ._subset import bbox_of, crop_bbox, extract_points, mask_geometry

try:
    __version__ = _dist_version("prism-climate")
except PackageNotFoundError:  # a source checkout that was never installed
    __version__ = "0.0.0+unknown"

__all__ = [
    "fetch",
    "fetch_normals",
    "open",
    "provisional_boundary",
    "Destination",
    "ReleaseInfo",
    "DateInput",
    "IntegrityIssue",
    "testing",
    "PrismClimateError",
    "ProvenanceWarning",
    "ProvisionalCutoffUnavailable",
    "ReplaceWarning",
    "AlreadyPresentWarning",
    "TransientError",
    "PermanentError",
    "DateNotYetPublished",
    "DateNotStored",
    "DateOutOfRange",
    "ElementNotStored",
    "FileTreeUnavailable",
    "GridUnavailable",
    "IncompleteFetch",
    "NotYetPublishedWarning",
    "UnknownDataset",
    "UnknownElement",
    "UnknownRegion",
    "UnknownResolution",
    "MalformedPackage",
    "__version__",
]

GeometryInput: TypeAlias = BaseGeometry | Sequence[BaseGeometry] | str | Path
PointInput: TypeAlias = tuple[float, float]
MaskMode: TypeAlias = Literal["outside", "inside"] | None
DateInput: TypeAlias = str | _date
"""A PRISM date: a ``YYYYMMDD``/``YYYYMM``/``YYYY`` token, or a ``datetime.date``.

Deliberately not ``datetime`` -- see :func:`_as_date_token`."""


class _Fetcher(Protocol):
    """The seam between the orchestration and the network — real or a test stand-in.

    A fetcher fetches one file (FTP primary, HTTPS mirror fallback) and answers a metadata URL.
    """

    def grid(self, *, ftp_url: str, mirror_url: str) -> Fetched: ...
    def metadata(self, url: str) -> str: ...


# PRISM cell size in degrees, per resolution — used for the default half-cell fetch buffer (F5).
_CELL_DEGREES = {"4km": 1 / 24, "800m": 1 / 120}
_NODATA = -9999.0


@dataclass(frozen=True)
class ReleaseInfo:
    """The stored version metadata for one grid you hold (F4) — read from the manifest, no network.

    Reflects the grid **as fetched**: its release date and grid count are what PRISM reported at
    download, and ``provisional`` says whether the version on disk was still on the version climb
    then (grid count below the maximum for its timestep). ``release_date``/``grid_count`` are
    ``None`` (and ``provisional`` too) if the metadata service was unreachable at fetch. To learn
    whether PRISM has since re-released a grid, use ``Destination.check_updates`` (which pings).
    """

    element: str
    data_date: str
    release_date: str | None
    grid_count: int | None
    provisional: bool | None


# --- the file+metadata fetcher (injectable for offline tests) -------------------------------


class _LiveFetcher:
    """Fetch files (FTP primary, HTTPS mirror fallback) and metadata under the fetch discipline.

    The FTP control connection is opened lazily and reused across a run. If it cannot be opened,
    every file falls back to the HTTPS mirror. Metadata always uses the web service.
    """

    def __init__(
        self,
        *,
        ftp_factory: Callable[[], Any] | None = None,
        session: Any | None = None,
        min_interval: float = DEFAULT_MIN_INTERVAL,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._ftp_factory = ftp_factory
        self._session = session
        self._min_interval = min_interval
        # Injectable for the same reason min_interval is: a test should not pay the backoff.
        self._sleep = sleep
        self._transport: FtpTransport | None = None
        self._ftp_down = False

    def __enter__(self) -> _LiveFetcher:
        return self

    def __exit__(self, *exc: object) -> None:
        if self._transport is not None:
            self._transport.__exit__(*exc)
            self._transport = None

    def grid(self, *, ftp_url: str, mirror_url: str) -> Fetched:
        if not self._ftp_down:
            try:
                transport = self._ensure_ftp()
            except OSError:
                self._ftp_down = True  # connection can't be opened → mirror for the rest of the run
            else:
                try:
                    return transport.retr(ftp_url)
                except TransientError:
                    pass  # a per-file transient failure → try the mirror for this file
                except GridUnavailable:
                    # FTP says it is not there, after retrying. We hold a second copy of the same
                    # tree, and the two can disagree while one is mid-update — so an absence is not
                    # believed until both have been asked. If the mirror also lacks it, the mirror's
                    # own GridUnavailable is what propagates.
                    pass
        return fetch_mirror(mirror_url, session=self._session, sleep=self._sleep)

    def metadata(self, url: str) -> str:
        return fetch_metadata(url, session=self._session)

    def _ensure_ftp(self) -> FtpTransport:
        if self._transport is None:
            transport = FtpTransport(
                connection_factory=self._ftp_factory,
                min_interval=self._min_interval,
                sleep=self._sleep,
            )
            transport.__enter__()
            self._transport = transport
        return self._transport


# --- public functions -----------------------------------------------------------------------


def fetch(
    dest: str | Path,
    *,
    element: str | Sequence[str],
    dates: DateInput | Sequence[DateInput] | None = None,
    start: DateInput | None = None,
    end: DateInput | None = None,
    geometry: GeometryInput | None,
    res: str = "800m",
    region: str = "us",
    dataset: str = "an",
    buffer: float | None = None,
    replace: bool = False,
    keep_station_list: bool = True,
    _fetcher: _Fetcher | None = None,
) -> Destination:
    """Fetch grids into a destination directory, cropped to ``geometry``'s bounding box.

    A fetch defines the destination's one extent (the geometry's bbox plus ``buffer``, half a cell
    by default); it does not mask. Give the dates **either** as ``dates`` — a single date or a list
    (contiguous or scattered) — **or** as a contiguous ``start``/``end`` range, but not both.
    Dates are ``YYYYMMDD``/``YYYYMM``/``YYYY`` tokens or ``datetime.date`` objects, freely mixed.
    A ``datetime`` is refused: a PRISM date is a label for a 12Z-bounded window, not an instant.
    ``element`` is one variable or a list; each variable is a separate download (PRISM serves one
    per file), stored as it succeeds, so a mid-fetch failure never loses the variables already on
    disk. A date already present is served from disk, not re-fetched, unless ``replace=True`` —
    which is also how a range resumes after an interruption (F2, §5).

    Every file PRISM ships is kept, and everything but the ``.tif`` is stored compressed, so the
    grid itself stays openable straight out of the directory. ``keep_station_list=False`` declines
    the ``.stn.csv`` roster, which is the one member both large and droppable — around 1.6 MB a
    grid, three times a tightly cropped raster. It is per-grid provenance, recording which stations
    were available to that day's model run (findings §6), so declining it is a real trade; it is
    recorded in the manifest rather than silently absent.
    """
    geom = _resolve_geometry(geometry) if geometry is not None else None
    _refuse_a_buffer_around_nothing(geom, buffer)
    store = _open_or_create_store(dest, region=region, resolution=res, geometry=geom)
    destination = Destination(store, fetcher=_fetcher)
    destination._do_fetch(
        elements=_as_element_list(element),
        dates=_resolve_dates(dates, start, end),
        res=res,
        region=region,
        dataset=dataset,
        replace=replace,
        buffer=buffer,
        keep_station_list=keep_station_list,
    )
    return destination


def open(dest: str | Path) -> Destination:  # noqa: A001 — matches the documented API name
    """Re-open an existing destination directory. Reads the manifest; touches no network."""
    return Destination(Store.open(dest))


def provisional_boundary(
    element: str,
    *,
    res: str = "800m",
    region: str = "us",
    _fetcher: _Fetcher | None = None,
    today: str | None = None,
) -> str:
    """The current stable/provisional cutoff: the newest **daily** data date already at the maximum
    count. Anything after it is provisional. One ``releaseDate`` range walk finds it — a queried
    date, not a hardcoded six-month window (§2, F4).

    0.1 limitation: the walk uses daily date tokens, so the cutoff it returns is always a daily
    date. A per-grid ``prism_provisional_cutoff`` stamped on a monthly or annual grid is therefore a
    daily date. This does not affect the grid's own ``provisional`` flag, which is computed against
    the correct per-timestep maximum (7 monthly / 8 daily); a monthly/annual-scoped boundary query
    is not yet exposed.
    """
    fetcher = _fetcher if _fetcher is not None else _LiveFetcher()
    end = today or datetime.now(UTC).date().isoformat()
    start = str((np.datetime64(end) - np.timedelta64(420, "D")).astype("datetime64[D]"))
    records = _walk_release_dates(fetcher, element, res, region, start, end)
    # `is False`, not `not ...`: `is_provisional` returns None for an unknown count, and
    # `not None` is True — which would let an unknown grid become the boundary.
    stable = [
        r for r in records if is_provisional(r.grid_count, _timestep_of(r.data_date)) is False
    ]
    if not stable:
        raise ProvisionalCutoffUnavailable(
            f"the releaseDate service named no settled {element} grid in {start}..{end}, so the "
            "provisional cutoff could not be determined. Not a missing grid — PRISM's record has "
            "no gaps; the service could not tell us."
        )
    return max(r.data_date for r in stable)


def _walk_release_dates(
    fetcher: _Fetcher, element: str, res: str, region: str, start: str, end: str
) -> list[ReleaseRecord]:
    """A releaseDate range walk that caps its end to PRISM's newest available date.

    PRISM refuses a range whose end runs past the newest published grid, naming the last valid day
    in the body (``Invalid date: … / Valid day ranges for the given month are 1 to N``, §2). So we
    ask once; if the body carries no records but names a valid end, we cap and ask again.
    """
    # normalise first: the caller may pass "2026-08-31", and the cap PRISM names is a bare
    # token, so comparing the two as strings would not compare dates.
    current = _digits(end)
    for _ in range(_MAX_RANGE_CAPS):
        url = _endpoints.releasedate_url(element, start, res=res, region=region, date2=current)
        body = _metadata(fetcher, url)
        records = _parse_release_records(body)
        if records:
            return records
        capped = _valid_end_from_refusal(body)
        if capped is None or capped >= current:
            # not a cap-able refusal, or one that would not move the end — stop rather than spin.
            return records
        current = capped
    return []


#: How many times the walk will cap an over-long range end before giving up. PRISM names the
#: valid range one level up from whatever was wrong, so the deepest real ladder is three
#: corrections — a range ending next year caps the year, then the month, then the day. One more
#: than that bounds a service that never converges.
_MAX_RANGE_CAPS = 4

#: How many dates in a row may be absent before a fetch stops and calls it a fault. PRISM's record
#: has no gaps (findings §7), so a run of absences is evidence of a systematic problem — a request
#: built wrong, or the file tree or mirror unavailable — not of data. Isolated absences are still
#: collected across the whole range, which is what the range behaviour is for.
_MAX_CONSECUTIVE_ABSENT = 5

_INVALID_DATE = re.compile(r"Invalid date:\s*(\d{4})(\d{2})(\d{2})")
_VALID_DAYS = re.compile(r"Valid day ranges for the given month are\s*\d+\s*to\s*(\d+)")
_VALID_MONTHS = re.compile(r"Valid month ranges for the given year are\s*\d+\s*to\s*(\d+)")
_VALID_YEARS = re.compile(r"Valid year ranges are\s*\d{4}\s*to\s*(\d{4})")


def _valid_end_from_refusal(body: str) -> str | None:
    """The newest valid range end PRISM names in a refusal, or ``None`` if this isn't one.

    PRISM writes the refusal three ways, depending on how far past its newest published grid the
    requested end falls (findings §3, verified live 2026-09-02)::

        end=20260902 → "Valid day ranges for the given month are 1 to 1"
        end=20261001 → "Valid month ranges for the given year are 1 to 9"
        end=20270115 → "Valid year ranges are 1981 to 2026"

    Each names the valid range only for the level that was wrong, so capping the year still
    leaves the month unknown and capping the month still leaves the day unknown. That is why the
    caller re-asks rather than treating one correction as enough — and why handling only the day
    form left the walk returning nothing whenever the requested end fell in a month PRISM had not
    published at all, which is the state it is in for the first day or two of every month.
    """
    bad = _INVALID_DATE.search(body)
    if bad is None:
        return None
    year, month = int(bad.group(1)), int(bad.group(2))

    if (days := _VALID_DAYS.search(body)) is not None:
        last_day = int(days.group(1))
        if last_day >= 1:
            return f"{year:04d}{month:02d}{last_day:02d}"
        # nothing published in this month yet: step back to the end of the previous one.
        return _month_end(year - 1, 12) if month == 1 else _month_end(year, month - 1)
    if (months := _VALID_MONTHS.search(body)) is not None:
        last_month = int(months.group(1))
        return _month_end(year - 1, 12) if last_month < 1 else _month_end(year, last_month)
    if (years := _VALID_YEARS.search(body)) is not None:
        return f"{int(years.group(1)):04d}1231"
    return None


def _month_end(year: int, month: int) -> str:
    """The last day of a month, as a PRISM date token."""
    return f"{year:04d}{month:02d}{calendar.monthrange(year, month)[1]:02d}"


def fetch_normals(
    dest: str | Path,
    *,
    element: str,
    timestep: str,
    period: str | Sequence[str],
    geometry: GeometryInput | None,
    res: str = "800m",
    region: str = "us",
    replace: bool = False,
    _fetcher: _Fetcher | None = None,
) -> Destination:
    """Fetch 30-year normals into a normals destination, cropped to ``geometry`` (F8).

    A normals destination is separate from a time-series one — a normal is keyed by a 2020
    placeholder period (e.g. ``"202005"``), so keeping the two apart is what stops a normal from
    being stacked onto a run of real dates. ``period`` is one token or a list (e.g. every month).
    """
    geom = _resolve_geometry(geometry) if geometry is not None else None
    store = _open_or_create_store(
        dest, region=region, resolution=res, geometry=geom, kind="normals"
    )
    destination = Destination(store, fetcher=_fetcher)
    destination._do_fetch_normals(
        element=element,
        timestep=timestep,
        periods=[period] if isinstance(period, str) else list(period),
        res=res,
        replace=replace,
    )
    return destination


# --- the destination handle -----------------------------------------------------------------


class Destination:
    """A local destination directory: an area plus its stored grids. Returned by fetch/open."""

    def __init__(self, store: Store, *, fetcher: _Fetcher | None = None) -> None:
        self._store = store
        self._fetcher: _Fetcher | None = fetcher

    @property
    def geometry(self) -> BaseGeometry | None:
        """The area this destination covers (from the manifest).

        ``None`` when the fetch was told to keep the grid as PRISM serves it. That is a recorded
        choice rather than a missing value: such a destination has no extent to crop to, to check a
        read against, or to lend to a mask.
        """
        return self._store.geometry

    # --- writes -----------------------------------------------------------------------------

    def fetch(
        self,
        *,
        element: str | Sequence[str],
        dates: DateInput | Sequence[DateInput] | None = None,
        start: DateInput | None = None,
        end: DateInput | None = None,
        res: str | None = None,
        region: str | None = None,
        dataset: str = "an",
        replace: bool = False,
        keep_station_list: bool = True,
    ) -> Destination:
        """Extend this destination with more grids. The geometry is inherited, never re-passed.

        ``element`` is one variable or a list; dates come as ``dates`` (a single date or a list) or
        a contiguous ``start``/``end`` range. ``keep_station_list=False`` declines the ``.stn.csv``
        roster for the grids this call fetches, as on the module-level ``fetch``.
        """
        if self._store.kind != "time_series":
            raise PermanentError(
                "this destination holds normals; use fetch_normals, or a separate destination "
                "for time-series grids"
            )
        self._do_fetch(
            elements=_as_element_list(element),
            dates=_resolve_dates(dates, start, end),
            res=res or self._store.resolution,
            region=region or self._store.region,
            dataset=dataset,
            replace=replace,
            buffer=None,
            keep_station_list=keep_station_list,
        )
        return self

    def fetch_normals(
        self,
        *,
        element: str,
        timestep: str,
        period: str | Sequence[str],
        res: str | None = None,
        replace: bool = False,
    ) -> Destination:
        """Fetch one or more 30-year normals (F8) into this destination — same contract, from the
        file tree. ``period`` is a 2020-placeholder token (e.g. ``"202005"``) or a list of them."""
        if self._store.kind != "normals":
            raise PermanentError(
                "this destination holds time-series grids; fetch normals into a separate "
                "destination (pc.fetch_normals)"
            )
        self._do_fetch_normals(
            element=element,
            timestep=timestep,
            periods=[period] if isinstance(period, str) else list(period),
            res=res or self._store.resolution,
            replace=replace,
        )
        return self

    def remove(
        self, *, dates: list[DateInput] | None = None, elements: list[str] | None = None
    ) -> list[GridKey]:
        """Prune stored grids by date and/or element. Returns what it removed.

        Dates may be given in any accepted form (``"2024-05-01"``, ``"20240501"``, or a
        ``datetime.date``); they are normalized to the stored token form before matching. A
        ``datetime`` is refused here as it is everywhere else — see :func:`_as_date_token`.
        """
        normalized = [_digits(_as_date_token(d)) for d in dates] if dates is not None else None
        return self._store.remove(dates=normalized, elements=elements)

    def verify(self, *, element: str | None = None) -> list[IntegrityIssue]:
        """Check the stored files against the hashes recorded when they were written.

        ``content_sha256`` identifies the *source download* PRISM served, so it can never be
        checked against what is on disk — a file truncated by a full disk or mangled by a bad copy
        still matches it. This reads every stored member back and reports the ones that no longer
        hash to what went in, so a destination meant to be read for years can say whether it is
        still intact. No network, like every other read.

        Returns an empty list when everything matches. A file gone from disk is reported as
        ``"missing"`` and one whose bytes changed as ``"changed"`` — different problems, and
        different fixes.
        """
        issues = self._store.verify()
        if element is not None:
            issues = [issue for issue in issues if issue.key[0] == element]
        return issues

    def destroy(self) -> None:
        """Remove the whole destination directory."""
        import shutil

        shutil.rmtree(self._store.path)

    # --- reads ------------------------------------------------------------------------------

    def dates(self, *, element: str | None = None) -> list[str]:
        """The dates this destination holds, sorted, as PRISM's own ``YYYYMMDD`` tokens.

        From the manifest, so no network and no grid is opened. The tokens are the form every date
        argument accepts, so the output feeds straight back into ``dates=`` on the read methods
        below — which is what it is for: you cannot ask for part of a destination without knowing
        what is in it.

        Pass ``element`` for one variable. Without it, the dates of every variable, each once — a
        fetch stores each variable as its own download, so a destination can hold more dates for
        one than another. An element the destination does not hold gives an empty list rather than
        raising: asking what is here is a question, where reading it is a request.
        """
        return sorted(
            {k[3] for k in self._store.keys() if element is None or k[0] == element},
            key=lambda token: (_token_to_datetime64(token), token),
        )

    def to_dataarray(
        self,
        element: str,
        *,
        dates: DateInput | Sequence[DateInput] | None = None,
        start: DateInput | None = None,
        end: DateInput | None = None,
        geometry: GeometryInput | None = None,
        mask: MaskMode = None,
    ) -> xr.DataArray:
        """Load one variable to a contract-shaped ``(time, y, x)`` array (design §2, §3).

        Give ``dates`` — a single date or a list — or a contiguous ``start``/``end`` range, but not
        both, exactly as on ``fetch``. Only the dates asked for are opened, so reading a week out of
        a five-year destination costs a week. Without any of them the whole destination is read.

        A date this destination does not hold raises :class:`DateNotStored` rather than being
        skipped. ``dates()`` above lists what is here, so asking for the intersection is a line of
        code that says so.
        """
        da = self._load_element(element, dates=_optional_dates(dates, start, end))
        extent = self._store.geometry
        geom = _resolve_geometry(geometry) if geometry is not None else None
        if geom is not None:
            if extent is not None:
                _check_within_extent(geom, extent)
            da = crop_bbox(da, bbox_of(geom))
        if mask is not None:
            shape_to_follow = geom if geom is not None else extent
            if shape_to_follow is None:
                raise PermanentError(
                    "this destination keeps the grid as PRISM serves it, so it has no geometry of "
                    "its own for a mask to follow. Pass geometry= alongside mask= to say which "
                    "shape to mask against."
                )
            da = mask_geometry(da, shape_to_follow, mode=mask)
        return da

    def to_dataset(
        self,
        elements: Sequence[str],
        *,
        dates: DateInput | Sequence[DateInput] | None = None,
        start: DateInput | None = None,
        end: DateInput | None = None,
        geometry: GeometryInput | None = None,
        mask: MaskMode = None,
    ) -> xr.Dataset:
        """Load several variables sharing the grid into a ``Dataset`` (per-variable provenance).

        The date arguments work as on ``to_dataarray`` and apply to every variable, so a variable
        missing one of the dates raises rather than coming back shorter than the others.
        """
        grids = [
            self.to_dataarray(e, dates=dates, start=start, end=end, geometry=geometry, mask=mask)
            for e in elements
        ]
        return to_dataset(grids)

    def extract_points(
        self,
        points: Sequence[PointInput],
        *,
        element: str,
        dates: DateInput | Sequence[DateInput] | None = None,
        start: DateInput | None = None,
        end: DateInput | None = None,
        ids: Sequence[str] | None = None,
        crs: str = "EPSG:4326",
    ) -> xr.DataArray:
        """Extract a nearest-cell series at points (F5).

        One point returns ``(time,)``; several return ``(time, point)`` — the shapes the data
        contract specifies (§3). ``element`` is required: a destination may hold several variables,
        so the point series must say which one.

        **Costs one grid, not the destination.** Each stored grid is decoded, sampled, and dropped
        before the next is opened, so what survives a date is a row of floats rather than a raster
        and the peak does not grow with how many dates are stored. Building the whole cube first
        and sampling that would give the same answer — sampling and joining commute — for the price
        of the entire archive, which is what a long national archive is read for a few cells out of
        (docs/todo.md, "a large destination cannot be read without loading all of it").
        """
        keys = self._element_keys(element, dates=_optional_dates(dates, start, end))
        single = len(list(points)) == 1
        series: list[xr.DataArray] = []
        for key in keys:
            grid = self._decode_entry(key)
            series.append(extract_points(grid, points, ids=ids, crs=crs, single=single))
            _release(grid)
            del grid
        return stack_time(series)

    def release_info(self, *, element: str | None = None) -> list[ReleaseInfo]:
        """The stored version metadata for the grids you hold — from the manifest, **no network**.

        One ``ReleaseInfo`` per stored grid: element, date, and the release date, grid count, and
        provisional flag **recorded when it was fetched**. Reading a destination touches no network
        (§5), so this is always available, offline included. Pass ``element`` to scope to one var.

        This reports the version you *have*. To learn whether PRISM has released a newer one, use
        ``check_updates`` (which pings). Filter for the provisional grids with
        ``[r for r in nm.release_info() if r.provisional]``.
        """
        out: list[ReleaseInfo] = []
        for key in sorted(self._store.keys()):
            if element is not None and key[0] != element:
                continue
            entry = self._store.entry(key)
            grid_count = entry.grid_count
            out.append(
                ReleaseInfo(
                    element=key[0],
                    data_date=key[3],
                    release_date=entry.release_date,
                    grid_count=grid_count,
                    # unknown (not "stable") when the count wasn't captured at fetch —
                    # `is_provisional` decides that now, so there is one place that does.
                    provisional=is_provisional(grid_count, _timestep_of(key[3])),
                )
            )
        return out

    def check_updates(self, *, element: str | None = None) -> list[GridKey]:
        """Which stored grids PRISM has re-released since you fetched them — **one ping**, F4/§5.

        Compares each stored grid's recorded release date against the live one from the releaseDate
        service (one ranged call per element, no grid download), and returns the keys of the grids
        that have moved — feed them to ``fetch(..., replace=True)`` to refresh. Reading the store
        stays offline (``release_info``); only this call touches the network.
        """
        stale: list[GridKey] = []
        elements = [element] if element else self._stored_elements()
        for elem in elements:
            dated = sorted(
                (
                    k
                    for k in self._store.keys()
                    if k[0] == elem and self._store.entry(k).release_date
                ),
                key=lambda k: k[3],
            )
            if not dated:
                continue
            records = _walk_release_dates(
                self._get_fetcher(),
                elem,
                self._store.resolution,
                self._store.region,
                dated[0][3],
                dated[-1][3],
            )
            live = {_digits(r.data_date): r.release_date for r in records}
            stale.extend(
                key
                for key in dated
                if is_stale(self._store.entry(key).release_date, live.get(key[3]))
            )
        return stale

    def _stored_elements(self) -> list[str]:
        """The distinct elements held in this destination, in a stable order."""
        return sorted({key[0] for key in self._store.keys()})

    # --- internals --------------------------------------------------------------------------

    def _do_fetch(
        self,
        *,
        elements: list[str],
        dates: list[str],
        res: str,
        region: str,
        dataset: str,
        replace: bool,
        buffer: float | None,
        keep_station_list: bool = True,
    ) -> None:
        # Several variables are several downloads (PRISM serves one per file). Each grid is stored
        # as it succeeds, so a mid-fetch failure leaves the earlier variables/dates on disk rather
        # than losing them or returning a partial result (design §7). The metadata-unavailable
        # warning fires at most once for the fetch; the cutoff is queried at most once per element.
        # One warning per *source*, not one per fetch: release date and grid count come from the
        # per-date lookup, the cutoff from the boundary walk. They fail independently and a caller
        # may reasonably tolerate one and not the other.
        warned_cutoff = False
        warned_per_date = False
        cutoffs: dict[str, tuple[str | None, str | None]] = {}
        requested = 0
        fetched_count = 0
        # A date the file tree will not serve does not end the range: collect it and carry on, then
        # raise once at the end with the whole list, so a caller resumes in one catch rather than
        # one per absence. (Not "a gap in PRISM's record" — there are none, findings.md §7.)
        stored_now: list[GridKey] = []
        missing: list[GridKey] = []
        # With gaps ruled out (findings §7), a *run* of absences is a fault rather than data — a
        # request built wrong, or the tree or mirror down. Collecting them all would mean attempting
        # every remaining date before saying so.
        consecutive_absent = 0
        for element in elements:
            in_scope = self._published_only(element, dates, res=res, region=region)
            for date in in_scope:
                requested += 1
                key: GridKey = (element, region, res, _digits(date))
                if self._store.has(key) and not replace:
                    continue  # served from disk; this is also how a range resumes (F2)
                if element not in cutoffs:
                    cutoffs[element] = self._cutoff_best_effort(element, res, region)
                cutoff, cutoff_reason = cutoffs[element]
                ftp_url = _endpoints.ftp_grid_path(
                    element, date, res=res, region=region, dataset=dataset
                )
                mirror_url = _endpoints.mirror_grid_url(
                    element, date, res=res, region=region, dataset=dataset
                )
                try:
                    fetched = self._fetch_bytes(ftp_url=ftp_url, mirror_url=mirror_url)
                except GridUnavailable:
                    # The file tree would not serve this date. A TransientError is deliberately not
                    # caught here: an outage is not evidence of an absence, and treating it as one
                    # would report every remaining date as absent.
                    missing.append(key)
                    consecutive_absent += 1
                    if consecutive_absent >= _MAX_CONSECUTIVE_ABSENT:
                        remaining = len(in_scope) - len(stored_now) - len(missing)
                        raise FileTreeUnavailable(
                            f"{consecutive_absent} consecutive dates were not served, ending at "
                            f"{element} {_digits(date)}. PRISM's record has no gaps (findings §7), "
                            f"so a run of absences is a fault rather than data — a request built "
                            f"wrong, or the file tree or mirror unavailable. Stopping rather than "
                            f"attempting the remaining {remaining} dates."
                        ) from None
                    continue
                consecutive_absent = 0
                record, record_reason = self._release_record(element, date, res, region)
                release_date = record.release_date if record else None
                grid_count = record.grid_count if record else None
                # A replace that swaps one vintage for another changes a user's numbers with nothing
                # else to show it — warn, naming old -> new release date (§ numerical semantics).
                self._warn_if_vintage_replaced(key, release_date)
                # Version metadata is best-effort: the grid download succeeded, so the grid is
                # stored even when the releaseDate/gridCount service could not be reached — a
                # missing version field is warned loudly, never dropped silently or aborting.
                if cutoff is None and not warned_cutoff:
                    warnings.warn(
                        _provenance_gap_message(
                            element=element,
                            date=date,
                            fields=["prism_provisional_cutoff"],
                            source="provisional-boundary walk",
                            reason=cutoff_reason,
                        ),
                        ProvenanceWarning,
                        stacklevel=3,
                    )
                    warned_cutoff = True
                absent = [
                    name
                    for name, value in (
                        ("prism_release_date", release_date),
                        ("prism_grid_count", grid_count),
                    )
                    if value is None
                ]
                if absent and not warned_per_date:
                    warnings.warn(
                        _provenance_gap_message(
                            element=element,
                            date=date,
                            fields=absent,
                            source="per-date releaseDate lookup",
                            reason=record_reason,
                        ),
                        ProvenanceWarning,
                        stacklevel=3,
                    )
                    warned_per_date = True
                self._decode_crop_store(
                    key,
                    fetched,
                    release_date=release_date,
                    grid_count=grid_count,
                    provisional_cutoff=cutoff,
                    buffer=buffer,
                    keep_station_list=keep_station_list,
                )
                fetched_count += 1
                stored_now.append(key)

        # "everything is already here", not "nothing was downloaded". Those came apart once an
        # unserved date stopped ending the range: re-running a range whose absence persists
        # downloads nothing while one grid is still not stored, and the old trigger would have said
        # every requested grid was present in the same breath as the exception said one was not.
        if requested and not missing and fetched_count == 0 and not replace:
            warnings.warn(
                f"all {requested} requested grids are already present; nothing was fetched. "
                "Pass replace=True to re-download.",
                AlreadyPresentWarning,
                stacklevel=3,
            )
        if requested == 0:
            raise DateNotYetPublished(
                "none of the requested dates have been published yet, so there was nothing to "
                "fetch. PRISM runs about a day behind; re-run once they are out and the fetch "
                "picks up from there."
            )
        if missing:
            unserved = ", ".join(f"{key[0]} {key[3]}" for key in missing[:5])
            if len(missing) > 5:
                unserved += f", and {len(missing) - 5} more"
            where = str(self._store.path)
            raise IncompleteFetch(
                f"PRISM's file tree would not serve {len(missing)} of the {requested} requested: "
                f"{unserved}. The other {len(stored_now)} were stored, and everything that could "
                f"be fetched is on disk — reopen it with prism_climate.open({where!r}). PRISM's "
                "record has no gaps, so this is either a request built wrong or a fault in the "
                "tree; a later re-run resumes where this left off. See `missing` and `stored`.",
                stored=stored_now,
                missing=missing,
            )

    def _warn_if_vintage_replaced(self, key: GridKey, new_release_date: str | None) -> None:
        """Warn when a fetch is about to overwrite a stored grid with a different release date."""
        if not self._store.has(key):
            return
        stored = self._store.entry(key).release_date
        if stored and new_release_date and stored != new_release_date:
            warnings.warn(
                f"replacing stored {key[0]} {key[3]}: PRISM release date {stored} -> "
                f"{new_release_date}. The stored version is overwritten.",
                ReplaceWarning,
                stacklevel=4,
            )

    def _cutoff_best_effort(
        self, element: str, res: str, region: str
    ) -> tuple[str | None, str | None]:
        """The stable/provisional cutoff, and the reason it is absent when it is.

        Best-effort like the per-date release record: a metadata outage should not abort a fetch
        whose file download works. But the reason travels back with the absence rather than being
        thrown away — a swallowed exception is how a walk bug came to be reported as a network
        outage, because the warning that replaced it guessed at a cause it did not have.
        """
        try:
            value = provisional_boundary(element, res=res, region=region, _fetcher=self._fetcher)
        except (TransientError, PermanentError, GridUnavailable, ValueError) as exc:
            # PermanentError covers ProvisionalCutoffUnavailable; a cutoff we cannot compute is
            # warned about, never fatal to a fetch whose download works.
            return None, f"{type(exc).__name__}: {exc}"
        return value, None

    def _do_fetch_normals(
        self, *, element: str, timestep: str, periods: list[str], res: str, replace: bool
    ) -> None:
        fetched_count = 0
        for period in periods:
            key: GridKey = (element, self._store.region, res, _digits(period))
            if self._store.has(key) and not replace:
                continue  # served from disk; resumes like a time-series range
            ftp_url = _endpoints.ftp_normals_path(
                element, period, timestep, res=res, region=self._store.region
            )
            mirror_url = _endpoints.mirror_normals_url(
                element, period, timestep, res=res, region=self._store.region
            )
            fetched = self._fetch_bytes(ftp_url=ftp_url, mirror_url=mirror_url)
            # normals carry no release date / grid count / cutoff — the variant is set by _normalize
            # from the _avg_30y filename.
            self._decode_crop_store(
                key,
                fetched,
                release_date=None,
                grid_count=None,
                provisional_cutoff=None,
                buffer=None,
            )
            fetched_count += 1
        if periods and fetched_count == 0 and not replace:
            warnings.warn(
                f"all {len(periods)} requested normals are already present; nothing was fetched. "
                "Pass replace=True to re-download.",
                AlreadyPresentWarning,
                stacklevel=3,
            )

    def _decode_crop_store(
        self,
        key: GridKey,
        fetched: Fetched,
        *,
        release_date: str | None,
        grid_count: int | None,
        provisional_cutoff: str | None,
        buffer: float | None,
        keep_station_list: bool = True,
    ) -> None:
        pkg = parse_package(fetched.content, filename=fetched.filename)
        content_sha256 = hashlib.sha256(pkg.tif).hexdigest()
        now = datetime.now(UTC)
        da_full = to_dataarray(
            pkg,
            fetch_datetime=now,
            content_sha256=content_sha256,
            release_date=release_date,
            grid_count=grid_count,
            provisional_cutoff=provisional_cutoff,
        )
        extent = self._store.geometry
        if extent is None:
            # Keep the grid as served. The clip would remove nothing, and re-encoding a raster
            # nothing has changed is the same cost again — on an archive of thousands of grids
            # both are real time for no effect, so what lands on disk is the file PRISM sent.
            stored = pkg
        else:
            resolution = key[2]
            pad = buffer if buffer is not None else _CELL_DEGREES.get(resolution, 0.0) / 2
            cropped = crop_bbox(da_full, bbox_of(extent, buffer=pad))
            stored = replace(pkg, tif=_encode_cog(cropped))
        self._store.write(
            key,
            stored,
            content_sha256=content_sha256,
            release_date=release_date,
            grid_count=grid_count,
            provisional_cutoff=provisional_cutoff,
            fetch_datetime=now.isoformat(),
            keep_station_list=keep_station_list,
        )

    def _element_keys(self, element: str, *, dates: list[str] | None = None) -> list[GridKey]:
        """The stored keys for one variable, in time order, with the refusals every read shares.

        Both read paths start here, so neither depends on the other for its guards. They used to:
        a point series reached these two refusals only because it was built out of the whole cube,
        and stopped doing that when the extraction began streaming.

        Sorted by the date each token parses to rather than by the token itself, so the grids
        arrive in time order and a cube never has to be sorted after it is built — sorting a cube
        copies it whole. Sorting by raw token also gets a destination holding both monthly and
        daily grids wrong, because a shorter token sorts before a longer one that starts the same
        way.
        """
        keys = sorted(
            (k for k in self._store.keys() if k[0] == element),
            key=lambda k: (_token_to_datetime64(k[3]), k[3]),
        )
        if not keys:
            raise ElementNotStored(
                f"this destination holds no {element!r} grids. It has "
                f"{sorted({k[0] for k in self._store.keys()})}. Fetch {element!r} into it, or "
                "open the destination that has it."
            )
        resolutions = {k[2] for k in keys}
        if len(resolutions) > 1:
            raise PermanentError(
                f"stored {element!r} grids span more than one resolution ({sorted(resolutions)}); "
                "they cannot be stacked into one cube — keep one resolution per destination"
            )
        if dates is None:
            return keys

        # Filtered here, on the manifest's keys, so a date that was not asked for is never opened.
        wanted = list(dict.fromkeys(dates))
        held = {k[3] for k in keys}
        missing = [d for d in wanted if d not in held]
        if missing:
            stored = sorted(held)
            raise DateNotStored(
                f"this destination holds no {element!r} grid for {_first_few(missing)}. "
                f"It holds {len(stored)} dates, {stored[0]} to {stored[-1]}. "
                f"Fetch the missing dates into it, or ask for the ones it has — "
                f"Destination.dates() lists them."
            )
        return [k for k in keys if k[3] in set(wanted)]

    def _load_element(self, element: str, *, dates: list[str] | None = None) -> xr.DataArray:
        keys = self._element_keys(element, dates=dates)
        # A generator, not a list: the assembly folds each grid into the result and drops it, so
        # a destination costs the cube it returns rather than the cube plus every grid in it.
        return assemble_cube((self._decode_entry(k) for k in keys), count=len(keys))

    def _decode_entry(self, key: GridKey) -> xr.DataArray:
        pkg = self._store.read(key)
        e = self._store.entry(key)
        fdt = (
            datetime.fromisoformat(e.fetch_datetime)
            if e.fetch_datetime
            else datetime(1970, 1, 1, tzinfo=UTC)
        )
        return to_dataarray(
            pkg,
            fetch_datetime=fdt,
            content_sha256=e.content_sha256,
            release_date=e.release_date,
            grid_count=e.grid_count,
            provisional_cutoff=e.provisional_cutoff,
        )

    def _fetch_bytes(self, *, ftp_url: str, mirror_url: str) -> Fetched:
        return self._get_fetcher().grid(ftp_url=ftp_url, mirror_url=mirror_url)

    def _published_only(
        self, element: str, dates: list[str], *, res: str, region: str
    ) -> list[str]:
        """The requested dates PRISM has actually published, warning about any it has not.

        PRISM runs about a day behind, so a range ending "today" reaches past the newest grid.
        Those dates are early rather than missing, and treating them as missing would raise on
        every run of a daily job — training a caller to swallow the exception that also carries
        real faults.

        The record *behind* today is complete (findings §7), so a range that ends before today
        needs no check and does not spend a metadata call discovering that. Like every other
        metadata read this is best-effort: if the service cannot answer, the dates are attempted
        and an absence is reported as before.
        """
        today = datetime.now(UTC).date().strftime("%Y%m%d")
        if not dates or max(_digits(d) for d in dates) < today:
            return dates

        newest = self._newest_published(element, res=res, region=region)
        if newest is None:
            return dates  # cannot know; try, and report whatever the tree says

        early = [d for d in dates if _digits(d) > newest]
        if not early:
            return dates
        warnings.warn(
            f"{len(early)} of {len(dates)} requested {element} dates are not published yet and "
            f"were skipped: {', '.join(_digits(d) for d in early[:5])}"
            f"{'...' if len(early) > 5 else ''}. PRISM has published through {newest}. "
            "Re-run once they are out; the fetch resumes there.",
            NotYetPublishedWarning,
            stacklevel=4,
        )
        return [d for d in dates if _digits(d) <= newest]

    def _newest_published(self, element: str, *, res: str, region: str) -> str | None:
        """The newest date PRISM serves for this element, or ``None`` if it will not say.

        Asks the releaseDate service for today. A record means today is out; a refusal names the
        newest valid date in its body, which is the same ladder the boundary walk reads (§4).
        """
        today = datetime.now(UTC).date().strftime("%Y%m%d")
        try:
            url = _endpoints.releasedate_url(element, today, res=res, region=region)
            body = _metadata(self._get_fetcher(), url)
        except (TransientError, PermanentError, GridUnavailable, ValueError):
            return None
        if _parse_release_records(body):
            return today
        return _valid_end_from_refusal(body)

    def _release_record(
        self, element: str, date: str, res: str, region: str
    ) -> tuple[Any | None, str | None]:
        """The releaseDate row for one date, and the reason it is absent when it is."""
        try:
            url = _endpoints.releasedate_url(element, date, res=res, region=region)
            records = _parse_release_records(_metadata(self._get_fetcher(), url))
        except (TransientError, GridUnavailable, ValueError) as exc:
            # per-date release_date/grid_count is best-effort; the grid still stores.
            return None, f"{type(exc).__name__}: {exc}"
        if not records:
            return None, "the service answered with no record for this date"
        return records[0], None

    def _get_fetcher(self) -> _Fetcher:
        if self._fetcher is None:
            self._fetcher = _LiveFetcher()
        return self._fetcher


# --- module helpers -------------------------------------------------------------------------


def _release(da: xr.DataArray) -> None:
    """Let go of a grid the moment the last name for it does, rather than eventually.

    Sampling a grid reads its CRS through ``rioxarray``'s ``.rio`` accessor, and ``xarray`` caches
    an accessor on the array it was used on. The accessor holds the array, and the array holds the
    accessor, so a grid that has been sampled sits in a reference cycle: ``del`` does not free it,
    and it waits for the cyclic collector. That collector runs on counts of Python objects, which a
    grid barely moves — its pixels are one numpy buffer — so a loop over a long date range can
    retain most of the range before anything triggers a pass. Measured on a 20-date destination,
    the peak sat at about twelve grids rather than one.

    Clearing the cache breaks the cycle, so the grid goes when its name does. ``_cache`` is
    xarray's own attribute and is not part of its public interface, hence the guard: if a future
    version drops it, the extraction is a little slower to give memory back and stays correct.
    """
    getattr(da, "_cache", {}).clear()


def _metadata(fetcher: _Fetcher, url: str) -> str:
    return fetcher.metadata(url)


def _provenance_gap_message(
    *, element: str, date: str, fields: Sequence[str], source: str, reason: str | None
) -> str:
    """Say what was observed, and let the reader infer why.

    The message this replaced asserted a cause — "PRISM's metadata service was unavailable" —
    which was an inference from one field being ``None``, and there are at least three ways to
    get that: a real outage, a parse failure, or a bug in the walk. It named all three fields
    with an "and/or" whether or not they were missing, and it discarded the exception that would
    have said which. Reported as fact, the wrong cause sends a reader to check their network.

    So: name only the fields actually absent, name the lookup that failed, and carry the caught
    exception through verbatim.
    """
    named = ", ".join(fields)
    detail = (
        f" The {source} failed with {reason}." if reason else f" The {source} returned nothing."
    )
    return (
        f"stored {element} {date} without {named}; the grid itself is complete."
        f"{detail} Re-fetch when it is answering to fill this in."
    )


def _timestep_of(date: str) -> str:
    """Classify a date string by its digit count: 8 → daily, otherwise monthly (annual included)."""
    digits = date.replace("-", "")
    return "daily" if len(digits) == 8 else "monthly"


def _as_date_list(dates: DateInput | Sequence[DateInput]) -> list[str]:
    if isinstance(dates, str | _date):
        return [_as_date_token(dates)]
    return [_as_date_token(d) for d in dates]


def _as_date_token(value: DateInput) -> str:
    """Accept a date token or a ``datetime.date``; refuse a ``datetime``.

    A ``date`` is a label, which is what a PRISM date is: the grid tagged
    ``20260415`` covers the 24 hours *ending* 12Z on the 15th, as
    ``day_definition`` records. In New Mexico that window runs from about
    6am on the 14th to 6am on the 15th local, so PRISM's "15 April" is mostly
    the local 14th.

    An instant cannot become that label without a conversion this library has
    no basis to make: ``2026-04-15T23:00-07:00`` is the 15th or the 16th
    depending on which timezone you resolve it in. Making that choice silently
    would undo the point of recording the day definition at all -- so it is
    refused, with the reason.

    **The ``datetime`` check must come first**: ``datetime`` subclasses
    ``date``, so testing for ``date`` first would accept every instant and
    truncate it.
    """
    if isinstance(value, datetime):
        raise TypeError(
            f"a PRISM date is a label, not an instant: {value!r} is a datetime. "
            f"A grid tagged 20260415 covers the 24h ending 1200Z on the 15th "
            f"(see the day_definition attribute), so converting an instant would pick a "
            f"day silently. Pass a datetime.date or a 'YYYYMMDD' string."
        )
    if isinstance(value, _date):
        return value.strftime("%Y%m%d")
    return value


def _as_element_list(element: str | Sequence[str]) -> list[str]:
    if isinstance(element, str):
        return [element]
    elements = list(element)
    if not elements:
        raise ValueError("element must name at least one variable")
    return elements


def _resolve_dates(
    dates: DateInput | Sequence[DateInput] | None,
    start: DateInput | None,
    end: DateInput | None,
) -> list[str]:
    """Turn the caller's date arguments into a list. Exactly one of ``dates`` or ``start``/``end``.

    ``dates`` accepts a single date or a list (contiguous or scattered); ``start``/``end`` is a
    contiguous range expanded at the timestep their format implies.
    """
    has_range = start is not None or end is not None
    if dates is not None and has_range:
        raise ValueError("pass either dates= or start=/end=, not both")
    if dates is not None:
        return _as_date_list(dates)
    if start is not None and end is not None:
        return _endpoints.expand_range(_as_date_token(start), _as_date_token(end))
    raise ValueError("pass dates= (a date or list) or a start=/end= range")


def _first_few(dates: list[str], limit: int = 6) -> str:
    """Name the missing dates, but not all of them — a range off by a year is 365 tokens, and a
    message nobody reads to the end is a message that does not say anything."""
    if len(dates) <= limit:
        return ", ".join(dates)
    return f"{', '.join(dates[:limit])} and {len(dates) - limit} more"


def _optional_dates(
    dates: DateInput | Sequence[DateInput] | None,
    start: DateInput | None,
    end: DateInput | None,
) -> list[str] | None:
    """The read side of ``_resolve_dates``: the same rules, plus "none given" meaning everything.

    A fetch must be told which dates to get, so ``_resolve_dates`` raises when it is given nothing.
    A read given nothing reads the destination, which is what every caller did before there was
    anything to pass. Everything else is shared, so a date is written the same way on both sides
    and the refusal to accept a list *and* a range comes from one place.
    """
    if dates is None and start is None and end is None:
        return None
    return [_digits(token) for token in _resolve_dates(dates, start, end)]


def _resolve_geometry(geometry: GeometryInput) -> BaseGeometry:
    """Accept a shapely object, a sequence of them, a GeoJSON path, or a GeoDataFrame duck-type."""
    if isinstance(geometry, BaseGeometry):
        return geometry
    if isinstance(geometry, str | Path):
        return _geometry_from_geojson(Path(geometry))
    if hasattr(geometry, "geometry"):  # a GeoDataFrame-like object
        return cast(BaseGeometry, unary_union(list(geometry.geometry)))
    geoms = list(geometry)
    if not geoms:
        raise ValueError("geometry is empty")
    if all(isinstance(g, BaseGeometry) for g in geoms):
        return cast(BaseGeometry, unary_union(geoms))
    raise TypeError(f"unsupported geometry input: {type(geometry)!r}")


def _geometry_from_geojson(path: Path) -> BaseGeometry:
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("type") == "FeatureCollection":
        return cast(BaseGeometry, unary_union([shape(f["geometry"]) for f in data["features"]]))
    if data.get("type") == "Feature":
        return cast(BaseGeometry, shape(data["geometry"]))
    return cast(BaseGeometry, shape(data))


def _open_or_create_store(
    dest: str | Path,
    *,
    region: str,
    resolution: str,
    geometry: BaseGeometry | None,
    kind: str = "time_series",
) -> Store:
    path = Path(dest)
    if (path / "manifest.json").exists():
        store = Store.open(path)  # geometry inherited; the passed one is ignored on an extend
        if store.kind != kind:
            raise PermanentError(
                f"destination at {path} holds {store.kind!r} grids, not {kind!r}; "
                "use a separate destination for each kind"
            )
        return store
    return Store.create(
        path,
        region=region,
        resolution=resolution,
        geometry=mapping(geometry) if geometry is not None else None,
        kind=kind,
    )


def _refuse_a_buffer_around_nothing(geometry: BaseGeometry | None, buffer: float | None) -> None:
    """``buffer`` widens the crop box. With nothing being cropped there is nothing to widen, and
    accepting it silently would leave a caller believing they had margin they never lost."""
    if geometry is None and buffer is not None:
        raise PermanentError(
            "buffer= widens the area a grid is cropped to, and geometry=None keeps the whole grid, "
            "so there is nothing for it to widen. Drop buffer=, or pass the area you want."
        )


def _check_within_extent(geometry: BaseGeometry, extent: BaseGeometry) -> None:
    gminx, gminy, gmaxx, gmaxy = geometry.bounds
    eminx, eminy, emaxx, emaxy = extent.bounds
    if gminx < eminx or gminy < eminy or gmaxx > emaxx or gmaxy > emaxy:
        raise PermanentError(
            "requested geometry is wider than the destination's stored extent; "
            "fetch a wider area into a new destination instead of reading past this one"
        )


def _encode_cog(da: xr.DataArray) -> bytes:
    """Re-encode a cropped grid to COG bytes, filling NaN with PRISM's -9999 nodata sentinel."""
    single = da.isel(time=0) if "time" in da.dims else da
    values = np.where(np.isnan(single.values), _NODATA, single.values).astype("float32")
    height, width = values.shape
    with MemoryFile() as memfile:
        with memfile.open(
            driver="GTiff",
            height=height,
            width=width,
            count=1,
            dtype="float32",
            crs=single.rio.crs,
            transform=single.rio.transform(),
            nodata=_NODATA,
            tiled=True,
            blockxsize=16,
            blockysize=16,
            compress="deflate",
        ) as dst:
            dst.write(values, 1)
        return cast(bytes, memfile.read())
