# probes/ — live probes against the PRISM web service

These scripts fetch from the live PRISM web service at `services.nacse.org` to answer
questions the documentation cannot settle: how the service actually behaves, and what its
grids actually contain. They exist to close the open decisions in the requirements doc
(`docs/requirements.md` §9) — the 12Z day boundary, the rate-limit behavior on the wire, the
normals endpoint, and the provisional/stable version threshold.

**A probe is not a test.** The difference decides where a file goes and how it runs:

| | Probes (this directory) | Tests (`tests/`) |
| --- | --- | --- |
| Question | What does PRISM actually do? | Does our code do what we intend? |
| Talks to the live service | Yes | No — synthetic fixtures only |
| Runs in CI | **Never** | Every push |
| Shipped in the sdist/wheel | No | Yes |
| Result that matters | A recorded finding in `findings.md` | Pass or fail |
| Re-run when | We suspect PRISM changed | Every change to our code |

The durable output of a probe is the written finding, not the script. Record what each probe
established in `findings.md`, dated, with the evidence — then fold the resolution back into
`docs/requirements.md` in the same change, per the working agreement in `CLAUDE.md`.

## Hard rules

- **These files never run in CI, and never ship.** They are excluded from the source
  distribution (the sdist include list in `pyproject.toml` names only `src/`, `tests/`, and
  the top-level docs), and pytest is pinned to `tests/` only (`[tool.pytest.ini_options]
  testpaths`). Do not undo either guard.
- **Never name a probe `test_*.py` or `*_test.py`.** Those names get collected by pytest.
  Name every probe `probe_*.py`.
- **Follow the fetch discipline the library itself will follow** (`docs/requirements.md` §6):
  at least 2 seconds between requests, an identifiable `User-Agent`, serial only, and **never
  retry into a rate-limit rejection**. A probe that misbehaves lands a block on the whole
  office IP address, which cuts off PRISM for everyone behind it — not just the probe.

## One "probe" is a library smoke test, not a behavior probe

`probe_getting_started_smoke.py` is here by *location* — it hits the live service, so it belongs in
this directory (never CI, never shipped) — but it answers a different question from the rest. The
others ask *what does PRISM do?* and write a finding; this one asks *does our finished library work
end to end against live PRISM?* and walks the operations in `docs/getting-started.md`, asserting the
results match the data contract. There is no `findings.md` entry — a clean run is the whole result.
It stays deliberately small (a handful of 4km grids over a tiny area) and obeys the same fetch
discipline. Run it by hand after a PRISM format change or a transport edit.

## The rate-limit probe is dangerous — treat it separately

`probe_rate_limit.py` (requirements §9 #2) deliberately triggers PRISM's rate limit to learn
what a rejection looks like on the wire. Triggering the limit is the whole point, and it is
also the behavior that can escalate to an IP block. Before writing or running it:

- Guard it behind an explicit opt-in — an environment variable it checks on startup — so it
  can never run by accident.
- Use **one throwaway grid**, and space the requests out generously.
- Run it deliberately, once, with someone watching — never casually, never in a loop.

Write the safety protocol into this file before the script exists, and keep it here.

## How to run a probe

From the repo root, with the dev environment synced:

```
uv run python probes/probe_day_boundary.py
```

Each probe prints what it observed and writes its finding into `findings.md`. Read the finding
back into `docs/requirements.md` §9 to close the matching TODO.

## One probe graduates into the test suite

The 12Z day-boundary probe (`probe_day_boundary.py`, requirements §9 #1) is the exception to
"a probe is not a test." It establishes the fact once against live station observations; that
fact then becomes `tests/test_day_boundary.py`. What graduates is the **fact** — the day-window
convention the probe discovered — not the data. The test runs against a **synthetic fixture**: a
hand-built hourly temperature series with a known answer, so the correct window makes the daily
max/min land on a calendar date you can verify by construction. It ships in the source
distribution and runs offline in CI, so it must contain **no real PRISM grid** — committing one
here would need the redistribution-terms check the fixtures rule requires (see `CLAUDE.md`), and
that stance is unsettled. The probe and the test are two files with two jobs: the probe finds the
truth against live data it never ships; the test locks the truth in against synthetic data it
does ship.
