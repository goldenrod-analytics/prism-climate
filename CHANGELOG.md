# Changelog

All notable changes to prism-climate are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/), and releases follow semantic versioning
with one project-specific rule:

> **Numerical-change policy.** Any change that can alter numerical output — including a change
> to which PRISM grid *vintage* the cache serves — is a **minor** release at minimum, never a
> patch, and gets a dedicated `### Changed numerics` entry stating the magnitude and the
> conditions under which output differs. Pinned regression values are updated in the same commit.

The project stays on `0.x` deliberately: under semantic versioning, `0.x` permits breaking
changes in minor releases, which is the freedom we want until the API has been stress-tested by
a real project. A version number, once uploaded to PyPI, can never be reused — even after deletion.

## [Unreleased]

### Added
- Initial repository skeleton: packaging (`pyproject.toml`), license, CI and publish workflows,
  pre-commit hooks, and contribution scaffolding.
