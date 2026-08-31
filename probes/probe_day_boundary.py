"""Probe: which day-window does a PRISM daily grid value correspond to? (docs/requirements.md §9 #1)

The blocking question. A PRISM "day" is nominally the 24 hours ending at 12Z, not local midnight,
and how tmin/tmax attribute to a labeled calendar date can silently offset a downstream GDD sum by
a day. This probe establishes the real attribution empirically, then that fact graduates into a
test that guards against regressions (tests/test_day_boundary.py) — the probe uses live data it
never ships; the test locks the fact in against a hand-built fixture (see probes/README.md).

METHOD (revised after probe #0). PRISM's `.stn.csv` turned out to carry no station values, so the
clean station-to-station comparison is impossible. Instead we compare the **PRISM grid cell** at a
station's location against that station's own **hourly** observations, re-aggregated to a daily
max/min under three candidate windows for a labeled date D:

  * W_local        — local midnight D → local midnight D+1  (DST-aware, via IANA timezone)
  * W_12Z_end_D    — 24 h ending 12Z on D      (i.e. 12Z D-1 → 12Z D)
  * W_12Z_end_Dp1  — 24 h ending 12Z on D+1    (i.e. 12Z D → 12Z D+1)

Whichever window's series best matches PRISM's grid-cell series (lowest mean absolute error) is
PRISM's effective convention. We report the winner per station AND whether it is consistent across
stations — scatter would mean PRISM inherits per-network observation-time conventions rather than
one global day, which matters a lot for a GDD sum.

Design choices baked in here, all discussed:
  * Hourly source is USCRN (research-grade; flat files carry UTC timestamps and hourly T_MAX/T_MIN
    directly; each file reports its own station coordinates). Swapping to GHCNh touches only
    `fetch_hourly()`.  ** The USCRN file stems below are BEST-GUESS and must be verified against
    the USCRN station inventory: https://www.ncei.noaa.gov/pub/data/uscrn/products/stations.tsv **
  * Dates are sampled across two years and all seasons (both DST directions), so a fixed-12Z
    convention and a local-day convention make visibly different predictions across the change.
  * tmin is the finer discriminator (W_local and W_12Z_end_Dp1 overlap all afternoon, diverging
    around the dawn minimum); tmax mainly rejects the whole-day-off W_12Z_end_D.
  * Arizona is a fixed-offset control (America/Phoenix never shifts).

FETCH COST — read before running. Each date needs a full-CONUS grid per element (no server-side
subset), so 12 sample dates × 2 elements = 24 PRISM downloads (~3 MB each at 4 km). Downloads are
cached on disk (CACHE_DIR) so re-runs do not re-fetch and do not spend the twice-per-file-per-24h
budget. Even so, the first run is a real, paced sweep — run it deliberately.

    uv run python probes/probe_day_boundary.py
"""

from __future__ import annotations

import io
import math
import tempfile
import time
import zipfile
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import requests
from _common import USER_AGENT, ProbeFetchError, RateLimitRejection, data_url, fetch
from rasterio.io import MemoryFile
from rasterio.warp import transform as warp_transform

# --- Configuration ----------------------------------------------------------------------------

# Sample dates spread across the last two full years and all seasons, to re-check the 12Z result
# well beyond the single March-2025 window. Odd months (Jan, Mar, May, Jul, Sep, Nov) cover both
# DST directions (spring-forward near March, fall-back near November) and the full temperature
# range, which sharpens the window comparison.
SAMPLE_DATES: tuple[date, ...] = tuple(
    date(year, month, 15) for year in (2024, 2025) for month in (1, 3, 5, 7, 9, 11)
)

RES = "4km"  # 4 km (upscaled from 800 m). Drop to "800m" only if a station comes out ambiguous.
REGION = "us"

# PRISM element -> how to reduce the hourly series over a window ("max" for tmax, "min" for tmin).
ELEMENTS: tuple[tuple[str, str], ...] = (("tmax", "max"), ("tmin", "min"))

CANDIDATE_WINDOWS = ("W_local", "W_12Z_end_D", "W_12Z_end_Dp1")


@dataclass(frozen=True)
class Station:
    label: str
    uscrn_stem: str  # BEST-GUESS — verify against the USCRN station inventory (module docstring)
    tz: str  # IANA name; encodes DST and Arizona's non-observance


# Four stations across time zones; Arizona is the fixed-offset control. Coordinates are read from
# the USCRN file itself, so only the stem and timezone are configured here.
STATIONS: tuple[Station, ...] = (
    Station("Arizona (Tucson)", "AZ_Tucson_11_W", "America/Phoenix"),
    Station("Colorado (Boulder)", "CO_Boulder_14_W", "America/Denver"),
    Station("N. Carolina (Asheville)", "NC_Asheville_13_S", "America/New_York"),
    Station("California (Bodega)", "CA_Bodega_6_WSW", "America/Los_Angeles"),
)

CACHE_DIR = Path(tempfile.gettempdir()) / "prism_probe_cache"

# Pacific local time governs the rate-limit reset — the refusal says "twice in one day (Pacific
# local time)" (findings.md §2). So a refusal marker is scoped to the Pacific calendar day it was
# written on and expires on its own the next Pacific day; no one has to remember to clear it.
PACIFIC = ZoneInfo("America/Los_Angeles")

# USCRN CRNH0203 hourly columns are whitespace-delimited and fixed-order (0-indexed here).
# Full definitions: https://www.ncei.noaa.gov/pub/data/uscrn/products/hourly02/headers.txt
_U_UTC_DATE, _U_UTC_TIME = 1, 2
_U_LON, _U_LAT = 6, 7
_U_TMAX, _U_TMIN = 10, 11
_USCRN_MISSING = -9999.0


# --- Hourly observations (USCRN) --------------------------------------------------------------


@dataclass
class HourlyStation:
    lon: float
    lat: float
    records: list[tuple[datetime, float, float]]  # (utc_hour, t_max_c, t_min_c), NaN for missing


def fetch_hourly(station: Station, years: list[int]) -> HourlyStation:
    """Fetch and parse the USCRN yearly hourly files for the given years, merged. Returns station
    coordinates (from the files) and hourly (UTC timestamp, T_MAX, T_MIN) records across all years.
    Swap this function to change the source."""
    lon = lat = math.nan
    records: list[tuple[datetime, float, float]] = []
    for year in years:
        url = (
            f"https://www.ncei.noaa.gov/pub/data/uscrn/products/hourly02/{year}/"
            f"CRNH0203-{year}-{station.uscrn_stem}.txt"
        )
        time.sleep(1.0)  # be polite to NCEI (not PRISM, so _common's throttle does not apply)
        response = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=120)
        if response.status_code != 200:
            raise RuntimeError(
                f"USCRN fetch failed for {station.label}: HTTP {response.status_code} at {url}. "
                f"Verify the stem against the USCRN inventory (see module docstring)."
            )
        for line in response.text.splitlines():
            fields = line.split()
            if len(fields) <= _U_TMIN:
                continue
            ts = datetime.strptime(
                f"{fields[_U_UTC_DATE]}{fields[_U_UTC_TIME]}", "%Y%m%d%H%M"
            ).replace(tzinfo=UTC)
            t_max = float(fields[_U_TMAX])
            t_min = float(fields[_U_TMIN])
            records.append(
                (
                    ts,
                    math.nan if t_max == _USCRN_MISSING else t_max,
                    math.nan if t_min == _USCRN_MISSING else t_min,
                )
            )
            if math.isnan(lon):
                lon, lat = float(fields[_U_LON]), float(fields[_U_LAT])

    if not records:
        raise RuntimeError(f"USCRN files for {station.label} parsed to zero records ({years}).")
    return HourlyStation(lon=lon, lat=lat, records=records)


def window_bounds(window: str, d: date, tz: ZoneInfo) -> tuple[datetime, datetime]:
    """UTC [start, end) for a candidate window on labeled date D."""
    if window == "W_local":
        start_local = datetime(d.year, d.month, d.day, tzinfo=tz)
        return start_local.astimezone(UTC), (start_local + timedelta(days=1)).astimezone(UTC)
    if window == "W_12Z_end_D":
        end = datetime(d.year, d.month, d.day, 12, tzinfo=UTC)
        return end - timedelta(days=1), end
    if window == "W_12Z_end_Dp1":
        start = datetime(d.year, d.month, d.day, 12, tzinfo=UTC)
        return start, start + timedelta(days=1)
    raise ValueError(f"unknown window {window!r}")


def daily_extreme(hourly: HourlyStation, start: datetime, end: datetime, kind: str) -> float:
    """Max T_MAX (or min T_MIN) over the hourly records whose UTC timestamp lies in [start, end)."""
    col = 1 if kind == "max" else 2
    vals = [
        rec[col] for rec in hourly.records if start <= rec[0] < end and not math.isnan(rec[col])
    ]
    if not vals:
        return math.nan
    return max(vals) if kind == "max" else min(vals)


# --- PRISM grid cell --------------------------------------------------------------------------


def _pacific_today() -> date:
    """The current date in Pacific local time — the calendar the rate-limit reset follows."""
    return datetime.now(tz=PACIFIC).date()


def prism_zip(element: str, d: date) -> bytes:
    """Return the grid-package zip bytes for one element/date, from the on-disk cache if present,
    else one paced live fetch. Caching protects the twice-per-Pacific-day download budget.

    If PRISM refuses the download (rate limit — see _common.RateLimitRejection), a marker file
    dated with today's Pacific date is written and the error re-raised, so nothing re-requests the
    same file again *that Pacific day* (which would risk an IP block). The marker is honored only on
    its own Pacific date; on any later day it is treated as stale and removed, so the probe retries
    automatically once the limit has reset. No manual cleanup is needed."""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    stem = f"{element}_{REGION}_{RES}_{d:%Y%m%d}"
    zip_path = CACHE_DIR / f"{stem}.zip"
    refused_path = CACHE_DIR / f"{stem}.refused"

    # A valid cached grid always wins.
    if zip_path.exists():
        data = zip_path.read_bytes()
        if zipfile.is_zipfile(io.BytesIO(data)):
            return data
        # Legacy: an older run wrote a refusal into the .zip slot. Migrate it to a dated marker,
        # using the file's modification time as the Pacific date it was refused, then fall through.
        legacy_date = datetime.fromtimestamp(zip_path.stat().st_mtime, tz=PACIFIC).date()
        refused_path.write_text(f"{legacy_date.isoformat()}\n{data.decode('utf-8', 'replace')}")
        zip_path.unlink()

    # A refusal marker blocks a re-request only on the Pacific day it was written; the limit resets
    # at Pacific midnight, so an older marker is stale and we may try again.
    if refused_path.exists():
        marker_date = date.fromisoformat(refused_path.read_text().splitlines()[0])
        if marker_date == _pacific_today():
            raise RateLimitRejection(
                f"{element} {d:%Y-%m-%d}: refused earlier today (Pacific); skipping to avoid "
                f"another offense. The marker clears itself after Pacific midnight."
            )
        refused_path.unlink()  # stale — the daily limit has reset

    try:
        result = fetch(data_url(element, f"{d:%Y%m%d}", res=RES, region=REGION))
    except RateLimitRejection as exc:
        refused_path.write_text(f"{_pacific_today().isoformat()}\n{exc.body}")
        raise
    zip_path.write_bytes(result.content)
    return result.content


def prism_cell(zip_bytes: bytes, lon: float, lat: float) -> float:
    """Sample the PRISM grid (the .tif inside the package) at lon/lat by nearest cell. NaN if the
    cell is PRISM's nodata."""
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        tif_name = next(
            n
            for n in zf.namelist()
            if n.lower().endswith(".tif") and not n.lower().endswith(".aux.xml")
        )
        tif_bytes = zf.read(tif_name)
    with MemoryFile(tif_bytes) as mf, mf.open() as ds:
        xs, ys = warp_transform("EPSG:4326", ds.crs, [lon], [lat])
        row, col = ds.index(xs[0], ys[0])
        value = float(ds.read(1)[row, col])
        if ds.nodata is not None and value == ds.nodata:
            return math.nan
        return value


# --- Comparison -------------------------------------------------------------------------------


def mae_and_r(a: list[float], b: list[float]) -> tuple[float, float, int]:
    """Mean absolute error, Pearson r, and paired-sample count, ignoring NaN pairs."""
    aa, bb = np.asarray(a, float), np.asarray(b, float)
    mask = ~(np.isnan(aa) | np.isnan(bb))
    n = int(mask.sum())
    if n < 3:
        return math.nan, math.nan, n
    diff = aa[mask] - bb[mask]
    return float(np.mean(np.abs(diff))), float(np.corrcoef(aa[mask], bb[mask])[0, 1]), n


def evaluate_station(station: Station, dates: list[date]) -> None:
    tz = ZoneInfo(station.tz)
    years = sorted({d.year for d in dates})
    print(f"\n=== {station.label}  ({station.tz}) ===")
    try:
        hourly = fetch_hourly(station, years)
    except RuntimeError as exc:
        print(f"  SKIPPED — {exc}")
        return
    print(
        f"  USCRN coords: lon {hourly.lon:.4f}, lat {hourly.lat:.4f}; "
        f"{len(hourly.records)} hourly rows"
    )

    for element, kind in ELEMENTS:
        prism_series = []
        for d in dates:
            try:
                prism_series.append(prism_cell(prism_zip(element, d), hourly.lon, hourly.lat))
            except ProbeFetchError as exc:  # RateLimitRejection included; skip this date as NaN
                print(f"    ! {element} {d:%Y-%m-%d} skipped: {exc}")
                prism_series.append(math.nan)
        print(f"\n  {element}: window fits (lower MAE = better)")
        scored = []
        for window in CANDIDATE_WINDOWS:
            hourly_series = [
                daily_extreme(hourly, *window_bounds(window, d, tz), kind) for d in dates
            ]
            mae, r, n = mae_and_r(prism_series, hourly_series)
            scored.append((mae, window, r, n))
            print(f"    {window:16s}  MAE={mae:6.3f} °C   r={r:+.3f}   n={n}")
        best = min(scored, key=lambda s: math.inf if math.isnan(s[0]) else s[0])
        print(f"    -> best fit: {best[1]}  (MAE={best[0]:.3f} °C)")


def main() -> None:
    dates = list(SAMPLE_DATES)
    print(
        f"Day-boundary probe: {len(dates)} sample dates "
        f"({dates[0]} .. {dates[-1]}), res {RES}.\n"
        f"PRISM grids cached under {CACHE_DIR}."
    )
    for station in STATIONS:
        evaluate_station(station, dates)
    print(
        "\nDone. Record the winning window (and whether it is consistent across stations) in "
        "probes/findings.md §1, then encode it in docs/requirements.md and "
        "tests/test_day_boundary.py."
    )


if __name__ == "__main__":
    main()
