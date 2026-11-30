"""Pull XBRL company facts from SEC EDGAR and save the raw JSON to data/raw/."""

import gzip
import json
import logging
import os
import time
import urllib.request
from pathlib import Path
from typing import Callable

from contractor_watch.config import load_config

logger = logging.getLogger(__name__)

COMPANY_FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
USER_AGENT_ENV = "SEC_USER_AGENT"


def get_user_agent() -> str:
    """Return the SEC User-Agent from the environment, or raise if it is missing."""
    value = os.environ.get(USER_AGENT_ENV, "").strip()
    if not value:
        raise RuntimeError(
            f"Set {USER_AGENT_ENV} to your name and email, "
            f'for example: export {USER_AGENT_ENV}="Jane Doe jane@example.com"'
        )
    return value


def format_cik(cik: int | str) -> str:
    """Zero-pad a CIK to the 10 digits EDGAR expects."""
    return str(int(cik)).zfill(10)


def company_facts_url(cik: int | str) -> str:
    """Build the company facts API URL for a CIK."""
    return COMPANY_FACTS_URL.format(cik=format_cik(cik))


def lookup_cik(ticker: str, tickers_json: dict) -> int:
    """Find a ticker's CIK in the SEC company_tickers.json data."""
    wanted = ticker.upper()
    for row in tickers_json.values():
        if row["ticker"].upper() == wanted:
            return int(row["cik_str"])
    raise KeyError(f"Ticker {ticker} not found in SEC ticker list")


class Throttle:
    """Enforce a minimum gap between requests."""

    def __init__(
        self,
        min_interval: float,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.min_interval = min_interval
        self.clock = clock
        self.sleep = sleep
        self.last = None

    def wait(self) -> None:
        """Sleep just long enough to keep the minimum gap since the last call."""
        if self.last is not None:
            remaining = self.min_interval - (self.clock() - self.last)
            if remaining > 0:
                self.sleep(remaining)
        self.last = self.clock()


def fetch_json(url: str, user_agent: str) -> dict:
    """GET a URL with the SEC headers and return the parsed JSON."""
    request = urllib.request.Request(
        url, headers={"User-Agent": user_agent, "Accept-Encoding": "gzip"}
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        body = response.read()
        if response.headers.get("Content-Encoding") == "gzip":
            body = gzip.decompress(body)
    return json.loads(body)


def raw_path(raw_dir: str | Path, ticker: str, cik: int | str) -> Path:
    """Return the file path for a company's raw company facts JSON."""
    return Path(raw_dir) / f"{ticker.upper()}_CIK{format_cik(cik)}.json"


def save_raw(data: dict, path: Path) -> None:
    """Write the raw API response to disk as-is."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as f:
        json.dump(data, f)


def pull_watchlist(
    config: dict,
    user_agent: str,
    fetch: Callable[[str, str], dict] = fetch_json,
    throttle: Throttle | None = None,
) -> dict:
    """Fetch and save company facts for every watchlist company; return saved and failed lists."""
    edgar = config["edgar"]
    throttle = throttle or Throttle(edgar["min_request_interval_seconds"])
    results = {"saved": [], "failed": []}
    for company in config["watchlist"]:
        ticker, cik = company["ticker"], company["cik"]
        throttle.wait()
        try:
            data = fetch(company_facts_url(cik), user_agent)
        except Exception as exc:
            logger.warning(
                "data issue: could not fetch company facts for %s (CIK %s): %s",
                ticker, format_cik(cik), exc,
            )
            results["failed"].append(ticker)
            continue
        path = raw_path(edgar["raw_dir"], ticker, cik)
        save_raw(data, path)
        logger.info("saved %s to %s", ticker, path)
        results["saved"].append(ticker)
    logger.info(
        "EDGAR pull done: %d saved, %d failed",
        len(results["saved"]), len(results["failed"]),
    )
    return results


def main() -> None:
    """Pull company facts for the watchlist in config.toml."""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    user_agent = get_user_agent()
    pull_watchlist(load_config(), user_agent)


if __name__ == "__main__":
    main()
