# Plan: Pull EDGAR financials into data/raw (issue #2)

## Context
Issue #2 is the first stage of the pipeline. It fetches XBRL company facts from the SEC EDGAR API for each company on the watchlist and saves the raw JSON to `data/raw/`. It starts with Tutor Perini, but the code takes a list, so adding the full watchlist only needs a config change. The repo has no code yet beyond the `uv init` stub, so there's nothing to reuse.

Decisions already made:
- HTTP uses the standard library (`urllib.request`), so no new package.
- The User-Agent comes from an environment variable, `SEC_USER_AGENT`, so no email is committed to the public repo.

PR #1 is merged. Work happens on the `issue-2-edgar-pull` branch, which was created from `main`. On approval:
1. Save this plan to `docs/specs/edgar-pull.md`, which AGENTS.md requires before any code is written.
2. Build the module, config and tests described below.
3. Run the verification steps.

## 1. Finding Tutor Perini's CIK
- The SEC publishes a ticker-to-CIK map at `https://www.sec.gov/files/company_tickers.json`. It's keyed by row number, and each row has `cik_str`, `ticker` and `title`.
- The function `lookup_cik(ticker, tickers_json)` finds the row for a ticker (Tutor Perini trades as `TPC`).
- The CIK is **pinned in the config** once it has been looked up. The pipeline then doesn't depend on the ticker file at run time, and a ticker change can't silently point the pipeline at a different company. The lookup stays as a helper for adding companies.
- The expected CIK is 77543 (filed under "Perini Corp"). I'll confirm it against `company_tickers.json` during implementation before pinning it.
- `format_cik(cik)` zero-pads to 10 digits, so `77543` becomes `0000077543`.

## 2. Calling the company facts API
- Endpoint: `https://data.sec.gov/api/xbrl/companyfacts/CIK{10-digit CIK}.json`
- Every request sends `User-Agent: <SEC_USER_AGENT>`, `Accept-Encoding: gzip` (the response is decompressed when needed) and `Host` as `urllib` sets it.
- If `SEC_USER_AGENT` is missing or empty, the code stops with a clear error before any request is made.
- **Rate limit:** a small throttle enforces a minimum gap between requests. The gap comes from config and defaults to 0.15 s, which is about 6–7 requests per second and safely under the SEC's limit of 10.
- **Errors:** an HTTP error such as 404 or 429, or a network error, for one company is logged as a data issue naming the ticker and CIK. The loop then moves on to the next company. Nothing is dropped silently, and the run ends with a count of successes and failures.

## 3. Module and config layout

**`config.toml`** (repo root; the single settings file per AGENTS.md, read with the standard library's `tomllib`):
```toml
[edgar]
min_request_interval_seconds = 0.15
raw_dir = "data/raw/edgar"

[[watchlist]]
ticker = "TPC"
name = "Tutor Perini"
cik = 77543
```
Later issues add their own sections to this file, for example `[thresholds]` for #5.

**`src/contractor_watch/config.py`**
- `load_config(path="config.toml") -> dict`: reads and returns the TOML.

**`src/contractor_watch/edgar.py`**, with small functions that each have one job and a short docstring:
- `get_user_agent() -> str`: reads `SEC_USER_AGENT` and raises if it's missing.
- `format_cik(cik) -> str`
- `company_facts_url(cik) -> str`
- `lookup_cik(ticker, tickers_json) -> int`
- `Throttle(min_interval, clock, sleep)`: `wait()` sleeps just long enough. The clock and sleep are injectable so tests run instantly.
- `fetch_json(url, user_agent) -> dict`: the only function that touches the network.
- `raw_path(raw_dir, ticker, cik) -> Path`: returns, for example, `data/raw/edgar/TPC_CIK0000077543.json`.
- `save_raw(data, path)`: writes the response as-is, with no reshaping, and creates parent directories.
- `pull_watchlist(config, user_agent, fetch=fetch_json) -> results`: loops over the watchlist, throttles, fetches, saves and logs. `fetch` is injected so tests never hit the network.
- `main()` plus `if __name__ == "__main__"`, so `uv run python -m contractor_watch.edgar` works.

Logging uses the standard `logging` module. Data issues are logged at WARNING with a consistent `data issue:` prefix.

## 4. Testing with a fixture
- `tests/fixtures/edgar/companyfacts_small.json`: a **synthetic** file of a few KB in the real companyfacts shape (`cik`, `entityName`, `facts.us-gaap.AssetsCurrent.units.USD[...]` with `end`, `val`, `form`, `fy`, `fp`, `filed`). The values are made up, as AGENTS.md requires.
- `tests/fixtures/edgar/company_tickers_small.json`: a few synthetic rows in the ticker-file shape.
- `tests/test_edgar.py`:
  - `format_cik(77543) == "0000077543"` and the URL is built correctly.
  - `get_user_agent` raises when the env var is unset (using `monkeypatch`).
  - `lookup_cik` finds a ticker in the fixture and raises on an unknown ticker.
  - `Throttle` sleeps for the remaining interval, using a fake clock and sleep.
  - `pull_watchlist` with a fake `fetch` that returns the fixture:
    - writes one file per company into `tmp_path`, and its contents equal the fixture;
    - passes the User-Agent to `fetch`;
    - when a fake fetch raises for one company, logs a data issue (checked with `caplog`) and still saves the others.
- No test hits the network.

## Files
- New: `config.toml`, `src/contractor_watch/config.py`, `src/contractor_watch/edgar.py`, `tests/test_edgar.py`, `tests/fixtures/edgar/*.json`, `docs/specs/edgar-pull.md`

## Verification
1. `uv run pytest`: all tests pass offline.
2. `SEC_USER_AGENT="Name email@example.com" uv run python -m contractor_watch.edgar` saves `data/raw/edgar/TPC_CIK0000077543.json`. Check that `entityName` is Tutor Perini and that `AssetsCurrent` includes **4,680,655,000** for the latest 10-Q. XBRL reports raw dollars, and this matches the 4,680,655 (in thousands) in `docs/baseline.md`.
3. `git status` shows nothing under `data/raw/edgar/` other than `.gitkeep`.
4. Running without `SEC_USER_AGENT` fails fast with a clear message.
