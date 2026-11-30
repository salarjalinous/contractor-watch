"""Resolve tickers to SEC CIKs and company names using company_tickers.json.

Usage: uv run python -m contractor_watch.lookup TPC GVA STRL
"""

import logging
import sys
from typing import Callable

from contractor_watch import edgar
from contractor_watch.config import load_config

logger = logging.getLogger(__name__)

NOT_FOUND = "NOT FOUND"


def index_tickers(tickers_json: dict) -> dict[str, dict]:
    """Map each upper-case ticker to its row in company_tickers.json."""
    return {row["ticker"].upper(): row for row in tickers_json.values()}


def resolve_tickers(tickers: list[str], tickers_json: dict) -> list[dict]:
    """Return ticker, CIK and name for each ticker, in input order; None when not found."""
    index = index_tickers(tickers_json)
    rows = []
    for ticker in tickers:
        match = index.get(ticker.upper())
        if match is None:
            logger.warning("data issue: ticker %s not found in SEC ticker list", ticker.upper())
            rows.append({"ticker": ticker.upper(), "cik": None, "name": None})
        else:
            rows.append(
                {"ticker": ticker.upper(), "cik": int(match["cik_str"]), "name": match["title"]}
            )
    return rows


def format_rows(rows: list[dict]) -> list[str]:
    """Format resolved rows as aligned lines, flagging unresolved tickers and summarising them."""
    width = max([len("TICKER")] + [len(r["ticker"]) for r in rows])
    lines = [f"{'TICKER':<{width}}  {'CIK':<10}  NAME"]
    for r in rows:
        if r["cik"] is None:
            lines.append(f"{r['ticker']:<{width}}  {NOT_FOUND:<10}  -")
        else:
            lines.append(f"{r['ticker']:<{width}}  {edgar.format_cik(r['cik'])}  {r['name']}")
    missing = [r["ticker"] for r in rows if r["cik"] is None]
    if missing:
        lines.append(f"\n{len(missing)} of {len(rows)} unresolved: {', '.join(missing)}")
    else:
        lines.append(f"\nAll {len(rows)} tickers resolved.")
    return lines


def lookup(
    tickers: list[str],
    user_agent: str,
    min_interval: float,
    fetch: Callable[[str, str], dict] = edgar.fetch_json,
    throttle: edgar.Throttle | None = None,
) -> list[dict]:
    """Fetch the SEC ticker file (throttled) and resolve the given tickers."""
    throttle = throttle or edgar.Throttle(min_interval)
    throttle.wait()
    tickers_json = fetch(edgar.TICKERS_URL, user_agent)
    return resolve_tickers(tickers, tickers_json)


def main(argv: list[str] | None = None, fetch: Callable[[str, str], dict] = edgar.fetch_json) -> int:
    """Print ticker, CIK and name for each ticker argument; exit 1 if any don't resolve."""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    tickers = sys.argv[1:] if argv is None else argv
    if not tickers:
        print("usage: python -m contractor_watch.lookup TICKER [TICKER ...]", file=sys.stderr)
        return 2
    user_agent = edgar.get_user_agent()
    min_interval = load_config()["edgar"]["min_request_interval_seconds"]
    rows = lookup(tickers, user_agent, min_interval, fetch=fetch)
    print("\n".join(format_rows(rows)))
    return 1 if any(r["cik"] is None for r in rows) else 0


if __name__ == "__main__":
    sys.exit(main())
