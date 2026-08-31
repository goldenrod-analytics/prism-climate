"""Probe: is the in-package release number the same counter as the gridCount service?
(docs/requirements.md §9 #6; findings.md §4)

Probe #0 turned up `PRISM_DATASET_RELEASE_NUMBER` = 8 for one grid and 9 for another, while §2
assumes daily grids top out at 8 and the `gridCount` service returns 1–8. So either the cap is
wrong or the package's release number and the service's grid count are two different numbers. This
probe settles it cheaply: for every PRISM grid already cached by the day-boundary probe, it reads
`PRISM_DATASET_RELEASE_NUMBER` out of the package and asks the `gridCount` service for the same
date, then lines the two up.

It downloads NO grids — it only reads the on-disk cache and makes small metadata calls to the
gridCount service (which do not spend the twice-per-file-per-24h grid-download budget).

    uv run python probes/probe_version_signals.py
"""

from __future__ import annotations

import io
import tempfile
import zipfile
from pathlib import Path

from _common import ProbeFetchError, fetch_text, gridcount_url

CACHE_DIR = Path(tempfile.gettempdir()) / "prism_probe_cache"

# Fields worth surfacing from .info.txt alongside the release number.
_INFO_KEYS = (
    "PRISM_DATASET_RELEASE_NUMBER",
    "PRISM_DATASET_TYPE",
    "PRISM_DATASET_CREATE_DATE",
)


def info_txt_fields(zip_bytes: bytes) -> dict[str, str]:
    """Parse the `KEY: value` lines of the `.info.txt` inside a grid package."""
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        name = next(n for n in zf.namelist() if n.lower().endswith(".info.txt"))
        text = zf.read(name).decode("utf-8", errors="replace")
    fields: dict[str, str] = {}
    for line in text.splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            fields[key.strip()] = value.strip()
    return fields


def parse_cache_name(path: Path) -> tuple[str, str, str] | None:
    """Return (element, region, date) from a cache filename like `tmax_us_4km_20250315.zip`."""
    parts = path.stem.split("_")
    if len(parts) != 4:
        return None
    element, region, _res, date = parts
    return element, region, date


def service_gridcount(element: str, region: str, date: str) -> str:
    """Fetch the gridCount service value for one element/date. Returns the raw first token so an
    unexpected shape (a header, a tab-delimited row) is visible rather than swallowed."""
    try:
        text = fetch_text(gridcount_url(element, date, region=region))
    except ProbeFetchError as exc:
        return f"ERROR: {exc}"
    stripped = text.strip()
    return stripped.split()[0] if stripped else "(empty)"


def main() -> None:
    zips = sorted(CACHE_DIR.glob("*.zip"))
    if not zips:
        print(f"No cached grids under {CACHE_DIR}. Run probe_day_boundary.py first.")
        return

    print(
        f"Comparing in-package release number vs gridCount service for {len(zips)} cached grids.\n"
    )
    header = (
        f"{'element':7s} {'date':9s} {'pkg_release':11s} {'service_gridCount':17s} "
        f"{'match':5s} type / create_date"
    )
    print(header)
    print("-" * len(header))

    mismatches = 0
    for path in zips:
        parsed = parse_cache_name(path)
        if parsed is None:
            print(f"(skipped unrecognized cache file: {path.name})")
            continue
        element, region, date = parsed
        data = path.read_bytes()
        if not zipfile.is_zipfile(io.BytesIO(data)):
            print(f"{element:7s} {date:9s} (cached refusal / non-grid — skipped)")
            continue
        fields = info_txt_fields(data)
        pkg_release = fields.get("PRISM_DATASET_RELEASE_NUMBER", "?")
        service = service_gridcount(element, region, date)
        match = "yes" if pkg_release == service else "NO"
        if match == "NO":
            mismatches += 1
        dtype = fields.get("PRISM_DATASET_TYPE", "?")
        created = fields.get("PRISM_DATASET_CREATE_DATE", "?")
        print(
            f"{element:7s} {date:9s} {pkg_release:11s} {service:17s} {match:5s} {dtype} / {created}"
        )

    print(
        f"\n{mismatches} of {len(zips)} disagree. If the package release number and the service "
        "gridCount differ, they are different counters — record which is which in findings.md §4."
    )


if __name__ == "__main__":
    main()
