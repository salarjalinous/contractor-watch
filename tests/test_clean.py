"""Tests for cleaning raw company facts. Synthetic data only; no network.

The Testco fixture (tests/fixtures/clean/companyfacts_testco.json) has a calendar fiscal
year and round numbers; each expected value below is worked out by hand in a comment.
"""

import copy
import csv
import json
import logging
import shutil
from datetime import date
from fractions import Fraction
from pathlib import Path

import pytest

from contractor_watch import clean, edgar
from contractor_watch.config import load_config

CONFIG = Path(__file__).parent.parent / "config.toml"
FIXTURE = Path(__file__).parent / "fixtures" / "clean" / "companyfacts_testco.json"
TESTCO = {"ticker": "TEST", "name": "Testco", "cik": 9999999}


def clean_cfg(**overrides) -> dict:
    """The real [clean] config (tag lists included) with test overrides."""
    cfg = copy.deepcopy(load_config(CONFIG)["clean"])
    cfg.update({"start_date": "2025-01-01", **overrides})
    return cfg


@pytest.fixture(scope="module")
def testco():
    """Clean the Testco fixture once; index rows, lineage and issues by period end."""
    raw = json.loads(FIXTURE.read_text())
    rows, lineage, issues = clean.clean_company(TESTCO, raw, clean_cfg())
    return {
        "rows": {r["period_end"]: r for r in rows},
        "lineage": {(r["period_end"], r["field"]): r for r in lineage},
        "issues": issues,
    }


def issues_for(testco, end, field_name=None, kind=None):
    """Issues for a period, optionally narrowed to a field and issue type."""
    return [
        i for i in testco["issues"]
        if i["period_end"] == end
        and (field_name is None or i["field"] == field_name)
        and (kind is None or i["issue"] == kind)
    ]


# --- Rows, calendar and labels -----------------------------------------------------------


def test_one_row_per_quarter_from_start_date(testco):
    assert list(testco["rows"]) == [
        "2025-03-31", "2025-06-30", "2025-09-30", "2025-12-31", "2026-03-31"
    ]


def test_fiscal_labels_come_from_dates_not_filing_labels(testco):
    # The Q3 2025 10-Q is tagged fy=2026, fp=Q2 on purpose; the period end says FY2025 Q3.
    q3 = testco["rows"]["2025-09-30"]
    assert (q3["fiscal_year"], q3["fiscal_quarter"]) == (2025, 3)
    assert (testco["rows"]["2025-12-31"]["fiscal_quarter"]) == 4
    assert (testco["rows"]["2026-03-31"]["fiscal_year"], testco["rows"]["2026-03-31"]["fiscal_quarter"]) == (2026, 1)


def test_fiscal_year_label_rolls_back_early_january_year_ends():
    assert clean.fiscal_year_label(date(2026, 1, 2), 7) == 2025   # 52/53-week year
    assert clean.fiscal_year_label(date(2026, 1, 31), 7) == 2026  # late-January year end
    assert clean.fiscal_year_label(date(2025, 12, 31), 7) == 2025


# --- Balance sheet -----------------------------------------------------------------------


def test_balance_sheet_values(testco):
    q1 = testco["rows"]["2025-03-31"]
    assert q1["current_assets"] == 1000
    assert q1["current_liabilities"] == 800
    assert q1["total_liabilities"] == 1500
    assert q1["cash"] == 50


def test_restatement_uses_latest_filing_and_is_logged(testco):
    # 2025-09-30 current assets: 1,200 in the 10-Q, 1,250 in the later 10-Q/A; the 8-K is ignored.
    q3 = testco["rows"]["2025-09-30"]
    assert q3["current_assets"] == 1250
    assert q3["restated_fields"] == "current_assets"
    [issue] = issues_for(testco, "2025-09-30", "current_assets", "restated")
    assert "1,200" in issue["detail"] and "1,250" in issue["detail"]
    assert "999,999" not in issue["detail"]


def test_total_equity_prefers_incl_nci(testco):
    assert testco["rows"]["2025-03-31"]["total_equity"] == 520
    assert testco["lineage"][("2025-03-31", "total_equity")]["tag"] == (
        "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"
    )


def test_parent_equity_is_never_replaced_with_total_equity(testco):
    # Both tags present: they stay distinct (470 vs 520).
    q1 = testco["rows"]["2025-03-31"]
    assert (q1["parent_equity"], q1["total_equity"]) == (470, 520)
    # Only the incl.-NCI tag: parent_equity is null and flagged, total_equity is kept.
    q2 = testco["rows"]["2025-06-30"]
    assert q2["parent_equity"] is None
    assert q2["total_equity"] == 540
    assert issues_for(testco, "2025-06-30", "parent_equity", "missing_field")


def test_total_liabilities_derived_when_untagged(testco):
    # 2025-12-31: L&SE 2,400 - total equity 580 - temporary equity 20 = 1,800.
    q4 = testco["rows"]["2025-12-31"]
    assert q4["total_liabilities"] == 1800
    assert testco["lineage"][("2025-12-31", "total_liabilities")]["method"] == "derived_balance"


def test_temporary_equity_tagged_matches_amount_used_in_liabilities(testco):
    q4 = testco["rows"]["2025-12-31"]
    assert q4["temporary_equity"] == 20
    assert q4["total_liabilities"] == 2400 - q4["total_equity"] - q4["temporary_equity"]


def test_temporary_equity_verified_zero_when_balance_ties(testco):
    # 2025-03-31: liabilities 1,500 + equity 520 = L&SE 2,020, so untagged temp equity is 0.
    assert testco["rows"]["2025-03-31"]["temporary_equity"] == 0
    assert testco["lineage"][("2025-03-31", "temporary_equity")]["method"] == "verified_zero"


def test_temporary_equity_null_when_balance_does_not_tie(testco):
    # 2025-06-30: L&SE 2,200 - liabilities 1,600 - equity 540 = 60, so not verified.
    assert testco["rows"]["2025-06-30"]["temporary_equity"] is None
    [issue] = issues_for(testco, "2025-06-30", "temporary_equity", "missing_field")
    assert "60" in issue["detail"]


def test_temporary_equity_not_zeroed_from_derived_liabilities():
    # No Liabilities tag and no temp equity tag: a tie would be circular, so null.
    raw = make_raw({
        "AssetsCurrent": [fact("2025-12-31", 100, "A", "2026-02-20", form="10-K")],
        "LiabilitiesAndStockholdersEquity": [fact("2025-12-31", 300, "A", "2026-02-20", form="10-K")],
        "StockholdersEquity": [fact("2025-12-31", 120, "A", "2026-02-20", form="10-K")],
    })
    rows, _, issues = clean.clean_company(TESTCO, raw, clean_cfg())
    assert rows[0]["total_liabilities"] == 180
    assert rows[0]["temporary_equity"] is None
    [issue] = [i for i in issues if i["field"] == "temporary_equity"]
    assert "Liabilities is not reported" in issue["detail"]


def test_goodwill_and_intangibles(testco):
    q1 = testco["rows"]["2025-03-31"]
    assert (q1["goodwill"], q1["intangibles"]) == (300, 80)
    # 2026-03-31: intangibles = finite 60 + indefinite 15 = 75; goodwill = 380 incl. - 75 = 305.
    q1_26 = testco["rows"]["2026-03-31"]
    assert q1_26["intangibles"] == 75
    assert testco["lineage"][("2026-03-31", "intangibles")]["method"] == "summed"
    assert q1_26["goodwill"] == 305
    assert testco["lineage"][("2026-03-31", "goodwill")]["method"] == "derived_from_incl"


def test_prepaid_fallback_order(testco):
    rows, lineage = testco["rows"], testco["lineage"]
    assert rows["2025-03-31"]["prepaid_and_other_current"] == 40
    assert rows["2025-06-30"]["prepaid_and_other_current"] == 35
    assert lineage[("2025-06-30", "prepaid_and_other_current")]["tag"] == "PrepaidExpenseCurrent"
    assert rows["2025-09-30"]["prepaid_and_other_current"] == 30
    assert lineage[("2025-09-30", "prepaid_and_other_current")]["tag"] == "OtherAssetsCurrent"
    # Both of the first two tags present: the first wins (45, not 25).
    assert rows["2025-12-31"]["prepaid_and_other_current"] == 45


def test_contract_balances_fall_back_to_unqualified_tags(testco):
    rows, lineage = testco["rows"], testco["lineage"]
    assert rows["2025-03-31"]["contract_assets"] == 200
    assert rows["2025-12-31"]["contract_assets"] == 210
    assert lineage[("2025-12-31", "contract_assets")]["method"] == "unqualified_tag"
    assert rows["2026-03-31"]["contract_liabilities"] == 170
    assert lineage[("2026-03-31", "contract_liabilities")]["method"] == "unqualified_tag"


@pytest.mark.parametrize("end, field_name", [
    ("2025-06-30", "parent_equity"),
    ("2025-06-30", "intangibles"),
    ("2025-09-30", "cash"),
    ("2026-03-31", "prepaid_and_other_current"),
])
def test_missing_field_is_null_and_logged_never_zero(testco, end, field_name):
    assert testco["rows"][end][field_name] is None
    assert issues_for(testco, end, field_name, "missing_field")


def test_missing_field_is_logged_as_data_issue(caplog):
    raw = json.loads(FIXTURE.read_text())
    with caplog.at_level(logging.WARNING, logger="contractor_watch.clean"):
        clean.clean_company(TESTCO, raw, clean_cfg())
    assert any(
        "data issue" in m and "2025-09-30 cash missing_field" in m for m in caplog.messages
    )


# --- Revenue and gross profit ------------------------------------------------------------


def test_direct_quarter_chosen_over_ytd(testco):
    # Q3 10-Q has 140 for 3 months and 370 for 9 months.
    assert testco["rows"]["2025-09-30"]["revenue"] == 140
    assert testco["lineage"][("2025-09-30", "revenue")]["method"] == "reported"


def test_q2_from_ytd(testco):
    # Q2 10-Q tags only 6-month revenue: 230 - Q1 100 = 130.
    assert testco["rows"]["2025-06-30"]["revenue"] == 130
    assert testco["lineage"][("2025-06-30", "revenue")]["method"] == "derived_ytd"


def test_q4_from_annual_minus_nine_months(testco):
    # Revenue 520 - 370 = 150; gross profit 156 - 112 = 44.
    q4 = testco["rows"]["2025-12-31"]
    assert (q4["revenue"], q4["gross_profit"]) == (150, 44)
    assert testco["lineage"][("2025-12-31", "revenue")]["method"] == "derived_q4"
    assert "revenue" in q4["derived_fields"].split(";")


def test_tag_switch_is_picked_per_period(testco):
    assert testco["rows"]["2026-03-31"]["revenue"] == 160
    assert testco["lineage"][("2026-03-31", "revenue")]["tag"] == "Revenues"


def test_tag_conflict_logged(testco):
    [issue] = issues_for(testco, "2025-09-30", "revenue", "tag_conflict")
    assert "Revenues=150" in issue["detail"]


def test_gross_profit_derivations(testco):
    rows, lineage = testco["rows"], testco["lineage"]
    assert rows["2025-03-31"]["gross_profit"] == 30
    # Q2: cost excl. D&A 160 YTD - 70 Q1 = 90; gross profit 130 - 90 = 40, flagged.
    assert rows["2025-06-30"]["gross_profit"] == 40
    assert lineage[("2025-06-30", "gross_profit")]["method"] == "derived_excl_da"
    assert issues_for(testco, "2025-06-30", "gross_profit", "derived_excl_da")
    # Q1 2026: revenue 160 - CostOfRevenue 110 = 50.
    assert rows["2026-03-31"]["gross_profit"] == 50
    assert lineage[("2026-03-31", "gross_profit")]["method"] == "derived_cost"


# --- Small inline cases -------------------------------------------------------------------


def fact(end, val, accn, filed, form="10-Q", start=None):
    """A synthetic company facts entry."""
    f = {"end": end, "val": val, "accn": accn, "fy": 2025, "fp": "Q1", "form": form, "filed": filed}
    return {"start": start, **f} if start else f


def make_raw(facts_by_tag: dict) -> dict:
    """Wrap synthetic facts in the companyfacts shape."""
    return {"facts": {"us-gaap": {t: {"units": {"USD": v}} for t, v in facts_by_tag.items()}}}


def year_of_filings(filings: dict) -> list:
    """AssetsCurrent facts that mark each filing's report period (end -> (accn, form, filed))."""
    return [fact(end, 1, accn, filed, form) for end, (accn, form, filed) in filings.items()]


def test_scale_mismatch_logged():
    raw = make_raw({"AssetsCurrent": [
        fact("2025-03-31", 431, "A", "2025-05-01"),
        fact("2025-03-31", 431000, "B", "2025-08-01", form="10-Q/A"),
    ]})
    rows, _, issues = clean.clean_company(TESTCO, raw, clean_cfg())
    assert rows[0]["current_assets"] == 431000
    assert [i["issue"] for i in issues if i["field"] == "current_assets"] == ["scale_mismatch"]


def test_53_week_year_98_day_quarter_counts_as_quarter():
    filings = {
        "2025-09-26": ("Q3", "10-Q", "2025-11-01"),
        "2026-01-02": ("K", "10-K", "2026-03-01"),
    }
    raw = make_raw({
        "AssetsCurrent": year_of_filings(filings),
        "Revenues": [fact("2026-01-02", 98, "K", "2026-03-01", "10-K", start="2025-09-26")],
    })
    rows, lineage, _ = clean.clean_company(TESTCO, raw, clean_cfg())
    q4 = rows[-1]
    assert (q4["fiscal_year"], q4["fiscal_quarter"], q4["revenue"]) == (2025, 4, 98)


def test_q4_falls_back_to_annual_minus_three_quarters():
    filings = {
        "2025-03-31": ("Q1", "10-Q", "2025-05-01"),
        "2025-06-30": ("Q2", "10-Q", "2025-08-01"),
        "2025-09-30": ("Q3", "10-Q", "2025-11-01"),
        "2025-12-31": ("K", "10-K", "2026-02-20"),
    }
    raw = make_raw({
        "AssetsCurrent": year_of_filings(filings),
        "Revenues": [
            fact("2025-03-31", 90, "Q1", "2025-05-01", start="2025-01-01"),
            fact("2025-06-30", 100, "Q2", "2025-08-01", start="2025-04-01"),
            fact("2025-09-30", 110, "Q3", "2025-11-01", start="2025-07-01"),
            fact("2025-12-31", 400, "K", "2026-02-20", "10-K", start="2025-01-01"),
        ],
    })
    rows, lineage, _ = clean.clean_company(TESTCO, raw, clean_cfg())
    assert rows[-1]["revenue"] == 400 - 90 - 100 - 110
    [revenue] = [r for r in lineage if r["period_end"] == "2025-12-31" and r["field"] == "revenue"]
    assert revenue["method"] == "derived_q4_sum"


def q4_raw(annuals, nines, tag="Revenues"):
    """Filings for one calendar year plus annual and 9M facts given as (val, accn, filed, form)."""
    filings = {"2025-09-30": ("Q3", "10-Q", "2025-11-01"), "2025-12-31": ("K25", "10-K", "2026-02-20")}
    facts = [fact("2025-12-31", v, accn, filed, form, start="2025-01-01") for v, accn, filed, form in annuals]
    facts += [fact("2025-09-30", v, accn, filed, form, start="2025-01-01") for v, accn, filed, form in nines]
    return make_raw({"AssetsCurrent": year_of_filings(filings), tag: facts})


def q4_result(raw):
    """Clean a q4_raw company; return the Q4 row and its issues."""
    rows, _, issues = clean.clean_company(TESTCO, raw, clean_cfg())
    q4 = next(r for r in rows if r["period_end"] == "2025-12-31")
    return q4, [i for i in issues if i["period_end"] == "2025-12-31"]


def test_pairing_score_is_relative_distance_from_average_quarter():
    # Annual 3,502 - 9M 2,696 = 806; average quarter 2,696 / 3; |3*806 - 2,696| / 2,696.
    score = clean.pairing_score({"val": 3502}, {"val": 2696}, 3)
    assert score == Fraction(278, 2696)
    # A negative prior uses its absolute value; a tiny prior is floored at n.
    assert clean.pairing_score({"val": 0}, {"val": -30}, 3) == Fraction(abs(3 * 30 + 30), 30)
    assert clean.pairing_score({"val": 2}, {"val": 1}, 3) == Fraction(2, 3)


def test_latest_filed_pair_is_used_when_plausible():
    # Corrected annual (3,502, filed later) with the only 9M (2,696): latest pair, 806, no issue.
    raw = q4_raw(
        annuals=[(3010, "K25", "2026-02-20", "10-K"), (3502, "K26", "2027-02-20", "10-K")],
        nines=[(2696, "Q3", "2025-11-01", "10-Q")],
    )
    q4, issues = q4_result(raw)
    assert q4["revenue"] == 806
    assert "revenue" in q4["restated_fields"]
    assert not [i for i in issues if i["issue"] == "derivation_pairing"]


def test_trivial_restatement_keeps_latest_filed_pair():
    # 400 restated to 401: both pairings score alike, so the latest pair (401 - 300) is used.
    raw = q4_raw(
        annuals=[(400, "K25", "2026-02-20", "10-K"), (401, "K26", "2027-02-20", "10-K")],
        nines=[(300, "Q3", "2025-11-01", "10-Q")],
    )
    q4, issues = q4_result(raw)
    assert q4["revenue"] == 101
    assert not [i for i in issues if i["issue"] == "derivation_pairing"]


def test_implausible_latest_pair_is_replaced_and_logged():
    # A later recast cut the annual from 4,000 to 3,000, but the 9M (2,700) was never recast.
    # Latest pair: 300, score |900 - 2,700| / 2,700 = 0.667. Own pair: 1,300, score
    # |3,900 - 2,700| / 2,700 = 0.444. 0.667 > 0.444 + 0.05, so the own pair is used.
    raw = q4_raw(
        annuals=[(4000, "K25", "2026-02-20", "10-K"), (3000, "K27", "2028-02-20", "10-K")],
        nines=[(2700, "Q3", "2025-11-01", "10-Q")],
    )
    q4, issues = q4_result(raw)
    assert q4["revenue"] == 1300
    [issue] = [i for i in issues if i["issue"] == "derivation_pairing"]
    assert issue["field"] == "revenue"
    assert "K25" in issue["detail"] and "Q3" in issue["detail"]          # both filings used
    assert "latest-filed pair" in issue["detail"] and "K27" in issue["detail"]


def test_negative_latest_pair_is_skipped_for_revenue():
    # A later 10-Q mis-tags a Q1 value (1,831) as the full year: latest pair is negative,
    # so the 10-K annual is used: 9,101 - 6,455 = 2,646, and the pairing is logged.
    raw = q4_raw(
        annuals=[(9101, "K25", "2026-02-20", "10-K"), (1831, "Q126", "2026-04-23", "10-Q")],
        nines=[(6455, "Q3", "2025-11-01", "10-Q")],
    )
    q4, issues = q4_result(raw)
    assert q4["revenue"] == 2646
    assert [i["field"] for i in issues if i["issue"] == "derivation_pairing"] == ["revenue"]


def test_derived_revenue_never_negative():
    # Every pairing is negative (100 - 300): revenue is null and logged, never negative.
    raw = q4_raw(annuals=[(100, "K25", "2026-02-20", "10-K")], nines=[(300, "Q3", "2025-11-01", "10-Q")])
    q4, issues = q4_result(raw)
    assert q4["revenue"] is None
    [issue] = [i for i in issues if i["field"] == "revenue"]
    assert issue["issue"] == "missing_field"
    assert "negative" in issue["detail"]


def test_derived_gross_profit_may_be_negative():
    # Only revenue is held non-negative; a gross loss is real (as at SHIM and SLND).
    raw = q4_raw(annuals=[(100, "K25", "2026-02-20", "10-K")],
                 nines=[(300, "Q3", "2025-11-01", "10-Q")], tag="GrossProfit")
    q4, issues = q4_result(raw)
    assert q4["gross_profit"] == -200
    assert not [i for i in issues if i["field"] == "gross_profit"]


def test_pairing_choice_is_deterministic_on_equal_scores():
    # Latest pair (0 - 50) is negative. Two remaining pairs score the same (both 120 - 60 = 60,
    # from two copies of the annual); the later-filed anchor wins, then accession.
    cfg = clean_cfg()
    ctx = clean.Context({}, {}, {}, {}, cfg)
    a1 = {"val": 120, "accn": "A1", "filed": "2026-02-20", "form": "10-K"}
    a2 = {"val": 120, "accn": "A2", "filed": "2026-03-01", "form": "10-K/A"}
    a3 = {"val": 0, "accn": "A3", "filed": "2026-04-01", "form": "10-Q"}
    p1 = {"val": 60, "accn": "P1", "filed": "2025-11-01", "form": "10-Q"}
    p2 = {"val": 50, "accn": "P2", "filed": "2026-11-01", "form": "10-Q"}
    results = {
        clean.choose_pairing(ctx, [a1, a2, a3], [p1, p2], 3, True)[0] == (a2, p1)
        for _ in range(5)
    }
    assert results == {True}


# --- Writing ------------------------------------------------------------------------------


def test_clean_watchlist_writes_three_csvs(tmp_path):
    raw_dir, clean_dir = tmp_path / "raw", tmp_path / "clean"
    target = edgar.raw_path(raw_dir, TESTCO["ticker"], TESTCO["cik"])
    target.parent.mkdir(parents=True)
    shutil.copy(FIXTURE, target)
    config = {
        "edgar": {"raw_dir": str(raw_dir)},
        "clean": clean_cfg(clean_dir=str(clean_dir)),
        "watchlist": [TESTCO, {"ticker": "GONE", "name": "Missing", "cik": 1}],
    }
    summary = clean.clean_watchlist(config)
    assert summary["TEST"]["rows"] == 5
    for name, columns in (("financials.csv", clean.ROW_COLUMNS),
                          ("lineage.csv", clean.LINEAGE_COLUMNS),
                          ("data_issues.csv", clean.ISSUE_COLUMNS)):
        with open(clean_dir / name) as f:
            assert next(csv.reader(f)) == columns
    with open(clean_dir / "financials.csv") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 5
    assert rows[1]["parent_equity"] == ""  # null is an empty cell, never 0
    with open(clean_dir / "data_issues.csv") as f:
        assert any(r["issue"] == "missing_raw_file" and r["ticker"] == "GONE" for r in csv.DictReader(f))
