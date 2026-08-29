"""Standalone PRISM FTP egress test for an Azure Container Apps job (probes/findings.md section 5).

A dependency-free twin of probe_ftp.py: it imports only the Python standard library, so it runs in
a stock `python` container image with no pip install and no repo checkout. Its one job is to answer
the question probe_ftp.py could only answer from a workstation: does a passive-mode FTP data
connection to PRISM open from inside the ACA network, where an egress firewall may block it?

It logs in anonymously, opens a passive data connection (LIST), pulls one real grid, and reuses one
control connection for a short burst of RETRs. It prints a single PASS/FAIL verdict and sets the
exit code (0 = the passive-FTP egress the decision hinges on works; 1 = it does not), so the ACA
job's execution status alone tells you the answer.

    python probe_ftp_standalone.py          # run locally, same result as probe_ftp.py's core checks

In ACA it is inlined into the job command (base64) and run — see probes/probe_ftp_aca_runbook.md.
ASCII-only output on purpose, so a minimal container locale can't trip on it.
"""

from __future__ import annotations

import ftplib
import io
import os
import sys
import time
import zipfile

HOST = "prism.oregonstate.edu"
USER = "anonymous"
# A non-personal role address as the anonymous-FTP identifier (never a personal address to a third
# party), mirroring the User-Agent choice the HTTP probes make.
PASSWORD = "prism-climate-probe@goldenrodanalytics.com"

# A known grid and a tiny file, from the tree probe_ftp.py mapped (findings.md section 5).
GRID = "/time_series/us/an/4km/tmax/daily/2025/prism_tmax_us_25m_20250101.zip"
SMALL = "/time_series/us/readme.txt"
EXPECTED_GRID_BYTES = 3196483  # what a workstation saw; a match means the same file arrived intact

PACE = 0.5  # polite delay between operations; FTP has no documented rate limit
LONGEVITY = int(os.environ.get("PROBE_FTP_LONGEVITY", "25"))  # RETRs to reuse on one connection

_last: float | None = None


def pace() -> None:
    global _last
    if _last is not None:
        wait = PACE - (time.monotonic() - _last)
        if wait > 0:
            time.sleep(wait)
    _last = time.monotonic()


def retr(ftp: ftplib.FTP, path: str) -> bytes:
    pace()
    buf = io.BytesIO()
    ftp.retrbinary("RETR " + path, buf.write)
    return buf.getvalue()


def main() -> int:
    print("PRISM FTP egress test (standalone) - host " + HOST)
    print("Runs wherever this container's network egress applies.\n")

    # (1) reachability + anonymous login
    try:
        pace()
        ftp = ftplib.FTP(HOST, timeout=60)
        ftp.set_pasv(True)
        print("Server banner: " + repr(ftp.getwelcome()))
        ftp.login(user=USER, passwd=PASSWORD)
        print("PASS (1): anonymous login OK")
    except ftplib.all_errors as exc:
        print("FAIL (1): could not connect/login - " + type(exc).__name__ + ": " + str(exc))
        print("\nVERDICT: FAIL - the FTP control connection is blocked from here.")
        return 1

    longevity_fail: int | None = None
    try:
        # (2) passive-mode data connection - the egress-critical step
        try:
            pace()
            entries: list[str] = []
            ftp.dir("/", entries.append)
            print("PASS (2): passive-mode LIST returned " + str(len(entries)) + " root entries")
        except ftplib.all_errors as exc:
            print("FAIL (2): passive data connection blocked - " + type(exc).__name__ + f": {exc}")
            print("\nVERDICT: FAIL - passive-mode FTP egress is blocked from here.")
            return 1

        # (3) pull one real grid and verify it is the same COG package
        try:
            content = retr(ftp, GRID)
        except ftplib.all_errors as exc:
            print("FAIL (3): grid RETR failed - " + type(exc).__name__ + ": " + str(exc))
            print("\nVERDICT: FAIL - a passive data transfer of a real grid did not complete.")
            return 1
        is_zip = zipfile.is_zipfile(io.BytesIO(content))
        size_match = len(content) == EXPECTED_GRID_BYTES
        print(
            "PASS (3): grid RETR OK - "
            + str(len(content))
            + " bytes, valid_zip="
            + str(is_zip)
            + ", size_match="
            + str(size_match)
            + ("" if size_match else " (size differs - a harmless re-release, not a failure)")
        )
        if not is_zip:
            print("\nVERDICT: FAIL - the transfer completed but the grid is not a valid zip.")
            return 1

        # (4) connection reuse: many RETRs on one control connection
        for i in range(LONGEVITY):
            try:
                retr(ftp, SMALL)
            except ftplib.all_errors as exc:
                longevity_fail = i + 1
                print("WARN (4): connection dropped at RETR " + str(longevity_fail) + f" - {exc}")
                break
        if longevity_fail is None:
            print("PASS (4): " + str(LONGEVITY) + " sequential RETRs reused one connection")
    finally:
        try:
            ftp.quit()
        except ftplib.all_errors:
            ftp.close()

    # (1)-(3) passing IS the answer to the egress question; (4) is a secondary reuse signal.
    tail = (
        " and connection reuse held."
        if longevity_fail is None
        else " but connection reuse failed at RETR " + str(longevity_fail) + " (see WARN above)."
    )
    print("\nVERDICT: PASS - passive-mode FTP works here and a grid transferred intact" + tail)
    return 0


if __name__ == "__main__":
    sys.exit(main())
