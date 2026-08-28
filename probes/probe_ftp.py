"""Probe: can we fetch PRISM grids over anonymous FTP instead of the rate-limited web service?

This is the probe Tim's review gated the FTP-transport decision on (PR #1, the "Follow-up: FTP
transport" comment). The requirements' whole §5-§6 architecture — mandatory cache, refusal memory,
2-second pacing, serial-by-default — is derived from the HTTP service's twice-per-file-per-Pacific-
day rate limit. PRISM also serves the same COG zips over anonymous FTP at `prism.oregonstate.edu`,
where there is no documented per-file cap. If that path works from where the library actually runs,
most of that architecture becomes optional. So this probe answers four concrete questions:

  1. **Reachability + anonymous login.** Does `prism.oregonstate.edu` accept an anonymous FTP
     login at all?
  2. **Passive-mode data connections.** A LIST or RETR opens a *second* (data) connection back;
     in passive mode the client dials out to a high port the server names. Unencrypted FTP with
     passive data connections is exactly what cloud egress firewalls tend to block — so this is
     the step that decides the deployment question, and the reason the DECISIVE run of this script
     is from inside an Azure Container Apps job, not a workstation. Same script, run there.
  3. **The directory tree.** Confirm the layout Tim's FTP doc describes
     (`category / region / resolution / variable / timestep / year`) and learn the exact path
     tokens for a daily time-series grid, so the library can build a path without guessing.
  4. **Connection longevity.** FTP has no bulk/directory download — fetching a year is one `RETR`
     per file. The only efficiency over HTTP is reusing one control connection across many `RETR`s.
     Does PRISM's server tolerate that, or drop/refuse after a while?

It writes nothing. Run it, read what it prints, and copy the facts into probes/findings.md (a new
§5). Like every probe it stays paced and identifiable, and never retries into a refusal.

    uv run python probes/probe_ftp.py                      # walk the tree, then the longevity check
    uv run python probes/probe_ftp.py <remote/file/path>   # RETR one exact path once it's known

On Git Bash / MSYS, a leading-slash RETR path gets rewritten into a Windows path; prefix the run
with `MSYS_NO_PATHCONV=1 MSYS2_ARG_CONV_EXCL='*'` to pass it through unchanged. Confirmed working
path: /time_series/us/an/4km/tmax/daily/2025/prism_tmax_us_25m_20250101.zip (findings.md §5).

Note: FTP transfers do NOT spend the HTTP web service's twice-per-day budget (different service),
but we pace anyway — being a polite, identifiable client is the same courtesy either way.
"""

from __future__ import annotations

import ftplib
import io
import os
import sys
import time
import zipfile

from _common import MIN_INTERVAL_SECONDS

# PRISM's anonymous FTP host (Tim's FTP doc, rev. 26 Mar 2025). The HTTPS mirror we already use for
# normals (data.prism.oregonstate.edu) serves the same tree; this probe deliberately exercises the
# FTP protocol, because the passive-data-connection question (2) is what HTTPS cannot answer.
PRISM_FTP_HOST = "prism.oregonstate.edu"

# Anonymous FTP convention is user "anonymous", password an email. We send a NON-personal role
# address as the identifier, mirroring the User-Agent choice in _common.py — never a personal
# address in a credential sent to a third-party service (CLAUDE.md; docs/requirements.md §6).
FTP_ANON_USER = "anonymous"
FTP_ANON_PASSWORD = "prism-climate-probe@goldenrodanalytics.com"

# A candidate path for a daily time-series grid. A first run showed the tree splits on an/lt
# (the modeled "AN" product vs. the "LT" long-term dataset) BEFORE resolution — i.e.
# /time_series/us/<an|lt>/<res>/<variable>/<timestep>/<year>/. The listing at each level confirms
# or corrects these tokens: the probe descends as far as the real tree allows and reports where it
# stops, so a wrong guess here is informative, not fatal.
CANDIDATE_WALK = ["time_series", "us", "an", "4km", "tmax", "daily", "2025"]

# Question (4): how many sequential RETRs one control connection survives. Default is a small,
# fast smoke test; set PROBE_FTP_LONGEVITY (e.g. 200) for the hundreds-scale run. Each RETR of the
# tiny readme still opens a fresh passive DATA connection — the part that's actually fragile — so a
# small file is a faithful, near-zero-cost proxy for a year of grid RETRs. A few real 3 MB grids at
# the end confirm large transfers still work deep into the session.
LONGEVITY_OPS = int(os.environ.get("PROBE_FTP_LONGEVITY", "5"))
LONGEVITY_SMALL_FILE = "/time_series/us/readme.txt"  # 427 bytes, per the tree walk
LONGEVITY_GRID = "/time_series/us/an/4km/tmax/daily/2025/prism_tmax_us_25m_20250101.zip"
LONGEVITY_GRID_EVERY = 50  # also RETR a full grid every Nth op, to stress real transfers too

# The longevity loop uses a lighter pace than the 2 s HTTP floor: FTP has no documented rate limit,
# the files are tiny, and this is a deliberate one-time stress test. Still paced, still identified.
LONGEVITY_PACE_SECONDS = 0.5

_last_op_time: float | None = None


def _pace(interval: float = MIN_INTERVAL_SECONDS) -> None:
    """Keep at least `interval` seconds between FTP operations (default the 2 s HTTP floor). Same
    courtesy as the HTTP probes; FTP has no documented limit, but a polite cadence costs us nothing.
    The longevity loop passes a lighter interval — see LONGEVITY_PACE_SECONDS."""
    global _last_op_time
    if _last_op_time is not None:
        wait = interval - (time.monotonic() - _last_op_time)
        if wait > 0:
            time.sleep(wait)
    _last_op_time = time.monotonic()


def connect() -> ftplib.FTP:
    """Open the control connection and log in anonymously in passive mode. Answers questions (1)
    and starts (2): a failure here is the reachability/login answer, unretried."""
    _pace()
    ftp = ftplib.FTP(PRISM_FTP_HOST, timeout=60)
    ftp.set_pasv(True)  # passive: the client dials out to a server-named port — the egress case
    banner = ftp.getwelcome()
    print(f"Connected to {PRISM_FTP_HOST}. Server banner: {banner!r}")
    ftp.login(user=FTP_ANON_USER, passwd=FTP_ANON_PASSWORD)
    print(f"Anonymous login OK (user={FTP_ANON_USER!r}).")
    return ftp


def list_dir(ftp: ftplib.FTP, path: str) -> list[str]:
    """LIST one directory. The first LIST is the real test of question (2): it opens a passive DATA
    connection, which is what an egress firewall blocks. If this hangs or errors from an ACA job but
    works from a workstation, that is the finding."""
    _pace()
    entries: list[str] = []
    ftp.dir(path, entries.append)  # dir() opens a data connection; a hang here == passive blocked
    return entries


def walk_tree(ftp: ftplib.FTP) -> None:
    """Descend CANDIDATE_WALK level by level, printing each listing, to confirm the tree (3) and
    learn the real path tokens. Stops at the first level whose listing doesn't contain the next
    token, and reports where — a wrong guess teaches us the correct token."""
    print("\n=== (3) Directory tree ===")
    print("Root listing:")
    for line in list_dir(ftp, "/")[:40]:
        print(f"  {line}")

    path = ""
    for token in CANDIDATE_WALK:
        listing = list_dir(ftp, path or "/")
        names = {line.split()[-1] for line in listing if line.split()}
        if token not in names:
            print(f"\n  Token {token!r} not found under {path or '/'!r}.")
            print(f"  What's actually there: {sorted(names)[:30]}")
            print("  → correct CANDIDATE_WALK from this listing and re-run.")
            return
        path = f"{path}/{token}"
        print(f"\n  {path}/  contains:")
        for line in list_dir(ftp, path)[:20]:
            print(f"    {line}")
    print(f"\n  Full candidate path resolved: {path}/")


def retrieve(ftp: ftplib.FTP, remote_path: str) -> bytes:
    """RETR one file into memory (question via a real grid transfer). No retry on failure."""
    _pace()
    buffer = io.BytesIO()
    ftp.retrbinary(f"RETR {remote_path}", buffer.write)
    return buffer.getvalue()


def inspect_grid(remote_path: str, content: bytes) -> None:
    """Confirm an FTP-fetched grid is the same COG package the HTTP service delivers."""
    filename = remote_path.rsplit("/", 1)[-1]
    print(f"\n=== Grid fetched over FTP: {filename} ({len(content):,} bytes) ===")
    buffer = io.BytesIO(content)
    if not zipfile.is_zipfile(buffer):
        print("  NOT a zip archive. First 300 bytes:")
        print(f"  {content[:300]!r}")
        return
    with zipfile.ZipFile(buffer) as zf:
        print("  Package contents (should match the §0 seven-file table):")
        for name in zf.namelist():
            print(f"    {name}  ({zf.getinfo(name).file_size:,} bytes)")


def longevity_check(ftp: ftplib.FTP) -> None:
    """Question (4): issue LONGEVITY_OPS sequential RETRs on the SAME control connection and report
    whether it stays alive. Each op RETRs the tiny readme (a fresh passive data connection every
    time); every LONGEVITY_GRID_EVERY ops it RETRs a full 3 MB grid too. If the library reuses one
    connection for a whole year of grids, this is the assumption underneath that."""
    print(f"\n=== (4) Connection longevity: {LONGEVITY_OPS} sequential RETRs on one connection ===")
    grid_pulls = 0
    for i in range(LONGEVITY_OPS):
        n = i + 1
        try:
            _pace(LONGEVITY_PACE_SECONDS)
            small = retrieve(ftp, LONGEVITY_SMALL_FILE)
            if len(small) == 0:
                raise ftplib.error_proto(f"empty RETR of {LONGEVITY_SMALL_FILE}")
            if n % LONGEVITY_GRID_EVERY == 0:
                grid = retrieve(ftp, LONGEVITY_GRID)
                grid_pulls += 1
                print(f"  op {n}/{LONGEVITY_OPS}: OK (+ full grid RETR, {len(grid):,} bytes)")
        except ftplib.all_errors as exc:
            print(f"  op {n}/{LONGEVITY_OPS}: FAILED — {type(exc).__name__}: {exc}")
            print("  The server dropped/refused the reused connection; the op count above is it.")
            return
    print(
        f"  Connection survived all {LONGEVITY_OPS} RETRs "
        f"({grid_pulls} full grids among them) — reuse across many RETRs looks viable."
    )


def main() -> None:
    # Force UTF-8 so the section markers and arrows in the output survive a Windows cp1252 console.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    print("PRISM FTP probe — the DECISIVE run is from inside an ACA job (egress firewall test).")
    print(f"Host: {PRISM_FTP_HOST} (anonymous, passive mode)\n")
    try:
        ftp = connect()
    except ftplib.all_errors as exc:
        print(f"\n(1) Reachability/login FAILED — {type(exc).__name__}: {exc}")
        print("Not retrying. From an ACA job this failure IS the answer: FTP egress is blocked.")
        return

    try:
        if len(sys.argv) > 1:
            remote_path = sys.argv[1]
            print(f"\n=== RETR one exact path: {remote_path} ===")
            try:
                inspect_grid(remote_path, retrieve(ftp, remote_path))
            except ftplib.all_errors as exc:
                print(f"  RETR failed — {type(exc).__name__}: {exc} (check path; not retrying).")
        else:
            walk_tree(ftp)
        longevity_check(ftp)
    finally:
        try:
            ftp.quit()
        except ftplib.all_errors:
            ftp.close()

    print("\nDone. Copy the facts into probes/findings.md as a new §5, then fold in requirements.")


if __name__ == "__main__":
    main()
