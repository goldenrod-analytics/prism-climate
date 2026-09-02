"""Probe: is a grid's `.stn.csv` the same roster on every date?

budget: grids come over **FTP** at prism.oregonstate.edu, the library's primary transport, with the
HTTPS mirror as the fallback — the same order `CLAUDE.md` requires of the library. Neither path
carries the web service's twice-per-day cap, so nothing here spends the download budget. One
reused control connection, paced, and identified by a role address.

Two questions, one download set.

  A. **Is the station roster identical across dates?** A downstream consumer proposed storing one
     copy per destination instead of one per grid, on the grounds that the file is "the national
     table, essentially identical across dates". If that holds, the roster carries no per-date
     information and is not evidence of a particular model run. If it does not hold, the roster is
     per-grid provenance and every copy has to be kept. findings.md §0 recorded 27,426 rows for
     `tmax / us / 4km / 2025-03-09`; the consumer measured 27,180 for `tmax / us / 800m /
     2026-04-01`, which already suggests they differ — but those differ in resolution too, so the
     comparison is confounded. This isolates each variable: adjacent days, a year, three decades,
     a second element on the same day, and a second resolution on the same day.

  B. **What does the package actually compress to?** The store writes package members out
     unpacked, so a destination holds the uncompressed roster. PRISM ships it zipped. Recording the
     stored-vs-compressed size of every member says how much of that is recoverable by keeping
     them compressed on disk, which is the alternative to discarding them.

Downloads seven grids. Nothing is written to the repository — the grids are read in memory and
discarded, because PRISM's redistribution terms are unsettled (CLAUDE.md).
"""

from __future__ import annotations

import ftplib
import hashlib
import io
import time
import zipfile
from dataclasses import dataclass

from _common import PRISM_NORMALS_HTTPS_BASE, fetch_static

_FTP_HOST = "prism.oregonstate.edu"
_FTP_USER = "anonymous"
# A role address as the anonymous-FTP identifier, never a personal one to a third party —
# the same choice probe_ftp_standalone.py makes.
_FTP_PASSWORD = "prism-climate-probe@goldenrodanalytics.com"
_PACE_SECONDS = 2.0

# The mirror serves the time-series tree from the same host as the normals tree.
_MIRROR = PRISM_NORMALS_HTTPS_BASE
_RES_FILENAME_TOKEN = {"4km": "25m", "800m": "30s"}

_last_request: float | None = None


def _pace() -> None:
    global _last_request
    if _last_request is not None:
        wait = _PACE_SECONDS - (time.monotonic() - _last_request)
        if wait > 0:
            time.sleep(wait)
    _last_request = time.monotonic()


def tree_path(element: str, date: str, res: str = "4km", region: str = "us") -> str:
    """The tree path shared by the FTP path and the HTTPS-mirror URL (_endpoints.py)."""
    token = _RES_FILENAME_TOKEN[res]
    filename = f"prism_{element}_{region}_{token}_{date}.zip"
    return f"/time_series/{region}/an/{res}/{element}/daily/{date[:4]}/{filename}"


def connect() -> ftplib.FTP | None:
    """One anonymous, passive-mode control connection, reused for every grid (CLAUDE.md).

    Returns None when FTP cannot connect, which is the library's cue to fall back to the mirror.
    """
    try:
        _pace()
        ftp = ftplib.FTP(_FTP_HOST, timeout=60)
        ftp.set_pasv(True)
        ftp.login(user=_FTP_USER, passwd=_FTP_PASSWORD)
    except ftplib.all_errors as exc:
        print(f"  FTP unavailable ({type(exc).__name__}: {exc}) — falling back to the mirror.")
        return None
    print(f"  FTP connected: {ftp.getwelcome()!r}")
    return ftp


def retrieve(ftp: ftplib.FTP | None, path: str) -> tuple[bytes, str]:
    """One whole grid, FTP first and the HTTPS mirror as fallback. Never a byte-range read."""
    if ftp is not None:
        try:
            _pace()
            buf = io.BytesIO()
            ftp.retrbinary("RETR " + path, buf.write)
            return buf.getvalue(), "ftp"
        except ftplib.all_errors as exc:
            print(f"  FTP RETR failed ({type(exc).__name__}: {exc}) — trying the mirror.")
    return fetch_static(_MIRROR + path).content, "https"


@dataclass
class Roster:
    label: str
    rows: int
    digest: str  # sha256 of the whole .stn.csv
    ids_digest: str  # sha256 of the sorted station-code column alone
    ids: frozenset[str]
    csv_stored: int  # uncompressed bytes of the .stn.csv
    csv_zipped: int  # its compressed size inside the package
    pkg_stored: int  # uncompressed bytes of every member
    pkg_zipped: int  # the size of the .zip PRISM served
    transport: str  # which path actually delivered it


def read_roster(ftp: ftplib.FTP | None, label: str, element: str, date: str, res: str) -> Roster:
    content, transport = retrieve(ftp, tree_path(element, date, res=res))
    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        stn = next(i for i in zf.infolist() if i.filename.lower().endswith(".stn.csv"))
        body = zf.read(stn.filename)
        # line 1 is a description sentence, line 2 the header, then data rows (findings.md §0).
        lines = body.decode("utf-8", errors="replace").splitlines()
        data = [line for line in lines[2:] if line.strip()]
        codes = frozenset(line.split(",", 1)[0].strip() for line in data)
        return Roster(
            label=label,
            rows=len(data),
            digest=hashlib.sha256(body).hexdigest()[:16],
            ids_digest=hashlib.sha256("\n".join(sorted(codes)).encode()).hexdigest()[:16],
            ids=codes,
            csv_stored=stn.file_size,
            csv_zipped=stn.compress_size,
            pkg_stored=sum(i.file_size for i in zf.infolist()),
            pkg_zipped=len(content),
            transport=transport,
        )


def compare(left: Roster, right: Roster, question: str) -> None:
    same_file = left.digest == right.digest
    same_ids = left.ids == right.ids
    print(f"\n{question}")
    print(f"  {left.label:<28} {left.rows:>7,} rows  sha {left.digest}")
    print(f"  {right.label:<28} {right.rows:>7,} rows  sha {right.digest}")
    print(f"  byte-identical file: {same_file}")
    print(f"  identical station set: {same_ids}")
    if not same_ids:
        only_left = left.ids - right.ids
        only_right = right.ids - left.ids
        print(f"    only in {left.label}: {len(only_left):,}   e.g. {sorted(only_left)[:5]}")
        print(f"    only in {right.label}: {len(only_right):,}   e.g. {sorted(only_right)[:5]}")


def main() -> None:
    print("station-list probe — FTP primary, HTTPS mirror fallback. No download budget spent.\n")
    ftp = connect()

    grids = [
        ("tmax 4km 2024-06-15", "tmax", "20240615", "4km"),
        ("tmax 4km 2024-06-16", "tmax", "20240616", "4km"),
        ("tmax 4km 2023-06-15", "tmax", "20230615", "4km"),
        ("tmax 4km 2010-06-15", "tmax", "20100615", "4km"),
        ("tmax 4km 1981-06-15", "tmax", "19810615", "4km"),
        ("tmin 4km 2024-06-15", "tmin", "20240615", "4km"),
        ("tmax 800m 2024-06-15", "tmax", "20240615", "800m"),
    ]

    read: dict[str, Roster] = {}
    for label, element, date, res in grids:
        print(f"fetching {label} ...", flush=True)
        read[label] = read_roster(ftp, label, element, date, res)

    print("\n" + "=" * 78)
    print("A. Is the roster the same file on every date?")
    print("=" * 78)
    base = read["tmax 4km 2024-06-15"]
    compare(base, read["tmax 4km 2024-06-16"], "Adjacent days (same element, same resolution):")
    compare(base, read["tmax 4km 2023-06-15"], "One year apart:")
    compare(base, read["tmax 4km 2010-06-15"], "Fourteen years apart:")
    compare(base, read["tmax 4km 1981-06-15"], "Forty-three years apart:")
    compare(base, read["tmin 4km 2024-06-15"], "Same day, different element:")
    compare(base, read["tmax 800m 2024-06-15"], "Same day, different resolution:")

    print("\n" + "=" * 78)
    print("B. What does the package compress to?")
    print("=" * 78)
    print(
        f"\n  {'grid':<24} {'.stn.csv on disk':>17} {'zipped':>10} {'ratio':>7}"
        f" {'package on disk':>17} {'served':>10}"
    )
    for label, *_ in grids:
        r = read[label]
        ratio = r.csv_stored / r.csv_zipped if r.csv_zipped else 0
        print(
            f"  {label:<24} {r.csv_stored:>17,} {r.csv_zipped:>10,} {ratio:>6.1f}x"
            f" {r.pkg_stored:>17,} {r.pkg_zipped:>10,}"
        )

    used = ", ".join(sorted({r.transport for r in read.values()}))
    print(f"\n  transports used: {used}")
    if ftp is not None:
        ftp.quit()


if __name__ == "__main__":
    main()
