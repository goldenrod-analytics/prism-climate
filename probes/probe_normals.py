"""Probe: the 30-year normals — where they live and what's in the package. (findings.md §3)

The last open probe. Its first question ("what is the normals web-service endpoint?") was answered
by finding there ISN'T one: PRISM retired the old `/data/public/normals` path in the Oct 2025
migration, and the current web-service PDF says normals are FTP/website only (findings.md §3). So
normals come from PRISM's anonymous FTP at `prism.oregonstate.edu`, mirrored over HTTPS at
`data.prism.oregonstate.edu` — a static file server we can fetch with plain HTTPS.

The FTP directory tree (from the FTP PDF, confirmed by walking the live mirror) is:
    /normals/<region>/<res>/<variable>/<timestep>/prism_<var>_<region>_<resToken>_<period>_avg_30y.zip
with <period> using 2020 as a placeholder year — daily 2020MMDD, monthly 2020MM, annual 2020 (the
annual file sits inside the monthly/ directory). The four solar variables (soltotal, solslope,
solclear, soltrans) exist ONLY at 800m, not 4km.

This probe downloads ONE normals package and catalogs it, to confirm the delivered format and the
package contents — in particular the normals period and version fields the provenance attrs need
(requirements §3), and what `.stn.csv` means for a 30-year product rather than one dated model run.
The static mirror has no twice-per-day rate limit, but we still pace and identify ourselves.

    uv run python probes/probe_normals.py                        # tmin monthly 202005, 4km
    uv run python probes/probe_normals.py 20200501 tmin daily    # a daily normal
    uv run python probes/probe_normals.py 2020     tmin monthly  # the annual normal (bare year)
    uv run python probes/probe_normals.py 202007 soltotal monthly 800m  # solar, 800m only

It prints what it found and writes nothing. Copy the facts into probes/findings.md §3.
"""

from __future__ import annotations

import csv
import io
import sys
import zipfile

from _common import Fetched, ProbeFetchError, fetch_static, normals_url

# Defaults: a monthly tmin normal at 4km — a standard variable, to nail the package contents.
ELEMENT = "tmin"
PERIOD = "202005"  # May; monthly token is 2020MM, daily 2020MMDD, annual 2020
TIMESTEP = "monthly"
RES = "4km"
REGION = "us"

STN_ROWS_TO_SHOW = 3


def _report_verbatim(name: str, text: str) -> None:
    """Print a small text member in full. `.info.txt` should carry the normals period and a version
    field; the `.xml` should carry the units (the solar variables especially)."""
    print(f"\n--- {name} (verbatim) ---")
    print(text.rstrip())


def _report_stn_csv(name: str, text: str) -> None:
    """Print a `.stn.csv`'s header, row count, and first rows. For a 30-year normal there is no
    single dated model run, so what this file even means is one of the open questions."""
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        print(f"\n--- {name} is empty ---")
        return
    header, *data = rows
    print(f"\n--- {name}: {len(data)} data rows ---")
    print(f"columns ({len(header)}): {header}")
    for i, row in enumerate(data[:STN_ROWS_TO_SHOW]):
        print(f"  row {i}: {row}")


def inspect(result: Fetched) -> None:
    print(f"Filename (from URL): {result.filename}")
    print(f"Downloaded {len(result.content):,} bytes (HTTP {result.status_code})")

    buffer = io.BytesIO(result.content)
    if not zipfile.is_zipfile(buffer):
        print("\nResponse is NOT a zip archive. First 500 bytes of the payload:")
        print(result.content[:500])
        return

    with zipfile.ZipFile(buffer) as zf:
        names = zf.namelist()
        print("\nFiles inside the normals package:")
        for name in names:
            print(f"  {name}  ({zf.getinfo(name).file_size:,} bytes)")

        for name in names:
            lower = name.lower()
            if lower.endswith(".info.txt") or lower.endswith(".xml"):
                _report_verbatim(name, zf.read(name).decode("utf-8", errors="replace"))
            elif lower.endswith(".stn.csv"):
                _report_stn_csv(name, zf.read(name).decode("utf-8", errors="replace"))

        if not any(n.lower().endswith(".stn.csv") for n in names):
            print(
                "\nNo .stn.csv in the normals package — record that (it differs from time-series)."
            )


def main() -> None:
    period = sys.argv[1] if len(sys.argv) > 1 else PERIOD
    element = sys.argv[2] if len(sys.argv) > 2 else ELEMENT
    timestep = sys.argv[3] if len(sys.argv) > 3 else TIMESTEP
    res = sys.argv[4] if len(sys.argv) > 4 else RES
    region = sys.argv[5] if len(sys.argv) > 5 else REGION

    url = normals_url(element, period, timestep, res=res, region=region)
    print(f"Fetching one normals package (paced, identified): {url}")
    print(f"  element={element} period={period} timestep={timestep} res={res} region={region}")
    try:
        inspect(fetch_static(url))
    except ProbeFetchError as exc:
        print(f"\nProbeFetchError (a 404 here means a wrong path/token — check the tree): {exc}")
    print("\nDone. Copy the relevant facts into probes/findings.md §3.")


if __name__ == "__main__":
    main()
