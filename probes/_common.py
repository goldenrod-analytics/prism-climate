"""Shared helpers for the live PRISM probes.

These enforce the fetch-safety protocol from docs/requirements.md §6 so no probe can trip
PRISM's rate limits or land an IP block: an identifiable User-Agent, at least two seconds
between requests, serial requests only, and no retrying into a rejection. Every probe fetches
through `fetch()` here rather than calling `requests` directly.

Nothing in this directory ships with the package or runs in CI (see probes/README.md).
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass

import requests

# The time-series data endpoint: one grid per request (docs/requirements.md §2).
PRISM_DATA_BASE = "https://services.nacse.org/prism/data/get"

# Normals are NOT on the web service (verified 2026-08-27, probes/findings.md §3 — the old
# /data/public/normals path was retired in the Oct 2025 migration, and the current web-service PDF
# says normals are FTP/website only). They are served over anonymous FTP at prism.oregonstate.edu,
# mirrored over HTTPS at data.prism.oregonstate.edu, under:
#   /normals/<region>/<res>/<variable>/<timestep>/
#     prism_<var>_<region>_<resToken>_<period>_avg_30y.zip
# where <period> uses 2020 as a placeholder year: daily 2020MMDD, monthly 2020MM, annual 2020 (the
# annual file lives in the monthly/ directory). This static mirror has no twice-per-day web-service
# rate limit, but we still pace and identify ourselves.
PRISM_NORMALS_HTTPS_BASE = "https://data.prism.oregonstate.edu"

# The resolution token as it appears in a PRISM *filename* (differs from the path token, §2).
_RES_FILENAME_TOKEN = {"4km": "25m", "800m": "30s", "400m": "15s"}

# Identify the client. Being recognizable is an asset if PRISM looks at who is fetching
# (docs/requirements.md §6). The URL is the contact point on purpose — no personal address in a
# header sent to a third-party service.
USER_AGENT = "prism-climate-probe/0.0 (+https://github.com/goldenrod-analytics/prism-climate)"

# The floor PRISM's own sample script uses. Configurable up, never down (docs/requirements.md §6).
MIN_INTERVAL_SECONDS = 2.0

_last_request_time: float | None = None


class ProbeFetchError(RuntimeError):
    """A PRISM request did not return 200.

    We do NOT retry, because retrying into a rate-limit rejection is what escalates to an IP
    block (docs/requirements.md §6). A non-200 surfaces here, unretried, carrying the status and
    the start of the body so a human can classify it.
    """


class RateLimitRejection(ProbeFetchError):
    """PRISM refused a download because that file was already fetched twice today.

    Wire signature observed by the probes on 2026-08-27 (findings.md §2): the refusal comes back
    as **HTTP 200** with `Content-Type: application/octet-stream` — indistinguishable by status
    from a real grid. The tell is the `Content-Disposition` filename, which is
    `<gridname>_error_msg_<N>.txt` (a `.txt`, not the `.zip` a grid uses), and the body is a
    plain-text message: "You have tried to download the file ... more than twice in one day
    (Pacific local time)...". So a 200 is NOT proof of success. Retrying risks an IP block, so
    this is non-retryable; `.body` carries the message text.
    """

    def __init__(self, message: str, body: str = "") -> None:
        super().__init__(message)
        self.body = body


def _looks_like_rejection(filename: str) -> bool:
    """A grid download returns a `.zip`; a rate-limit refusal returns `..._error_msg_N.txt`."""
    low = filename.lower()
    return "_error_msg" in low or low.endswith(".txt")


@dataclass
class Fetched:
    content: bytes
    filename: str  # read from the Content-Disposition header, not derived from the URL (§2)
    url: str
    status_code: int


def data_url(element: str, date: str, res: str = "4km", region: str = "us") -> str:
    """Build a time-series data URL. Pure string work, no network (docs/requirements.md §2)."""
    return f"{PRISM_DATA_BASE}/{region}/{res}/{element}/{date}"


def gridcount_url(element: str, date: str, region: str = "us") -> str:
    """Build a gridCount metadata URL. Note the path has NO resolution segment — the update
    number is the same across resolutions (docs/requirements.md §2)."""
    return f"{PRISM_DATA_BASE}/gridCount/{region}/{element}/{date}"


def releasedate_url(
    element: str,
    date: str,
    res: str = "4km",
    region: str = "us",
    *,
    date2: str | None = None,
    as_json: bool = False,
) -> str:
    """Build a releaseDate metadata URL (docs/requirements.md §2).

    Documented form: `…/get/releaseDate/<region>/<res>/<element>/<date>[/<date2>][?json=true]`.
    Unlike gridCount, this one DOES carry a `<res>` segment. A second date makes it a range
    (one call covers a whole season). This is a metadata service, not a grid download, so it does
    not spend the twice-per-file-per-Pacific-day budget. The exact syntax — including the
    single-slash caveat noted in §2 — is what probe_release_date.py verifies live."""
    url = f"{PRISM_DATA_BASE}/releaseDate/{region}/{res}/{element}/{date}"
    if date2 is not None:
        url = f"{url}/{date2}"
    if as_json:
        url = f"{url}?json=true"
    return url


def normals_url(
    element: str, period: str, timestep: str, res: str = "4km", region: str = "us"
) -> str:
    """Build a 30-year-normals download URL on the HTTPS pseudo-FTP mirror (probes/findings.md §3).

    `timestep` is "daily" or "monthly" (the annual normal is the bare-year file inside "monthly").
    `period` uses 2020 as a placeholder year: "20200501" (daily), "202005" (monthly), "2020"
    (annual). Pure string work, no network."""
    res_token = _RES_FILENAME_TOKEN[res]
    filename = f"prism_{element}_{region}_{res_token}_{period}_avg_30y.zip"
    return f"{PRISM_NORMALS_HTTPS_BASE}/normals/{region}/{res}/{element}/{timestep}/{filename}"


def _throttle() -> None:
    """Sleep so consecutive requests are at least MIN_INTERVAL_SECONDS apart."""
    global _last_request_time
    if _last_request_time is not None:
        wait = MIN_INTERVAL_SECONDS - (time.monotonic() - _last_request_time)
        if wait > 0:
            time.sleep(wait)
    _last_request_time = time.monotonic()


def _filename_from_headers(headers: requests.structures.CaseInsensitiveDict) -> str | None:
    """Pull the download filename out of the Content-Disposition header (§2)."""
    disposition = headers.get("Content-Disposition")
    if not disposition:
        return None
    # Prefer the RFC 5987 extended form (filename*=UTF-8''...) if present, else plain filename=.
    extended = re.search(r"filename\*\s*=\s*[^']*''([^;]+)", disposition)
    if extended:
        return requests.utils.unquote(extended.group(1)).strip().strip('"')
    plain = re.search(r'filename\s*=\s*"?([^";]+)"?', disposition)
    if plain:
        return plain.group(1).strip()
    return None


def fetch(url: str, *, timeout: float = 120.0) -> Fetched:
    """GET one URL under the fetch-safety protocol: paced, identified, serial, no retry.

    Raises ProbeFetchError on any non-200 (no retry — see the class docstring). Raises
    RuntimeError if a 200 arrives with no filename in the header, rather than inventing a name.
    """
    _throttle()
    response = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=timeout)
    if response.status_code != 200:
        raise ProbeFetchError(
            f"PRISM returned HTTP {response.status_code} for {url}. Not retrying "
            f"(docs/requirements.md §6). Body starts: {response.text[:200]!r}"
        )
    filename = _filename_from_headers(response.headers)
    if filename is None:
        raise RuntimeError(
            f"200 OK but no filename in Content-Disposition for {url}; "
            f"headers={dict(response.headers)!r}"
        )
    if _looks_like_rejection(filename):
        raise RateLimitRejection(
            f"PRISM refused {url} (HTTP 200, filename={filename!r}). Not retrying — retrying "
            f"risks an IP block. Body: {response.text[:200]!r}",
            body=response.text,
        )
    return Fetched(
        content=response.content,
        filename=filename,
        url=url,
        status_code=response.status_code,
    )


def fetch_static(url: str, *, timeout: float = 120.0) -> Fetched:
    """GET a file from the HTTPS pseudo-FTP mirror (data.prism.oregonstate.edu).

    That mirror is a static file server: the filename is in the URL, not a Content-Disposition
    header, and the twice-per-file-per-Pacific-day web-service rate limit does not apply here. So
    unlike fetch(), this derives the filename from the URL and does not check for a rate-limit
    rejection. It is still paced and identified. Raises ProbeFetchError on any non-200
    (no retry)."""
    _throttle()
    response = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=timeout)
    if response.status_code != 200:
        raise ProbeFetchError(
            f"PRISM mirror returned HTTP {response.status_code} for {url}. Not retrying. "
            f"Body starts: {response.text[:200]!r}"
        )
    return Fetched(
        content=response.content,
        filename=url.rsplit("/", 1)[-1],
        url=url,
        status_code=response.status_code,
    )


def fetch_text(url: str, *, timeout: float = 60.0) -> str:
    """GET a metadata service (gridCount, releaseDate) that returns plain text, under the same
    paced-and-identified discipline as fetch(). These are not grid downloads, so they do not spend
    the twice-per-file-per-24h budget, but we still pace them. Raises ProbeFetchError on non-200."""
    _throttle()
    response = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=timeout)
    if response.status_code != 200:
        raise ProbeFetchError(
            f"PRISM returned HTTP {response.status_code} for {url}. Not retrying. "
            f"Body starts: {response.text[:200]!r}"
        )
    return response.text
