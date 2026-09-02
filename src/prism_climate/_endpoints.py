"""Build PRISM file paths and metadata URLs (design.md §2 `_endpoints`).

Pure string work, no network. This is the one place that knows PRISM's path shapes: the file tree
(FTP and its HTTPS mirror), the metadata web service, the resolution-token quirk (the request path
uses ``4km``/``800m``; filenames use ``25m``/``30s``), and the corrected live tree order — the
``an``/``lt`` dataset segment comes *before* resolution, correcting the FTP PDF (requirements §2,
findings §5). A path built from the PDF order returns ``550 No such file or directory``, which reads
like a network failure rather than a path bug, so the order is pinned and tested here.

Validation lives here too: an unrecognized element, region, or resolution raises rather than
building a doomed path (the never-default rule, requirements §6).
"""

from __future__ import annotations

from ._errors import (
    DateOutOfRange,
    UnknownDataset,
    UnknownElement,
    UnknownRegion,
    UnknownResolution,
)

# --- PRISM's valid values (requirements §2) -------------------------------------------------

#: The seven standard time-series elements. Solar variables are normals-only in this release.
TIME_SERIES_ELEMENTS = frozenset({"ppt", "tmin", "tmax", "tmean", "tdmean", "vpdmin", "vpdmax"})
#: The four solar variables — available only as normals, at 800m, monthly (findings §3).
SOLAR_ELEMENTS = frozenset({"soltotal", "solclear", "solslope", "soltrans"})
#: Every element valid for a normals request.
NORMALS_ELEMENTS = TIME_SERIES_ELEMENTS | SOLAR_ELEMENTS

#: Regions PRISM serves; only ``us`` is implemented here (requirements §8).
_PRISM_REGIONS = frozenset({"us", "hi", "ak", "pr"})
_IMPLEMENTED_REGIONS = frozenset({"us"})

#: Request-path resolution → the token that appears in the filename (findings §0).
_RES_FILENAME_TOKEN = {"4km": "25m", "800m": "30s"}
#: A resolution PRISM defines but does not yet serve (requirements §6).
_UNSERVED_RESOLUTIONS = frozenset({"400m"})

_FTP_HOST = "ftp://prism.oregonstate.edu"
_MIRROR_HOST = "https://data.prism.oregonstate.edu"
_WEB_SERVICE = "https://services.nacse.org/prism/data/get"

# The earliest dates PRISM serves, per timestep (requirements §2).
_DAILY_FLOOR = (1981, 1, 1)
_MONTHLY_FLOOR_YEAR = 1895


# --- Validation helpers ---------------------------------------------------------------------


#: The only dataset segment this library fetches. PRISM's tree also carries ``lt``, the long-term
#: 800m monthly dataset, and requirements §2 says twice that we want ``an`` and never ``lt`` — the
#: same choice as the web service's "do not append /lt" rule. So ``lt`` is refused rather than
#: merely defaulted away from: it is 800m monthly only, so pairing it with a daily date or 4km is a
#: combination PRISM does not serve, and accepting it would mean a path nothing here tests failing
#: as a 404 per date instead of up front.
_DATASET = "an"


def _check_dataset(dataset: str) -> None:
    if dataset == _DATASET:
        return
    if dataset == "lt":
        raise UnknownDataset(
            "dataset 'lt' is a real segment in PRISM's tree — the long-term 800m monthly dataset — "
            "and this library deliberately does not fetch it (requirements §2). Use 'an', the "
            "modeled all-networks dataset."
        )
    raise UnknownDataset(
        f"unknown dataset {dataset!r}; this library fetches 'an' (lowercase), the modeled "
        "all-networks dataset. PRISM's tree also carries 'lt', which is deliberately not used here."
    )


def _check_region(region: str) -> None:
    if region in _IMPLEMENTED_REGIONS:
        return
    if region in _PRISM_REGIONS:
        raise UnknownRegion(
            f"region {region!r} is not yet implemented; only 'us' (CONUS) is served by this library"
        )
    raise UnknownRegion(f"unknown region {region!r}; PRISM serves one of {sorted(_PRISM_REGIONS)}")


def _res_token(res: str) -> str:
    if res in _RES_FILENAME_TOKEN:
        return _RES_FILENAME_TOKEN[res]
    if res in _UNSERVED_RESOLUTIONS:
        raise UnknownResolution(
            f"{res} is not yet served by PRISM for region us; use '4km' or '800m'"
        )
    raise UnknownResolution(f"unknown resolution {res!r}; use '4km' or '800m'")


def _check_time_series_element(element: str) -> None:
    if element in TIME_SERIES_ELEMENTS:
        return
    if element in SOLAR_ELEMENTS:
        raise UnknownElement(
            f"solar variable {element!r} is available only as a normal in this release "
            "(solar time-series is deferred); use fetch_normals"
        )
    raise UnknownElement(
        f"unknown element {element!r}; PRISM serves one of {sorted(TIME_SERIES_ELEMENTS)}"
    )


def _check_normals_element(element: str) -> None:
    if element not in NORMALS_ELEMENTS:
        raise UnknownElement(
            f"unknown element {element!r}; PRISM normals serve one of {sorted(NORMALS_ELEMENTS)}"
        )


def expand_range(start: str, end: str) -> list[str]:
    """Expand a contiguous ``start``..``end`` range (inclusive) into a list of date tokens.

    The timestep is inferred from the token shape — daily (``YYYYMMDD``), monthly (``YYYYMM``), or
    annual (``YYYY``) — and ``start`` and ``end`` must be the same shape. Each end is validated as a
    real, in-range PRISM date. Returns digit tokens, the form the rest of the pipeline accepts.
    """
    from datetime import date as _date
    from datetime import timedelta as _timedelta

    _timestep_and_token(start)  # validate calendar + range on each end
    _timestep_and_token(end)
    tok_s, tok_e = _digits(start), _digits(end)
    if len(tok_s) != len(tok_e):
        raise ValueError(f"range ends must be the same timestep; got {start!r} and {end!r}")
    if tok_s > tok_e:  # same-length zero-padded tokens compare lexically as they do numerically
        raise ValueError(f"range start {start!r} is after end {end!r}")

    if len(tok_s) == 8:
        d0 = _date(int(tok_s[:4]), int(tok_s[4:6]), int(tok_s[6:8]))
        d1 = _date(int(tok_e[:4]), int(tok_e[4:6]), int(tok_e[6:8]))
        out = []
        while d0 <= d1:
            out.append(d0.strftime("%Y%m%d"))
            d0 += _timedelta(days=1)
        return out
    if len(tok_s) == 6:
        cur = int(tok_s[:4]) * 12 + (int(tok_s[4:6]) - 1)
        last = int(tok_e[:4]) * 12 + (int(tok_e[4:6]) - 1)
        out = []
        while cur <= last:
            year, month = divmod(cur, 12)
            out.append(f"{year:04d}{month + 1:02d}")
            cur += 1
        return out
    return [f"{year:04d}" for year in range(int(tok_s), int(tok_e) + 1)]


def _digits(date: str) -> str:
    """Strip dashes from a date token, leaving PRISM's ``YYYYMMDD``/``YYYYMM``/``YYYY`` form."""
    token = date.replace("-", "")
    if not token.isdigit():
        raise ValueError(f"date {date!r} is not a PRISM date token (YYYYMMDD, YYYYMM, or YYYY)")
    return token


def _timestep_and_token(date: str, *, check_range: bool = True) -> tuple[str, str]:
    """Classify a time-series date token and validate it as a real, in-range calendar date.

    Returns ``(timestep, token)`` where ``timestep`` is ``daily`` (which lives in a ``daily/``
    directory) or ``monthly`` (which holds both monthly and annual grids). Raises ``ValueError``
    on a malformed token and ``DateOutOfRange`` on a date before PRISM's record.
    """
    token = _digits(date)
    if len(token) == 8:
        year, month, day = int(token[:4]), int(token[4:6]), int(token[6:8])
        _validate_calendar(year, month, day)
        if check_range and (year, month, day) < _DAILY_FLOOR:
            raise DateOutOfRange(
                f"daily date {date!r} is before PRISM's record (daily starts 1981-01-01)"
            )
        return "daily", token
    if len(token) == 6:
        year, month = int(token[:4]), int(token[4:6])
        _validate_calendar(year, month, 1)
        if check_range and year < _MONTHLY_FLOOR_YEAR:
            raise DateOutOfRange(
                f"monthly date {date!r} is out of range for this timestep (monthly starts 1895)"
            )
        return "monthly", token
    if len(token) == 4:
        year = int(token)
        if check_range and year < _MONTHLY_FLOOR_YEAR:
            raise DateOutOfRange(
                f"annual date {date!r} is out of range for this timestep (annual starts 1895)"
            )
        return "monthly", token  # annual grids are the bare-year file inside monthly/
    raise ValueError(f"date {date!r} is not a PRISM date token (YYYYMMDD, YYYYMM, or YYYY)")


def _validate_calendar(year: int, month: int, day: int) -> None:
    from datetime import date as _date

    try:
        _date(year, month, day)
    except ValueError as exc:
        raise ValueError(f"{year:04d}-{month:02d}-{day:02d} is not a calendar date") from exc


# --- File tree: time-series grids -----------------------------------------------------------


def _grid_tree_path(element: str, date: str, res: str, region: str, dataset: str) -> str:
    """The tree path body shared by the FTP path and the HTTPS-mirror URL (time series)."""
    _check_time_series_element(element)
    _check_region(region)
    _check_dataset(dataset)
    token = _res_token(res)
    timestep, date_token = _timestep_and_token(date)
    year = date_token[:4]
    filename = f"prism_{element}_{region}_{token}_{date_token}.zip"
    return f"/time_series/{region}/{dataset}/{res}/{element}/{timestep}/{year}/{filename}"


def ftp_grid_path(
    element: str, date: str, res: str = "800m", region: str = "us", dataset: str = "an"
) -> str:
    """The FTP path for one time-series grid (the primary transport)."""
    return _FTP_HOST + _grid_tree_path(element, date, res, region, dataset)


def mirror_grid_url(
    element: str, date: str, res: str = "800m", region: str = "us", dataset: str = "an"
) -> str:
    """The HTTPS-mirror URL for one time-series grid (the fallback) — the same tree path."""
    return _MIRROR_HOST + _grid_tree_path(element, date, res, region, dataset)


# --- File tree: 30-year normals -------------------------------------------------------------


def _normals_tree_path(element: str, period: str, timestep: str, res: str, region: str) -> str:
    """The tree path body shared by the FTP path and the HTTPS-mirror URL (normals)."""
    _check_normals_element(element)
    _check_region(region)
    if timestep not in {"daily", "monthly"}:
        raise ValueError(f"normals timestep must be 'daily' or 'monthly', not {timestep!r}")
    if element in SOLAR_ELEMENTS:
        # solar normals exist only at 800m, monthly (requirements §2, findings §3).
        if res != "800m":
            raise UnknownResolution(f"solar normal {element!r} is served only at 800m, not {res!r}")
        if timestep != "monthly":
            raise ValueError(f"solar normal {element!r} is monthly-only, not {timestep!r}")
    token = _res_token(res)
    period_token = _digits(period)
    filename = f"prism_{element}_{region}_{token}_{period_token}_avg_30y.zip"
    return f"/normals/{region}/{res}/{element}/{timestep}/{filename}"


def ftp_normals_path(
    element: str, period: str, timestep: str, res: str = "800m", region: str = "us"
) -> str:
    """The FTP path for one 30-year normal (the primary transport)."""
    return _FTP_HOST + _normals_tree_path(element, period, timestep, res, region)


def mirror_normals_url(
    element: str, period: str, timestep: str, res: str = "800m", region: str = "us"
) -> str:
    """The HTTPS-mirror URL for one 30-year normal (the fallback) — the same tree path."""
    return _MIRROR_HOST + _normals_tree_path(element, period, timestep, res, region)


# --- Metadata web service (services.nacse.org) — never a file --------------------------------


def releasedate_url(
    element: str,
    date: str,
    res: str = "800m",
    region: str = "us",
    *,
    date2: str | None = None,
    as_json: bool = False,
) -> str:
    """The releaseDate metadata URL: per-date release date, grid count, and data URL.

    A second date makes it a range (one call covers a whole season). ``as_json`` appends
    ``?json=true`` — the JSON is a positional array, not a named-field object (findings §4).
    """
    _check_time_series_element(element)
    _check_region(region)
    _res_token(res)  # validate; releaseDate carries a <res> segment
    _, token = _timestep_and_token(date)
    url = f"{_WEB_SERVICE}/releaseDate/{region}/{res}/{element}/{token}"
    if date2 is not None:
        _, token2 = _timestep_and_token(date2)
        url += f"/{token2}"
    if as_json:
        url += "?json=true"
    return url


def gridcount_url(element: str, date: str, region: str = "us") -> str:
    """The gridCount metadata URL: a single integer 1–8. No ``<res>`` segment — the update number
    is identical across resolutions (requirements §2).

    Provided for completeness (it is a documented PRISM endpoint), but the library does not call it:
    the ``releaseDate`` response already carries the grid count as a field, so one call to
    ``releasedate_url`` gets both the release date and the count. The two return the same number.
    """
    _check_time_series_element(element)
    _check_region(region)
    _, token = _timestep_and_token(date)
    return f"{_WEB_SERVICE}/gridCount/{region}/{element}/{token}"
