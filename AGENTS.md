# AGENTS.md

Shared instructions for every AI agent working in this repo (Claude Code, GitHub Copilot, and others).

## Purpose
contractor-watch monitors publicly traded construction contractors using public data, computes surety-style credit metrics, and flags quarter-over-quarter changes in a weekly digest. See README.md for the full charter.

## Data rules
- Public sources only: SEC EDGAR, OSHA, USAspending.gov, SAM.gov.
- Never add proprietary, customer, or confidential data, even as examples.
- Downloaded data lives in data/ and is not committed. Small synthetic test fixtures go in tests/fixtures/.
- SEC EDGAR requests must send a User-Agent header with a name and email, and stay under 10 requests per second.

## How to run
- Install: `uv sync`
- Run a module: `uv run python -m contractor_watch.<module>`
- Tests: `uv run pytest`
- Add a package: `uv add <package>` (dev tools: `uv add --dev <package>`). Ask before adding any package.

## Workflow
- Never commit to main. Work on a branch named after the issue, for example `issue-4-edgar-pull`.
- One issue per branch, one branch per pull request.
- Before building, read the issue and any spec in docs/specs/.
- Plans are saved to docs/specs/ before code is written.
- Pull request descriptions say what changed, how it was tested, and include "Closes #<issue>".

## Code conventions
- Source code in src/contractor_watch/, tests in tests/.
- Small functions with one job and a short docstring.
- Thresholds and settings live in one config file, never hardcoded in functions.
- Every metric has a test checked against a hand-calculated value.
- Missing or bad data is logged as a data issue, never silently dropped or turned into a flag.
- Current ratio = current assets / current liabilities (not total liabilities).

## Repo layout
- src/contractor_watch/: code
- tests/: tests and small fixtures
- docs/specs/: feature specs and plans
- docs/: baseline, metric definitions, decisions
- data/raw, data/clean, data/curated: pipeline layers (not committed)
