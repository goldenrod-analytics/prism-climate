"""File transport and metadata (design.md §2 `_fetch`).

The only module that makes network calls. Files come over FTP (the primary path), with the HTTPS
mirror as the fallback; the web service is metadata-only. Every rule in the fetch-discipline section
(requirements §6) lives here: pace, identify, stay serial, back off on transient failures, never
retry in a tight loop.

The real FTP connection and HTTPS session are injectable, so the whole module is tested offline
against stand-ins — no call ever reaches the live service in a test.
"""

from __future__ import annotations

import ftplib
import io
import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlsplit

import requests

from ._errors import GridUnavailable, PermanentError, TransientError

#: A descriptive identity, sent as the HTTPS User-Agent and the anonymous-FTP password (§6).
USER_AGENT = (
    "prism-climate (unofficial PRISM client; https://github.com/goldenrod-analytics/prism-climate)"
)
FTP_PASSWORD = "prism-climate@goldenrodanalytics.com"
#: PRISM's own sample script sleeps 2 s between requests; keep that as a sane floor (§6).
DEFAULT_MIN_INTERVAL = 2.0

SleepFn = Callable[[float], None]


@dataclass(frozen=True)
class Fetched:
    """The result of one file transfer: the raw ``.zip`` bytes, the filename, and its source."""

    content: bytes
    filename: str
    source: str  # "ftp" or "mirror"


@dataclass(frozen=True)
class ReleaseRecord:
    """One releaseDate row: data date, release date, element, grid count, and the data URL."""

    data_date: str
    release_date: str
    element: str
    grid_count: int
    data_url: str


class FtpTransport:
    """One anonymous, passive-mode FTP control connection, reused across a run.

    FTP has no bulk/directory download, so a range is a loop of ``retr`` calls over this one
    connection (requirements §2, F2). Each ``retr`` opens a fresh passive data connection for one
    file. Failures back off and retry — including a ``550``, which says the file is not there
    *right now* rather than that PRISM lacks it, and which clears if the tree was mid-update.
    """

    def __init__(
        self,
        host: str = "prism.oregonstate.edu",
        *,
        password: str = FTP_PASSWORD,
        connection_factory: Callable[[], ftplib.FTP] | None = None,
        min_interval: float = DEFAULT_MIN_INTERVAL,
        retries: int = 3,
        sleep: SleepFn = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._host = host
        self._password = password
        self._factory = connection_factory or (lambda: ftplib.FTP(host, timeout=120))
        self._min_interval = min_interval
        self._retries = retries
        self._sleep = sleep
        self._clock = clock
        self._ftp: ftplib.FTP | None = None
        self._last_fetch: float | None = None

    def __enter__(self) -> FtpTransport:
        self._ftp = self._factory()
        self._ftp.login(user="anonymous", passwd=self._password)
        self._ftp.set_pasv(True)
        return self

    def __exit__(self, *exc: object) -> None:
        if self._ftp is not None:
            try:
                self._ftp.quit()
            except Exception:  # noqa: BLE001 — a best-effort close; never mask the real error
                pass
            self._ftp = None

    def retr(self, path: str) -> Fetched:
        """Fetch one file. ``path`` may be a full ``ftp://`` URL or a server path."""
        if self._ftp is None:
            raise RuntimeError("FtpTransport must be used as a context manager")
        server_path = urlsplit(path).path if "://" in path else path
        filename = server_path.rsplit("/", 1)[-1]

        attempt = 0
        while True:
            self._pace()
            buffer = io.BytesIO()
            try:
                self._ftp.retrbinary(f"RETR {server_path}", buffer.write)
                return Fetched(content=buffer.getvalue(), filename=filename, source="ftp")
            except ftplib.error_perm as exc:
                if not str(exc).startswith("550"):
                    raise
                # "Not there" is retried like any other failure. It is no longer a claim about
                # PRISM's record, which has no gaps (findings §7) — usually it means the metadata
                # service and the file tree briefly disagree, or a file is out mid-reprocess. Those
                # clear in seconds. Only after the attempts run out is the absence believed.
                attempt += 1
                if attempt >= self._retries:
                    raise GridUnavailable(
                        f"no file at {server_path} (FTP 550) after {attempt} attempts"
                    ) from exc
                self._sleep(_backoff(attempt))
            except (OSError, ftplib.error_temp, EOFError) as exc:
                attempt += 1
                if attempt >= self._retries:
                    raise TransientError(
                        f"FTP transfer of {server_path} failed after {attempt} attempts"
                    ) from exc
                self._sleep(_backoff(attempt))

    def _pace(self) -> None:
        if self._min_interval <= 0:
            return
        now = self._clock()
        if self._last_fetch is not None:
            wait = self._min_interval - (now - self._last_fetch)
            if wait > 0:
                self._sleep(wait)
        self._last_fetch = self._clock()


def fetch_mirror(
    url: str,
    *,
    timeout: float = 120.0,
    session: requests.Session | None = None,
    retries: int = 3,
    sleep: SleepFn = time.sleep,
    user_agent: str = USER_AGENT,
) -> Fetched:
    """Fetch one file over the HTTPS mirror (the fallback). Same tree, same bytes, no per-file cap.

    Everything is retried with exponential backoff — a ``5xx`` or a timeout as transient, and a
    ``404`` too, since it describes this server at this moment rather than PRISM's record. Only
    once the attempts run out does a ``404`` become ``GridUnavailable``.
    """
    filename = urlsplit(url).path.rsplit("/", 1)[-1]
    resp = _http_get(
        url, timeout=timeout, session=session, retries=retries, sleep=sleep, user_agent=user_agent
    )
    return Fetched(content=resp.content, filename=filename, source="mirror")


def fetch_metadata(
    url: str,
    *,
    timeout: float = 60.0,
    session: requests.Session | None = None,
    retries: int = 3,
    sleep: SleepFn = time.sleep,
    user_agent: str = USER_AGENT,
) -> str:
    """Fetch releaseDate / gridCount text from the web service. Never a file download (§2)."""
    resp = _http_get(
        url, timeout=timeout, session=session, retries=retries, sleep=sleep, user_agent=user_agent
    )
    return resp.text


def parse_release_records(body: str, *, as_json: bool = False) -> list[ReleaseRecord]:
    """Parse a releaseDate response into records.

    The plain body is space-delimited, one record per line, five positional fields
    (``data_date release_date element grid_count data_url``). The JSON form is a positional array,
    not a named-field object (findings §4).
    """
    records: list[ReleaseRecord] = []
    if as_json:
        rows = json.loads(body)
        if rows and isinstance(rows[0], str):  # a single record, not a list of records
            rows = [rows]
        for row in rows:
            records.append(_record_from_fields(row))
    else:
        for line in body.splitlines():
            fields = line.split()
            # a real record has five whitespace-separated fields with an integer grid count;
            # anything else (a refusal body, a stray line) is skipped rather than parsed.
            if len(fields) >= 5 and fields[3].isdigit():
                records.append(_record_from_fields(fields))
    return records


# --- internals ------------------------------------------------------------------------------


def _record_from_fields(fields: list[str]) -> ReleaseRecord:
    return ReleaseRecord(
        data_date=fields[0],
        release_date=fields[1],
        element=fields[2],
        grid_count=int(fields[3]),
        data_url=fields[4],
    )


def _http_get(
    url: str,
    *,
    timeout: float,
    session: requests.Session | None,
    retries: int,
    sleep: SleepFn,
    user_agent: str,
) -> requests.Response:
    sess = session or _shared_session()
    headers = {"User-Agent": user_agent}
    attempt = 0
    while True:
        try:
            resp = sess.get(url, timeout=timeout, headers=headers)
        except (requests.Timeout, requests.ConnectionError) as exc:
            attempt += 1
            if attempt >= retries:
                raise TransientError(f"request to {url} failed after {attempt} attempts") from exc
            sleep(_backoff(attempt))
            continue
        status = resp.status_code
        if status == 404:
            # Retried for the same reason a 550 is: a 404 is a statement about this server at this
            # moment, not about PRISM's record. The mirror in particular can lag the FTP tree.
            attempt += 1
            if attempt >= retries:
                raise GridUnavailable(f"no file at {url} (HTTP 404) after {attempt} attempts")
            sleep(_backoff(attempt))
            continue
        if status >= 500:
            attempt += 1
            if attempt >= retries:
                raise TransientError(f"HTTP {status} from {url} after {attempt} attempts")
            sleep(_backoff(attempt))
            continue
        if status >= 400:
            # a non-404 4xx (403 forbidden, 400 bad request, …) is permanent — retrying the same
            # request will not help, so it must not be labeled retry-worthy.
            raise PermanentError(f"HTTP {status} from {url} (not retryable)")
        return resp


_SESSION: requests.Session | None = None


def _shared_session() -> requests.Session:
    global _SESSION
    if _SESSION is None:
        _SESSION = requests.Session()
    return _SESSION


def _backoff(attempt: int) -> float:
    """Exponential backoff: 1s, 2s, 4s, … Never a tight loop (§6)."""
    return float(2 ** (attempt - 1))
