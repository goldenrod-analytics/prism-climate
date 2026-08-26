# Contributing

Thanks for your interest. A few things to know before opening a pull request.

## Support posture

This package is maintained as time permits. Issues are triaged but not guaranteed a response on
any timeline; pull requests are welcome but review may be slow; there is no service-level
agreement. We would rather state that plainly than imply otherwise.

## Developer Certificate of Origin (DCO)

Every commit must be signed off, certifying you have the right to submit it under the project's
Apache-2.0 license. Add the sign-off with `-s`:

    git commit -s -m "your message"

That appends a `Signed-off-by: Your Name <your@email>` line to the commit. See
<https://developercertificate.org> for the certificate you are agreeing to. Without it, a future
relicensing would require tracking down every contributor for permission.

## Before you open a PR

- **Discuss the test list first** (see `CLAUDE.md`). Tests are the executable specification here,
  and it is far cheaper to redirect a list of intended cases than a finished file.
- Run `pre-commit install` once, so lint, formatting, and secret scanning run on every commit.
- Run the checks locally before pushing:

      uv run ruff check .
      uv run ruff format --check .
      uv run mypy src
      uv run pytest

## Reporting a bug

Please include a minimal reproducible example and your environment (operating system, Python
version, package version). See the issue template.
