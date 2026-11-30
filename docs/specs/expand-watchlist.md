# Plan: Expand watchlist to 21 contractors (issue #8)

## Context
The watchlist in `config.toml` has only Tutor Perini. Before we pin CIKs for 21 contractors, we need a quick way to resolve tickers against SEC's `company_tickers.json` and check the results by hand. The design in `docs/specs/edgar-pull.md` still holds: CIKs are pinned in config, and the lookup is only a helper for adding companies.

## Step 1: `contractor_watch.lookup` (this change)
`uv run python -m contractor_watch.lookup TPC GVA STRL ...`

- Reuses `edgar.get_user_agent`, `edgar.Throttle`, `edgar.fetch_json`, `edgar.TICKERS_URL` and `edgar.format_cik`. Nothing new touches the network.
- Makes one request (the ticker file). It still goes through `Throttle` with `min_request_interval_seconds` from config, so the rate limit stays in one place if more requests are added later.
- `resolve_tickers(tickers, tickers_json) -> list[dict]` returns a row for every ticker passed in, in the same order: `ticker`, `cik` and `name`, with `cik`/`name` set to `None` when the ticker doesn't resolve. Matching ignores case.
- `format_rows(rows) -> list[str]` returns aligned lines. A ticker that doesn't resolve shows `NOT FOUND` in the CIK column, and a closing summary line counts and names the unresolved tickers.
- Each unresolved ticker is also logged as a `data issue:` warning, so nothing drops out silently.
- Exit code is 1 if any ticker fails to resolve and 0 otherwise. Running with no arguments prints usage and exits with 2.

## Step 2: pin the watchlist (follow-up on this branch)
The user runs the lookup, checks each name, and the confirmed CIKs go into `[[watchlist]]` entries in `config.toml`.

## Tests (`tests/test_lookup.py`, offline)
They use `tests/fixtures/edgar/company_tickers_small.json`:
- Tickers resolve to the fixture CIKs and names, ignoring case, in input order.
- An unknown ticker comes back with `cik=None` and is flagged in the formatted output and the summary.
- `lookup` with a fake fetch passes the User-Agent and the `TICKERS_URL`, and calls the throttle.
- `main` returns 1 when a ticker doesn't resolve and 2 with no arguments.
