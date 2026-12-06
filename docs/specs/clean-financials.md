# Plan: Clean raw financials into one table per company per quarter (issue #3)

## Context
Issue #3 is the second pipeline stage. Issue #2 saved raw EDGAR company facts for 21 contractors to `data/raw/edgar/<TICKER>_CIK<10 digits>.json`. This stage reads those files and maps each company's XBRL tags to 14 standard fields: the eight in the issue plus six supporting fields for the conservative adjustments in #4. It picks one value per company per fiscal quarter and writes a tidy table to `data/clean/`. Missing or odd tags are logged as data issues. The issue is done when Tutor Perini's clean rows match `docs/baseline.md`.

Decisions:
- **Faithful to filings, conservative downstream.** The analysis is conservative and focused on what supports bonded obligations. Cleaning makes no adjustments. It carries every field the conservative adjustments in #4 need, and section 4a records the policy #4 will apply.
- **Supporting fields come from tags only.** `parent_equity`, `temporary_equity`, `cash`, `contract_assets`, `contract_liabilities` and `prepaid_and_other_current` are never filled from another field. If absent, the value is null plus a `missing_field` issue, never 0. The one exception is `temporary_equity`, which is 0 only when the balance sheet proves it (`verified_zero`, section 2).
- **Retainage is dropped.** None of the 21 companies tag `ContractReceivableRetainage`; public filings don't break it out.
- **Gross profit for MTZ and DY** is derived as revenue − cost of revenue excluding D&A. It is marked `derived_excl_da` and logged as a data issue, because it runs higher than peers who include D&A in cost.
- **History:** rows are written for period ends on or after 2018-01-01 (after ASC 606), set in config. Earlier facts are still read so early-2018 quarters can be derived.
- **No new packages.** CSV is written with the standard library `csv` module.
- **Restatements:** the value from the most recently filed 10-Q or 10-K wins (the figure the company currently stands behind). Every conflict is logged and marked on the row.

Work happens on the `issue-3-clean-financials` branch.

## 1. Tag survey (latest filing of each of the 21 companies)

| Field | Tag in latest filing | Companies | Gap |
|---|---|---|---|
| Current assets | `AssetsCurrent` | all 21 | none |
| Current liabilities | `LiabilitiesCurrent` | all 21 | none |
| Total liabilities | `Liabilities` | 18 | **FLR, GVA, J** don't tag it |
| Total equity | `StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest` | 14 (incl. TPC, MTRX, MYRG, SHIM) | — |
| | `StockholdersEquity` only | AGX, DY, FIX, IESC, LMB, PRIM, ROAD | no NCI tagged |
| Revenue | `RevenueFromContractWithCustomerExcludingAssessedTax` | 12 (incl. TPC) | — |
| | `Revenues` | EME, FIX, FLR, IESC, LMB, MTRX, MTZ, SLND | — |
| | `RevenueFromContractWithCustomerIncludingAssessedTax` | J (EME, GVA, MTRX tag it as well, with equal values) | — |
| Gross profit | `GrossProfit` | 19 | **MTZ, DY**: only `CostOfGoodsAndServiceExcludingDepreciationDepletionAndAmortization` |
| Goodwill | `Goodwill` | 19 | **FLR** (last tagged 2024-12); **SHIM** tags only `IntangibleAssetsNetIncludingGoodwill` |
| Intangibles (excl. goodwill) | `IntangibleAssetsNetExcludingGoodwill` | 16 | ACM, SHIM, SLND: `FiniteLivedIntangibleAssetsNet` only; **FLR, MTRX**: none |
| Parent equity | `StockholdersEquity` | 18 (TPC 1,301,304,000) | **MTRX, MYRG, SHIM** tag only incl.-NCI equity |
| Temporary equity | `TemporaryEquityCarryingAmountAttributableToParent` / `RedeemableNoncontrollingInterestEquityCarryingAmount` | J / IESC | the other 19 tag neither in their latest filing (FLR and SLND have in the past) |
| Cash | `CashAndCashEquivalentsAtCarryingValue` | all 21 (TPC 1,111,049,000) | none |
| Contract assets (underbillings) | `ContractWithCustomerAssetNetCurrent` | 16 (TPC 767,432,000) | KBR tags `ContractWithCustomerAssetNet` (unqualified). DY tags it only for earlier dates in a roll-forward, not for its latest balance sheet. **IESC, J, STRL** tag neither. |
| Contract liabilities (overbillings) | `ContractWithCustomerLiabilityCurrent` | 19 (TPC 2,044,207,000) | DY, J tag `ContractWithCustomerLiability` (unqualified) |
| Prepaid and other current | `PrepaidExpenseAndOtherAssetsCurrent` → `PrepaidExpenseCurrent` → `OtherAssetsCurrent` | 9 → 4 more (AGX, DY, J, MTZ) → 8 more (FLR, GVA, KBR, LMB, MYRG, SLND, STRL, TPC; TPC 384,814,000) | none in latest filings |
| Retainage receivable | `ContractReceivableRetainage` | **0** | dropped (see 4a) |

Other findings that shape the design:
- **TPC total equity in the baseline (1,374,920) is the incl.-NCI tag.** Parent-only equity is 1,301,304, so incl.-NCI comes first for `total_equity`.
- **Each period appears in several filings.** A 10-Q repeats prior-year comparatives, and every later 10-Q repeats the prior year-end balance sheet. Values sometimes differ across filings (restatements): FLR 90 periods, MTZ 56, SLND 7, TPC 2. SLND's first 10-K reported current assets of 431,636 for 2022-12-31, against 867,304,000 in every later filing.
- **`fy`/`fp` on a fact describe the filing, not the fact, and are sometimes simply wrong.** A Q3 2025 comparative inside the Q3 2026 10-Q carries `fy=2026, fp=Q3`. SHIM's FY2024 10-K is tagged `fy=2025` and its mid-2025 10-Q `fy=2026`; GVA's Q3 2024 10-Q is tagged `fp=Q2`. Fiscal year and quarter are therefore computed from dates (section 3c), never read from these fields.
- **Later filings recast or correct earlier flows.** J's FY2024 10-K recast FY2022 revenue for discontinued operations (14.9B → 9.8B). GVA's own FY2021 10-K reported 3.01B for the year, and later 10-Ks reported 3.50B. A FIX 2026 10-Q mis-tagged its Q1 value with a full-year 2025 context. Pairing figures filed at different times can give nonsense, such as negative Q4 revenue, so derived quarters choose their inputs by vintage (section 3e).
- **10-Qs tag both 3-month and year-to-date (YTD) flows** with the same tag (TPC Q3 2026: 1,720,256,000 for 91 days and 4,746,761,000 for 272 days). 10-Ks tag only the annual figure.
- **Balance-sheet tie.** Since 2018, liabilities + equity + tagged temporary equity equals `LiabilitiesAndStockholdersEquity` exactly for most companies. The exceptions are rounding (TPC worst case $133K on ~$4.5B) and real gaps: IESC up to $44.5M before it tagged redeemable NCI, KBR $27M, ROAD $15.6M, and SLND's 2021–2022 SPAC-era filings.
- **Fiscal calendars vary:** 52/53-week years (J, KBR, SHIM, DY) and non-December year ends (AGX January, DY late January, MTRX June, ACM/IESC/ROAD September). DY filed a 10-KT in 2018 for its fiscal-year change. Forms seen: 10-Q, 10-K, 10-Q/A, 10-K/A, 10-KT, and 8-K (excluded).

## 2. Tag mapping with fallbacks (in `config.toml`)
Each field has an ordered list. For **each period** the first tag with a value wins, so a company that switched tags mid-history is still covered. For revenue, if a lower-priority tag also has a value for the same period that differs by more than `tag_conflict_tolerance` (0.5%), a `tag_conflict` data issue is logged.

| Field | Priority (reported) | Fallback (derived), with `method` |
|---|---|---|
| `current_assets` | `AssetsCurrent` | none, so null plus a data issue |
| `current_liabilities` | `LiabilitiesCurrent` | none |
| `total_equity` | `StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest` → `StockholdersEquity` | none |
| `total_liabilities` | `Liabilities` | `LiabilitiesAndStockholdersEquity` − total_equity − tagged temporary equity → `derived_balance` |
| `revenue` | `RevenueFromContractWithCustomerExcludingAssessedTax` → `Revenues` → `RevenueFromContractWithCustomerIncludingAssessedTax` | none |
| `gross_profit` | `GrossProfit` | revenue − `CostOfRevenue` / `CostOfGoodsAndServicesSold` → `derived_cost`; revenue − `CostOfGoodsAndServiceExcludingDepreciationDepletionAndAmortization` → `derived_excl_da`, plus a data issue |
| `goodwill` | `Goodwill` | `IntangibleAssetsNetIncludingGoodwill` − intangibles → `derived_from_incl` (SHIM: 2,158,000 − 2,158,000 = 0) |
| `intangibles` | `IntangibleAssetsNetExcludingGoodwill` | `FiniteLivedIntangibleAssetsNet` + `IndefiniteLivedIntangibleAssetsExcludingGoodwill`, adding whichever are present → `summed` (LMB check: 79,419 + 9,960 = 89,379 ✓) |

**Supporting fields are never filled from another field.**

| Field | Priority | Fallback |
|---|---|---|
| `parent_equity` | `StockholdersEquity` only | none. **Never** filled from `total_equity`, because JV partners' equity doesn't support the parent's obligations. |
| `temporary_equity` | `TemporaryEquityCarryingAmountIncludingPortionAttributableToNoncontrollingInterest`, else `TemporaryEquityCarryingAmountAttributableToParent` + `RedeemableNoncontrollingInterestEquityCarryingAmount` (the parts present) → `summed` if more than one | If none is tagged, `Liabilities` is **reported** (not derived), and \|L&SE − liabilities − total_equity\| ≤ `balance_tolerance` (0.05%) × L&SE, then 0 → `verified_zero`. Otherwise null plus a `missing_field` issue giving the gap, or saying the tie can't be checked because `Liabilities` isn't tagged (FLR, GVA). |
| `cash` | `CashAndCashEquivalentsAtCarryingValue` | none |
| `contract_assets` | `ContractWithCustomerAssetNetCurrent` | `ContractWithCustomerAssetNet` → `unqualified_tag` |
| `contract_liabilities` | `ContractWithCustomerLiabilityCurrent` | `ContractWithCustomerLiability` → `unqualified_tag` |
| `prepaid_and_other_current` | `PrepaidExpenseAndOtherAssetsCurrent` → `PrepaidExpenseCurrent` → `OtherAssetsCurrent` | none |

Temporary equity uses one shared function for both the `temporary_equity` column and the `total_liabilities` derivation. A `verified_zero` can't be circular, because it is only allowed when `Liabilities` is reported.

A missing value is never treated as zero. FLR goodwill and FLR/MTRX intangibles stay null with a `missing_field` issue.

## 3. Picking one value per quarter

**a. Fact pool.** For each tag, keep USD facts from forms `10-Q`, `10-Q/A`, `10-K`, `10-K/A` and `10-KT`, and drop 8-K and registration forms. All dates are read; only rows with a period end on or after `clean.start_date` are written.

**b. Deduplicate repeated and amended facts.** Group by `(tag, start, end)`; balance-sheet facts have no start. Keep the fact with the latest `filed` date. An amendment filed later therefore replaces the original, and a restated comparative replaces the first-reported value. When a picked value comes from a group holding more than one distinct value, log a `restated` issue with every value and accession, and add the field to `restated_fields`. If the largest and smallest differ by about 1,000×, log `scale_mismatch` instead.

**c. Fiscal calendar, from dates.** Each filing's report period end is the latest `end` among its `AssetsCurrent` facts; if several filings share it, the latest filed one identifies the row. Fiscal year ends are the report period ends of 10-K, 10-K/A and 10-KT filings, and are projected forward a year at a time after the last 10-K. For each period end:
- `fiscal_quarter` = 4 − round(days to the next fiscal year end ÷ 91.3).
- `fiscal_year` = the calendar year of that year end. A year ending on 1–7 January (`fiscal_year_rollback_days`) belongs to the prior year, as with 52/53-week years like SHIM and KBR.

This matches how the companies name their years: AGX and DY years ending January 2026 are fiscal 2026; SHIM's year ending 2026-01-02 is fiscal 2025.

**d. Balance-sheet fields** (instants, including all the supporting fields): take the value at the period end. Q4 comes from the 10-K balance sheet.

**e. Flow fields (revenue, gross profit, cost) give a 3-month value, trying each tag in turn:**
1. A direct fact whose duration is in the quarter window (80–100 days, from config; covers 13- and 14-week quarters) → `reported`.
2. Q2/Q3 with only YTD facts: YTD(this quarter) − the prior quarter's fact with the **same start date** → `derived_ytd`.
3. **Q4:** annual fact (350–380 days, ending at fiscal year end) − 9-month YTD with the same start → `derived_q4`. If there's no 9-month fact, use annual − (Q1 + Q2 + Q3) → `derived_q4_sum`. TPC check: FY2025 5,543,039,000 − 9M 4,035,674,000 = **1,507,365,000**.
4. Anything else is null with a `missing_field` issue. A row from a 10-KT also gets a `transition_period` issue; no annual fact means no Q4 derivation.

**Choosing filed versions for a derived quarter (deterministic).** A direct value is always the latest filed. A derived quarter subtracts a *prior* figure (9M YTD for Q4; the prior quarter's YTD for Q2/Q3) from an *anchor* figure (annual for Q4; this quarter's YTD for Q2/Q3), with the same start date. Each figure may exist in several filed versions (an original, a restated comparative, an amendment, or a mis-tagged fact). The rule:

1. **Candidates** are every pairing (anchor version, prior version).
2. **Non-negative fields** (`nonnegative_fields`, default `["revenue"]`): pairings that give a negative quarter are dropped. If none is left, the value is null and a `missing_field` issue lists every pairing and its result. Derived revenue is therefore never negative. Gross profit may be negative (gross losses are real). A *directly reported* negative revenue is kept as filed and logged as `negative_value`.
3. **Score** of a pairing, with q = anchor − prior, n = the number of quarters the prior figure covers (3 for Q4, fiscal_quarter − 1 for Q2/Q3) and average = prior ÷ n:
   score = |q − average| / max(|average|, 1) = |n·q − prior| / max(|prior|, n).
   It is computed with exact fractions, so there is no floating-point rounding. A lower score is more plausible: the derived quarter sits closer to the run-rate of the quarters before it. Pairing a recast figure with one filed before the recast scores badly.
4. **Default to the latest filed:** the latest-filed pair (latest anchor version, latest prior version) is used if it is a candidate and its score ≤ best score + `vintage_tie_tolerance` (0.05).
5. **Otherwise** the candidate that sorts first by (score ascending, anchor filed date descending, prior filed date descending, anchor accession, prior accession) is used. This is a total order, so the choice never depends on input order. A `derivation_pairing` data issue names both filings used, with their values, and the latest-filed pair it replaced.

The Q1 + Q2 + Q3 fallback for Q4 uses the latest-filed annual and direct quarters; for non-negative fields a negative result is null and logged.

On the real data this gives J FY2022 Q4 3.88B, J FY2024 Q4 2.96B, GVA 2019 Q4 886M, GVA 2021 Q4 806M, STRL 2022 Q4 449M and FIX FY2025 Q4 2.65B, with no negative revenue. It produces 11 `derivation_pairing` issues across GVA, STRL, FLR, FIX, SLND and J.

**f. Sanity checks, logged and never dropped:** when liabilities are reported and temporary equity is tagged, check that liabilities + equity + temporary equity matches L&SE within tolerance (`balance_mismatch`); negative revenue (`negative_value`). Negative equity or gross profit (SHIM, SLND) is real and is **not** an issue.

## 4. Output tables (`data/clean/`, CSV)

**`financials.csv`**: one row per company per fiscal quarter.
`ticker, cik, company, fiscal_year, fiscal_quarter, period_end, form, accn, filed, current_assets, current_liabilities, total_liabilities, total_equity, parent_equity, temporary_equity, revenue, gross_profit, goodwill, intangibles, cash, contract_assets, contract_liabilities, prepaid_and_other_current, derived_fields, restated_fields`
- Amounts are whole USD as filed (no rescaling to thousands). Revenue and gross profit are 3-month figures.
- `form`, `accn` and `filed` identify the filing whose report period this row is.
- `derived_fields` is a `;`-separated list of fields whose method is not `reported`. `restated_fields` is a `;`-separated list of fields whose value changed in a later filing, so #4 can note restatements on a flag.

**`lineage.csv`**: one row per company × quarter × field.
`ticker, period_end, field, value, tag, method, accn, filed, form`, where `method` is one of `reported | derived_ytd | derived_q4 | derived_q4_sum | derived_balance | derived_cost | derived_excl_da | derived_from_incl | summed | verified_zero | unqualified_tag | missing`.

**`data_issues.csv`**: `ticker, period_end, field, issue, detail`. Each issue is also logged at WARNING with the `data issue:` prefix, as in `edgar.py`. Every one of the 14 fields can raise `missing_field`. The other issue types are `restated`, `scale_mismatch`, `tag_conflict`, `transition_period`, `balance_mismatch`, `negative_value`, `derived_excl_da`, `derivation_pairing`, `unknown_fiscal_period` (a period end that doesn't fall on a quarter boundary) and `missing_raw_file`.

## 4a. Conservative analysis policy (applied in #4)
The cleaning stage applies none of this; it only guarantees the inputs exist.
- **Adjusted net worth** = parent_equity − goodwill − intangibles. Temporary equity is reported outside `StockholdersEquity`, so it is already excluded from parent_equity and is not deducted again. If parent_equity, goodwill or intangibles is missing (null), adjusted net worth is null and flagged. It is never computed as if a missing value were zero.
- **Prepaid and other current assets are reclassified from current to noncurrent, not deducted.** Adjusted working capital = (current_assets − prepaid_and_other_current) − current_liabilities. Adjusted net worth is unaffected. If all three prepaid tags are missing, #4 reclassifies 0 and flags "prepaid not separately reported."
- **Contract assets haircut:** optional, set in config (`[metrics.haircuts]`, default 0%). Values with method `unqualified_tag` come from a tag that may include noncurrent amounts. Using them as current is conservative for contract liabilities (overbillings may be overstated). For contract assets it can overstate underbillings, so #4 notes the method on any flag.
- **Retainage:** public filings don't break out retainage receivable (none of the 21 companies tag it), so no retainage adjustment is applied.
- **Total liabilities for leverage** = total_liabilities + temporary_equity, so redeemable equity counts as a liability. This is the only place temporary equity is used. A `verified_zero` temporary equity is a real zero. If temporary_equity is null, leverage is null and flagged, not computed as if it were zero.
- **Restatements:** flags use the latest filed figure and note the restatement, using `restated_fields`.

## 5. Code layout

**`config.toml`** gets a new `[clean]` section: `start_date`, `clean_dir`, `forms`, the duration windows (`quarter_days`, `annual_days`, `ytd_slack_days`), the tolerances (`balance_tolerance`, `tag_conflict_tolerance`, `vintage_tie_tolerance`), `nonnegative_fields`, the scale-mismatch ratio, `fiscal_year_rollback_days`, and `[clean.tags]` with the priority lists from section 2. Tag maps are settings, so nothing is hardcoded in functions.

**`src/contractor_watch/clean.py`** has small functions, each with a docstring:
- `load_company_facts(path)`, `usd_facts(us_gaap, tag, forms)`: the form filter.
- `dedupe(facts) -> (index, conflicts)`
- `fiscal_calendar(us_gaap, forms)` and `label_fiscal_periods(calendar, rollback_days)`: the calendar built from dates.
- `span_days`, `in_window`, `latest_fact`
- `pick_instant`, `pick_flow` (direct, YTD difference, Q4 derivation), and `pairing_score`, `pairing_order` and `choose_pairing`, which implement the pairing rule.
- `pick_temporary_equity`, `derive_total_liabilities`, `derive_gross_profit`, `derive_goodwill`, `pick_intangibles`
- `clean_company(company, raw_json, cfg) -> (rows, lineage, issues)`
- `write_csv(rows, path, columns)` and `clean_watchlist(config)`, which loops over the watchlist using the existing `edgar.raw_path()`.
- `main()`, run with `uv run python -m contractor_watch.clean`.

Reused: `config.load_config()`, `edgar.raw_path()`/`format_cik()`, and the logging pattern from `edgar.py`.

## 6. Tests (synthetic fixtures only)
- `tests/fixtures/clean/companyfacts_testco.json`: a made-up company in the companyfacts shape, with round hand-checkable numbers. It covers one fiscal year (Q1–Q3 10-Qs plus a 10-K) and the prior-year comparatives.
- `tests/test_clean.py` checks each case against a hand-calculated value:
  - The 3-month fact is chosen over YTD; a Q2 with only YTD facts gives YTD₆ − Q1.
  - Q4 = annual − 9M; the Q1+Q2+Q3 fallback when the 9M fact is missing.
  - A later 10-Q/A restatement keeps the latest value, logs `restated` and fills `restated_fields`; a 1,000× difference logs `scale_mismatch`.
  - Fiscal labels come from dates: a 10-Q deliberately tagged `fy=2026, fp=Q2` for a 2025-09-30 period is labelled FY2025 Q3. Early-January year ends roll back a year.
  - Pairing rule: the score matches a hand-calculated fraction. The latest-filed pair is kept when plausible (also when a restatement is trivial). An implausible latest pair is replaced and logged as `derivation_pairing`, naming both filings. A negative latest pair is skipped for revenue. If every pairing is negative, revenue is null plus an issue. Gross profit may be negative. Equal scores resolve the same way every time.
  - A tag switch mid-history is picked per period.
  - Missing `Liabilities` gives L&SE − equity − temporary equity.
  - Missing `GrossProfit` with only cost excl. D&A gives `derived_excl_da` plus an issue.
  - Goodwill is derived from `IntangibleAssetsNetIncludingGoodwill`; intangibles are summed from finite + indefinite.
  - Incl.-NCI equity is preferred for `total_equity`.
  - **`parent_equity` is never replaced with `total_equity`:** with only the incl.-NCI tag, parent_equity is null with a `missing_field` issue; with both tags, they stay distinct.
  - Temporary equity: tagged → value; untagged and the balance ties → `verified_zero`; untagged and no tie → null plus an issue; untagged with derived liabilities → null (no circular zero).
  - Prepaid falls back to `PrepaidExpenseCurrent` and then `OtherAssetsCurrent`; contract assets and liabilities fall back to the unqualified tag with `unqualified_tag`.
  - A missing field gives null plus a `missing_field` issue (caught with `caplog`) and never 0.
  - A 53-week fiscal year with a 98-day quarter still counts as a quarter.
  - `clean_watchlist` writes all three CSVs to `tmp_path` with the expected columns.

## Files
- New: `src/contractor_watch/clean.py`, `tests/test_clean.py`, `tests/fixtures/clean/companyfacts_testco.json`, `docs/specs/clean-financials.md`
- Modified: `config.toml` (the `[clean]` section)

## Verification
1. `uv run pytest`: all tests pass offline.
2. `uv run python -m contractor_watch.clean` writes the three CSVs, and the log ends with rows and issues per company.
3. Tutor Perini rows in `data/clean/financials.csv` match `docs/baseline.md` (whole dollars):
   - **2026-09-30 (FY2026 Q3):** current_assets **4,680,655,000**, current_liabilities **3,678,699,000**, total_equity 1,374,920,000, **parent_equity 1,301,304,000**, revenue 1,720,256,000. Also: cash 1,111,049,000, contract_assets 767,432,000, contract_liabilities 2,044,207,000, prepaid_and_other_current 384,814,000 (`OtherAssetsCurrent`), temporary_equity 0 (`verified_zero`).
   - **2025-12-31 (FY2025 Q4):** current_assets 4,116,885,000, current_liabilities 3,239,498,000, total_equity 1,262,662,000. The baseline's "prior period" balance-sheet column is the prior fiscal year end.
   - **2025-09-30 (FY2025 Q3):** revenue 1,415,360,000 (the baseline's prior-year revenue).
   - **FY2025 Q4 revenue:** 1,507,365,000 (`derived_q4`).
4. Cross-check: for every company that tags `Liabilities`, the `derived_balance` formula agrees with the reported value wherever temporary equity is `verified_zero` or tagged. That shows the FLR/GVA/J fallback is sound.
5. `data_issues.csv` lists the expected gaps for the latest quarter and nothing silently missing:
   - FLR goodwill and intangibles; MTRX intangibles; MTZ/DY `derived_excl_da`
   - parent_equity for MTRX, MYRG and SHIM
   - contract_assets for DY, IESC, J and STRL
   - temporary_equity for FLR and GVA (tie can't be checked)
   - Over the full history, also the SLND 2022 `scale_mismatch` and the IESC/KBR/ROAD/SLND tie gaps.
6. `git status` shows nothing under `data/clean/`.
