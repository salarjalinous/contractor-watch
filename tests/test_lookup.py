"""Tests for the ticker lookup. No test touches the network."""

import json
import logging
from pathlib import Path

from contractor_watch import edgar, lookup

FIXTURES = Path(__file__).parent / "fixtures" / "edgar"
UA = "Test User test@example.com"


def load_tickers():
    return json.loads((FIXTURES / "company_tickers_small.json").read_text())


def test_resolve_tickers_case_insensitive_in_input_order():
    rows = lookup.resolve_tickers(["smpl", "EXB"], load_tickers())
    assert rows == [
        {"ticker": "SMPL", "cik": 7654321, "name": "Sample Construction Co"},
        {"ticker": "EXB", "cik": 1234567, "name": "Example Builders Inc"},
    ]


def test_unresolved_ticker_is_kept_and_logged(caplog):
    with caplog.at_level(logging.WARNING):
        rows = lookup.resolve_tickers(["EXB", "nope"], load_tickers())
    assert rows[1] == {"ticker": "NOPE", "cik": None, "name": None}
    assert "data issue" in caplog.text and "NOPE" in caplog.text


def test_format_rows_flags_unresolved_and_summarises():
    rows = lookup.resolve_tickers(["EXB", "NOPE"], load_tickers())
    lines = lookup.format_rows(rows)
    assert lines[0].split() == ["TICKER", "CIK", "NAME"]
    assert lines[1].split(maxsplit=2) == ["EXB", "0001234567", "Example Builders Inc"]
    assert lines[2].startswith("NOPE") and "NOT FOUND" in lines[2]
    assert lines[-1].strip() == "1 of 2 unresolved: NOPE"


def test_format_rows_all_resolved():
    rows = lookup.resolve_tickers(["EXB", "SMPL"], load_tickers())
    assert lookup.format_rows(rows)[-1].strip() == "All 2 tickers resolved."


def test_lookup_fetches_ticker_file_with_user_agent_and_throttles():
    calls, waits = [], []

    def fake_fetch(url, user_agent):
        calls.append((url, user_agent))
        return load_tickers()

    class FakeThrottle:
        def wait(self):
            waits.append(True)

    rows = lookup.lookup(["EXB"], UA, 0.0, fetch=fake_fetch, throttle=FakeThrottle())
    assert calls == [(edgar.TICKERS_URL, UA)]
    assert waits == [True]
    assert rows[0]["cik"] == 1234567


def test_main_exit_codes(monkeypatch, capsys):
    monkeypatch.setenv("SEC_USER_AGENT", UA)
    fake_fetch = lambda url, ua: load_tickers()  # noqa: E731

    assert lookup.main(["EXB"], fetch=fake_fetch) == 0
    assert lookup.main(["EXB", "NOPE"], fetch=fake_fetch) == 1
    assert "NOT FOUND" in capsys.readouterr().out
    assert lookup.main([]) == 2
