"""Tests for the EDGAR pull. No test touches the network."""

import json
import logging
from pathlib import Path

import pytest

from contractor_watch import edgar

FIXTURES = Path(__file__).parent / "fixtures" / "edgar"


def load_fixture(name):
    return json.loads((FIXTURES / name).read_text())


def make_config(raw_dir, tickers):
    return {
        "edgar": {"min_request_interval_seconds": 0.0, "raw_dir": str(raw_dir)},
        "watchlist": [{"ticker": t, "name": t, "cik": c} for t, c in tickers],
    }


def test_format_cik_pads_to_ten_digits():
    assert edgar.format_cik(77543) == "0000077543"
    assert edgar.format_cik("77543") == "0000077543"


def test_company_facts_url():
    assert edgar.company_facts_url(77543) == (
        "https://data.sec.gov/api/xbrl/companyfacts/CIK0000077543.json"
    )


def test_get_user_agent_raises_when_missing(monkeypatch):
    monkeypatch.delenv("SEC_USER_AGENT", raising=False)
    with pytest.raises(RuntimeError, match="SEC_USER_AGENT"):
        edgar.get_user_agent()


def test_get_user_agent_reads_env(monkeypatch):
    monkeypatch.setenv("SEC_USER_AGENT", "Test User test@example.com")
    assert edgar.get_user_agent() == "Test User test@example.com"


def test_lookup_cik_finds_ticker():
    tickers = load_fixture("company_tickers_small.json")
    assert edgar.lookup_cik("exb", tickers) == 1234567


def test_lookup_cik_unknown_ticker_raises():
    tickers = load_fixture("company_tickers_small.json")
    with pytest.raises(KeyError):
        edgar.lookup_cik("NOPE", tickers)


def test_throttle_sleeps_for_remaining_interval():
    now = [100.0]
    slept = []

    def fake_sleep(seconds):
        slept.append(seconds)
        now[0] += seconds

    throttle = edgar.Throttle(0.15, clock=lambda: now[0], sleep=fake_sleep)
    throttle.wait()  # first call never sleeps
    now[0] += 0.05
    throttle.wait()
    assert slept == [pytest.approx(0.10)]


def test_raw_path_names_file_by_ticker_and_cik(tmp_path):
    assert edgar.raw_path(tmp_path, "tpc", 77543) == tmp_path / "TPC_CIK0000077543.json"


def test_pull_watchlist_saves_fixture_and_sends_user_agent(tmp_path):
    facts = load_fixture("companyfacts_small.json")
    calls = []

    def fake_fetch(url, user_agent):
        calls.append((url, user_agent))
        return facts

    config = make_config(tmp_path, [("EXB", 1234567)])
    results = edgar.pull_watchlist(config, "Test User test@example.com", fetch=fake_fetch)

    assert results == {"saved": ["EXB"], "failed": []}
    assert calls == [(edgar.company_facts_url(1234567), "Test User test@example.com")]
    saved = json.loads((tmp_path / "EXB_CIK0001234567.json").read_text())
    assert saved == facts


def test_pull_watchlist_logs_data_issue_and_continues(tmp_path, caplog):
    facts = load_fixture("companyfacts_small.json")

    def fake_fetch(url, user_agent):
        if "0007654321" in url:
            raise OSError("HTTP 404")
        return facts

    config = make_config(tmp_path, [("SMPL", 7654321), ("EXB", 1234567)])
    with caplog.at_level(logging.WARNING):
        results = edgar.pull_watchlist(config, "Test User test@example.com", fetch=fake_fetch)

    assert results == {"saved": ["EXB"], "failed": ["SMPL"]}
    assert "data issue" in caplog.text and "SMPL" in caplog.text
    assert (tmp_path / "EXB_CIK0001234567.json").exists()
    assert not (tmp_path / "SMPL_CIK0007654321.json").exists()
