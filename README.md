# contractor-watch

Monitors public construction contractors using SEC filings and public records. Computes surety-style credit metrics and flags quarter-over-quarter changes in a weekly digest.

## Problem

Between annual reviews, keeping watch on a contractor's financial health is manual: find the latest filing, pull the numbers, recompute ratios, compare to last quarter, and decide whether anything changed. It takes time per account, so it happens less often than it should, and early warning signs get missed.

## What it does

1. Pulls quarterly and annual financials for a watchlist of about 30 publicly traded contractors from SEC EDGAR.
2. Cleans them into one standard table per company per quarter.
3. Computes surety-style metrics: working capital, tangible net worth, debt to equity, current ratio, and revenue and gross margin trends.
4. Flags meaningful changes against thresholds, plus any new 8-K filing.
5. Writes a plain-language weekly digest, one section per flagged company.

## Who it's for

Surety underwriters, credit analysts, and anyone monitoring the financial health of construction contractors.

## Scope

**Version 1:** EDGAR financials, cleaning, metrics, flags, and the weekly digest.

**Version 2:** OSHA, USAspending, and SAM.gov signals; backlog and remaining performance obligation (RPO) extraction from 10-K filings; backlog burn flags; peer benchmarking.

**Out of scope:** private company data, credit scoring, and any bonding or lending decision. The tool surfaces changes for a human to review; it does not decide.

## Data

Public sources only: SEC EDGAR, OSHA enforcement data, USAspending.gov, and SAM.gov. No proprietary, customer, or confidential data.

## Success measure

Time to check one account each quarter, by hand versus with the tool, plus the flags the tool catches that a manual skim would likely miss. The baseline is in `docs/baseline.md`.

## Setup

Requires [uv](https://docs.astral.sh/uv/).

    uv sync
    uv run pytest