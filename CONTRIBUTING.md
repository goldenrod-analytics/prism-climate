# Contributing

Thanks for your interest. A few things to know before opening a pull request.

## Support posture

This package is maintained as time permits. Issues are triaged but not guaranteed a response on
any timeline; pull requests are welcome but review may be slow; there is no service-level
agreement. We would rather state that plainly than imply otherwise.

## Before you open a PR

- **Discuss the test list first** (the working agreements, `working_agreements.md`). Tests are the
  executable specification here, and it is far cheaper to redirect a list of intended cases than a
  finished file.
- **Pull request titles follow [Conventional Commits](https://www.conventionalcommits.org):**
  `type: description`, such as `fix: refuse a datetime where a date is wanted`. A required check
  refuses any other title. The types are `feat`, `fix`, `docs`, `test`, `refactor`, `perf`,
  `build`, `ci`, `chore` and `revert` (`scripts/check_commit_subject.py`).
- Run `pre-commit install --hook-type pre-commit --hook-type commit-msg` once, so lint, formatting,
  secret scanning and the commit-subject check run on every commit.
- Run the checks locally before pushing:

      uv run ruff check .
      uv run ruff format --check .
      uv run mypy src
      uv run pytest

## Reporting a bug

Please include a minimal reproducible example and your environment (operating system, Python
version, package version). See the issue template.
