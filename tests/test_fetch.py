"""File transport and metadata (design.md §2 `_fetch`).

The only networked module. Tests swap the real FTP and HTTPS calls for offline stand-ins that
return prepared responses, so nothing here touches the live service. One FTP control connection
serves many RETRs; the mirror fallback fetches the same file when FTP is unavailable; transient
failures back off and retry while a 550/404 is terminal.
"""

from __future__ import annotations

import ftplib

import pytest

from prism_climate._errors import GridUnavailable, PermanentError, TransientError
from prism_climate._fetch import (
    FtpTransport,
    fetch_metadata,
    fetch_mirror,
    parse_release_records,
)


class FakeFTP:
    """A stand-in for ftplib.FTP. Records connect/login/quit and serves prepared file bytes."""

    def __init__(self, files: dict[str, bytes], *, fail_times: int = 0) -> None:
        self.files = files
        self.fail_times = fail_times
        self.login_calls = 0
        self.retr_calls = 0
        self.quit_calls = 0

    def login(self, user: str = "", passwd: str = "") -> None:
        self.login_calls += 1
        self.user, self.passwd = user, passwd

    def set_pasv(self, val: bool) -> None:
        self.pasv = val

    def retrbinary(self, cmd: str, callback) -> None:
        self.retr_calls += 1
        path = cmd.removeprefix("RETR ")
        if self.retr_calls <= self.fail_times:
            raise TimeoutError("connection reset")
        if path not in self.files:
            raise ftplib.error_perm("550 No such file or directory")
        callback(self.files[path])

    def quit(self) -> None:
        self.quit_calls += 1


def _transport(fake: FakeFTP) -> FtpTransport:
    return FtpTransport(
        connection_factory=lambda: fake, min_interval=0.0, sleep=lambda _s: None, retries=3
    )


def test_one_control_connection_serves_many_retrs() -> None:
    fake = FakeFTP({"/a.zip": b"AAAA", "/b.zip": b"BBBB", "/c.zip": b"CCCC"})
    with _transport(fake) as ftp:
        r1 = ftp.retr("ftp://prism.oregonstate.edu/a.zip")
        r2 = ftp.retr("ftp://prism.oregonstate.edu/b.zip")
        ftp.retr("ftp://prism.oregonstate.edu/c.zip")
    assert fake.login_calls == 1  # one control connection, reused
    assert fake.retr_calls == 3
    assert fake.quit_calls == 1
    assert r1.content == b"AAAA"
    assert r2.filename == "b.zip"
    assert r1.source == "ftp"


def test_ftp_uses_role_address_as_password() -> None:
    fake = FakeFTP({"/a.zip": b"AAAA"})
    with FtpTransport(
        connection_factory=lambda: fake,
        min_interval=0.0,
        sleep=lambda _s: None,
        password="prism-climate@example.org",
    ) as ftp:
        ftp.retr("ftp://prism.oregonstate.edu/a.zip")
    assert fake.user == "anonymous"
    assert fake.passwd == "prism-climate@example.org"


def test_ftp_550_is_grid_unavailable() -> None:
    fake = FakeFTP({})  # nothing present → 550
    with _transport(fake) as ftp:
        with pytest.raises(GridUnavailable):
            ftp.retr("ftp://prism.oregonstate.edu/missing.zip")


def test_ftp_transient_error_retried_then_succeeds() -> None:
    fake = FakeFTP({"/a.zip": b"AAAA"}, fail_times=2)  # two timeouts, then success
    with _transport(fake) as ftp:
        result = ftp.retr("ftp://prism.oregonstate.edu/a.zip")
    assert result.content == b"AAAA"
    assert fake.retr_calls == 3  # two failures + one success


def test_ftp_transient_error_gives_up_after_retries() -> None:
    fake = FakeFTP({"/a.zip": b"AAAA"}, fail_times=99)
    with _transport(fake) as ftp:
        with pytest.raises(TransientError):
            ftp.retr("ftp://prism.oregonstate.edu/a.zip")


# --- HTTPS mirror + metadata ----------------------------------------------------------------


class FakeResponse:
    def __init__(self, status_code: int, *, content: bytes = b"", text: str = "") -> None:
        self.status_code = status_code
        self.content = content
        self.text = text


class FakeSession:
    def __init__(self, responses: list[FakeResponse]) -> None:
        self.responses = responses
        self.calls: list[tuple[str, dict]] = []

    def get(self, url: str, **kwargs):
        self.calls.append((url, kwargs))
        resp = self.responses[min(len(self.calls) - 1, len(self.responses) - 1)]
        if isinstance(resp, Exception):
            raise resp
        return resp


def test_fetch_mirror_success() -> None:
    session = FakeSession([FakeResponse(200, content=b"ZIPDATA")])
    result = fetch_mirror(
        "https://data.prism.oregonstate.edu/x/prism_tmin_us_30s_20250501.zip",
        session=session,
        sleep=lambda _s: None,
    )
    assert result.content == b"ZIPDATA"
    assert result.filename == "prism_tmin_us_30s_20250501.zip"
    assert result.source == "mirror"
    # the client identifies itself.
    assert "User-Agent" in session.calls[0][1]["headers"]


def test_fetch_mirror_404_is_grid_unavailable() -> None:
    session = FakeSession([FakeResponse(404)])
    with pytest.raises(GridUnavailable):
        fetch_mirror(
            "https://data.prism.oregonstate.edu/x/missing.zip",
            session=session,
            sleep=lambda _s: None,
        )


def test_fetch_mirror_403_is_permanent() -> None:
    # a non-404 4xx will not change on retry, so it must be permanent, not "retry-worthy".
    session = FakeSession([FakeResponse(403)])
    with pytest.raises(PermanentError):
        fetch_mirror(
            "https://data.prism.oregonstate.edu/x/a.zip", session=session, sleep=lambda _s: None
        )
    assert len(session.calls) == 1  # not retried


def test_fetch_mirror_5xx_retries_then_raises_transient() -> None:
    session = FakeSession([FakeResponse(503), FakeResponse(503), FakeResponse(503)])
    with pytest.raises(TransientError):
        fetch_mirror(
            "https://data.prism.oregonstate.edu/x/a.zip",
            session=session,
            sleep=lambda _s: None,
            retries=3,
        )
    assert len(session.calls) == 3  # it retried, it did not give up on the first 503


def test_fetch_metadata_returns_text() -> None:
    body = "2020-06-15 2024-12-17 tmax 8 https://x/us/4km/tmax/20200615"
    session = FakeSession([FakeResponse(200, text=body)])
    assert (
        fetch_metadata("https://services.nacse.org/...", session=session, sleep=lambda _s: None)
        == body
    )


# --- releaseDate parsing --------------------------------------------------------------------


def test_parse_release_records_space_delimited() -> None:
    body = (
        "2025-05-01 2025-05-03 tmax 8 https://x/us/800m/tmax/20250501\n"
        "2025-05-02 2025-05-04 tmax 7 https://x/us/800m/tmax/20250502\n"
    )
    records = parse_release_records(body)
    assert len(records) == 2
    assert records[0].data_date == "2025-05-01"
    assert records[0].release_date == "2025-05-03"
    assert records[0].grid_count == 8
    assert records[1].grid_count == 7


def test_parse_release_records_json_positional_array() -> None:
    body = (
        '[["2025-05-01","2025-05-03","tmax","8","https://x"],'
        '["2025-05-02","2025-05-04","tmax","7","https://x"]]'
    )
    records = parse_release_records(body, as_json=True)
    assert len(records) == 2
    assert records[0].data_date == "2025-05-01"
    assert records[0].grid_count == 8


# --- an absent file is retried before it is believed -------------------------------------------
#
# "The server said the file is not there" used to be terminal on the first answer. It is not a
# claim about PRISM's record any more — that has no gaps (findings §7) — so what it usually means
# is a race: the metadata service and the file tree briefly disagreeing, a lagging mirror copy, or
# a file withdrawn mid-reprocess. All of those clear in seconds, and none of them were being
# given a second chance.


def test_an_ftp_550_is_retried_before_giving_up() -> None:
    class AlwaysAbsent:
        def __init__(self) -> None:
            self.attempts = 0

        def login(self, **kwargs: object) -> None: ...
        def set_pasv(self, on: bool) -> None: ...
        def quit(self) -> None: ...

        def retrbinary(self, cmd: str, callback) -> None:
            self.attempts += 1
            raise ftplib.error_perm("550 No such file")

    ftp = AlwaysAbsent()
    slept: list[float] = []
    with FtpTransport(
        connection_factory=lambda: ftp, min_interval=0, sleep=slept.append, retries=3
    ) as transport:
        with pytest.raises(GridUnavailable):
            transport.retr("/time_series/us/an/800m/tmin/daily/2025/x.zip")

    assert ftp.attempts == 3, f"gave up after {ftp.attempts} attempt(s)"
    assert slept, "retried without backing off"


def test_an_ftp_550_that_clears_succeeds() -> None:
    """The case the retry exists for: the file appears on the second ask."""

    class AbsentOnce:
        def __init__(self) -> None:
            self.attempts = 0

        def login(self, **kwargs: object) -> None: ...
        def set_pasv(self, on: bool) -> None: ...
        def quit(self) -> None: ...

        def retrbinary(self, cmd: str, callback) -> None:
            self.attempts += 1
            if self.attempts == 1:
                raise ftplib.error_perm("550 No such file")
            callback(b"grid-bytes")

    ftp = AbsentOnce()
    with FtpTransport(
        connection_factory=lambda: ftp, min_interval=0, sleep=lambda _s: None
    ) as transport:
        got = transport.retr("/time_series/us/an/800m/tmin/daily/2025/x.zip")

    assert got.content == b"grid-bytes"


def test_a_404_is_retried_before_giving_up() -> None:
    calls: list[str] = []

    class Absent:
        def get(self, url: str, **kwargs: object):
            calls.append(url)
            return FakeResponse(404)

    slept: list[float] = []
    with pytest.raises(GridUnavailable):
        fetch_mirror("https://x/y.zip", session=Absent(), retries=3, sleep=slept.append)

    assert len(calls) == 3
    assert slept


def test_a_404_that_clears_succeeds() -> None:
    class AbsentOnce:
        def __init__(self) -> None:
            self.calls = 0

        def get(self, url: str, **kwargs: object):
            self.calls += 1
            return (
                FakeResponse(404) if self.calls == 1 else FakeResponse(200, content=b"grid-bytes")
            )

    got = fetch_mirror("https://x/y.zip", session=AbsentOnce(), sleep=lambda _s: None)

    assert got.content == b"grid-bytes"


def test_an_absence_is_not_believed_until_both_copies_are_asked() -> None:
    """FTP and the HTTPS mirror are two copies of one tree, and they can disagree
    while either is mid-update. A `550` used to end the attempt outright, so the
    second copy was never consulted — which is exactly the case a lagging mirror
    was worried about, pointed the other way."""
    import prism_climate as pc

    class AbsentOnFtp:
        def login(self, **kwargs: object) -> None: ...
        def set_pasv(self, on: bool) -> None: ...
        def quit(self) -> None: ...

        def retrbinary(self, cmd: str, callback) -> None:
            raise ftplib.error_perm("550 No such file")

    class MirrorHasIt:
        def __init__(self) -> None:
            self.calls = 0

        def get(self, url: str, **kwargs: object):
            self.calls += 1
            return FakeResponse(200, content=b"grid-bytes")

    session = MirrorHasIt()
    fetcher = pc._LiveFetcher(
        ftp_factory=lambda: AbsentOnFtp(),
        session=session,
        min_interval=0,
        sleep=lambda _s: None,
    )
    got = fetcher.grid(ftp_url="/x/y.zip", mirror_url="https://x/y.zip")

    assert got.content == b"grid-bytes"
    assert session.calls == 1
