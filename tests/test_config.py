"""Sanity checks on the watchlist in config.toml. No network."""

from pathlib import Path

from contractor_watch.config import load_config

CONFIG = Path(__file__).parent.parent / "config.toml"


def test_watchlist_has_21_unique_contractors_with_ciks():
    watchlist = load_config(CONFIG)["watchlist"]
    tickers = [c["ticker"] for c in watchlist]
    ciks = [c["cik"] for c in watchlist]
    assert len(watchlist) == 21
    assert len(set(tickers)) == 21 and len(set(ciks)) == 21
    assert all(isinstance(c, int) and c > 0 for c in ciks)
    assert all(c["name"].strip() for c in watchlist)


def test_watchlist_keeps_tutor_perini_cik():
    watchlist = {c["ticker"]: c for c in load_config(CONFIG)["watchlist"]}
    assert watchlist["TPC"]["cik"] == 77543
