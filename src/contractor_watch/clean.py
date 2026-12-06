"""Clean raw EDGAR company facts into one row per company per fiscal quarter.

Reads data/raw/edgar/*.json, maps XBRL tags to standard fields using the tag lists in
config.toml, and writes financials.csv, lineage.csv and data_issues.csv to data/clean/.
See docs/specs/clean-financials.md for the rules.

Usage: uv run python -m contractor_watch.clean
"""

import csv
import json
import logging
from dataclasses import dataclass, field
from datetime import date, timedelta
from fractions import Fraction
from pathlib import Path

from contractor_watch import edgar
from contractor_watch.config import load_config

logger = logging.getLogger(__name__)

FIELDS = [
    "current_assets", "current_liabilities", "total_liabilities", "total_equity",
    "parent_equity", "temporary_equity", "revenue", "gross_profit", "goodwill",
    "intangibles", "cash", "contract_assets", "contract_liabilities",
    "prepaid_and_other_current",
]
ROW_COLUMNS = [
    "ticker", "cik", "company", "fiscal_year", "fiscal_quarter", "period_end",
    "form", "accn", "filed", *FIELDS, "derived_fields", "restated_fields",
]
LINEAGE_COLUMNS = ["ticker", "period_end", "field", "value", "tag", "method", "accn", "filed", "form"]
ISSUE_COLUMNS = ["ticker", "period_end", "field", "issue", "detail"]

DAYS_PER_QUARTER = 91.3


@dataclass
class Pick:
    """One field's value for one period, with the tag (or formula) and facts behind it."""

    value: int
    method: str
    tag: str
    sources: list = field(default_factory=list)  # (tag, fact) pairs
    notes: list = field(default_factory=list)    # derivation_pairing notes


@dataclass
class Context:
    """Everything the pickers need for one company."""

    index: dict      # tag -> end -> start -> facts sorted by filed (start is None for instants)
    conflicts: dict  # (tag, start, end) -> facts, when they hold more than one distinct value
    calendar: dict   # period end -> filing identity and fiscal labels
    by_fyq: dict     # (fiscal_year, fiscal_quarter) -> period end
    cfg: dict        # the [clean] config section


# --- Reading and deduplicating facts -------------------------------------------------


def load_company_facts(path: str | Path) -> dict:
    """Read one raw company facts JSON file."""
    with open(path) as f:
        return json.load(f)


def usd_facts(us_gaap: dict, tag: str, forms: list[str]) -> list[dict]:
    """Return a tag's USD facts that come from the allowed forms."""
    units = us_gaap.get(tag, {}).get("units", {})
    return [f for f in units.get("USD", []) if f.get("form") in forms]


def group_facts(facts: list[dict]) -> tuple[dict, dict]:
    """Group facts by (start, end), oldest filing first; return the index and value conflicts."""
    groups: dict = {}
    for fact in facts:
        groups.setdefault((fact.get("start"), fact["end"]), []).append(fact)
    index: dict = {}
    conflicts: dict = {}
    for (start, end), group in groups.items():
        group.sort(key=lambda f: (f["filed"], f["accn"]))
        index.setdefault(end, {})[start] = group
        if len({f["val"] for f in group}) > 1:
            conflicts[(start, end)] = group
    return index, conflicts


def build_index(us_gaap: dict, tags: set[str], forms: list[str]) -> tuple[dict, dict]:
    """Group the facts of every tag the config uses; return the index and conflicts by tag."""
    index, conflicts = {}, {}
    for tag in tags:
        tag_index, tag_conflicts = group_facts(usd_facts(us_gaap, tag, forms))
        index[tag] = tag_index
        for (start, end), group in tag_conflicts.items():
            conflicts[(tag, start, end)] = group
    return index, conflicts


def config_tags(cfg: dict) -> set[str]:
    """Every XBRL tag named in the [clean.tags] config."""
    return {tag for tags in cfg["tags"].values() for tag in tags}


# --- Fiscal calendar -------------------------------------------------------------------


def fiscal_calendar(us_gaap: dict, forms: list[str]) -> dict:
    """Map each filing's report period end (its latest AssetsCurrent date) to the filing."""
    latest_by_accn: dict = {}
    for fact in usd_facts(us_gaap, "AssetsCurrent", forms):
        current = latest_by_accn.get(fact["accn"])
        if current is None or fact["end"] > current["end"]:
            latest_by_accn[fact["accn"]] = fact
    calendar: dict = {}
    for fact in latest_by_accn.values():
        current = calendar.get(fact["end"])
        if current is None or fact["filed"] > current["filed"]:
            calendar[fact["end"]] = {"form": fact["form"], "accn": fact["accn"], "filed": fact["filed"]}
    return calendar


def fiscal_year_ends(calendar: dict) -> list[date]:
    """Report period ends of 10-K filings (10-K, 10-K/A, 10-KT), oldest first."""
    return sorted(date.fromisoformat(end) for end, p in calendar.items() if p["form"].startswith("10-K"))


def next_year_end(end: date, year_ends: list[date]) -> date | None:
    """The first fiscal year end on or after a date, projecting past the last 10-K if needed."""
    for fye in year_ends:
        if fye >= end:
            return fye
    if not year_ends:
        return None
    projected = year_ends[-1]
    while projected < end:
        projected += timedelta(days=365)
    return projected


def fiscal_year_label(fye: date, rollback_days: int) -> int:
    """Name a fiscal year by the year it ends in; a year ending in early January counts as the prior year."""
    if fye.month == 1 and fye.day <= rollback_days:
        return fye.year - 1
    return fye.year


def fiscal_quarter(end: date, fye: date) -> int | None:
    """Quarter number counted back from the fiscal year end (4 at the year end)."""
    quarter = 4 - round((fye - end).days / DAYS_PER_QUARTER)
    return quarter if 1 <= quarter <= 4 else None


def label_fiscal_periods(calendar: dict, rollback_days: int) -> None:
    """Add fiscal_year and fiscal_quarter to every calendar entry, from dates, not filing labels."""
    year_ends = fiscal_year_ends(calendar)
    for end, period in calendar.items():
        end_date = date.fromisoformat(end)
        fye = next_year_end(end_date, year_ends)
        period["fiscal_year"] = fiscal_year_label(fye, rollback_days) if fye else None
        period["fiscal_quarter"] = fiscal_quarter(end_date, fye) if fye else None


def quarter_lookup(calendar: dict) -> dict:
    """Map (fiscal_year, fiscal_quarter) back to the period end."""
    return {
        (p["fiscal_year"], p["fiscal_quarter"]): end
        for end, p in sorted(calendar.items())
        if p["fiscal_quarter"] is not None
    }


# --- Finding facts ---------------------------------------------------------------------


def span_days(start: str, end: str) -> int:
    """Length of a duration in days."""
    return (date.fromisoformat(end) - date.fromisoformat(start)).days


def in_window(days: int, window: list[int]) -> bool:
    """True if days falls inside the inclusive [low, high] window."""
    return window[0] <= days <= window[1]


def facts_at(ctx: Context, tag: str, end: str | None, start: str | None) -> list[dict]:
    """All filings' facts for a tag and exact period, oldest filing first."""
    if end is None:
        return []
    return ctx.index.get(tag, {}).get(end, {}).get(start, [])


def latest_fact(ctx: Context, tag: str, end: str | None, start: str | None) -> dict | None:
    """The most recently filed fact for a tag and period."""
    facts = facts_at(ctx, tag, end, start)
    return facts[-1] if facts else None


def starts_in_window(ctx: Context, tag: str, end: str | None, window: list[int]) -> list[str]:
    """Start dates of a tag's durations that end on a date and fall inside a day window."""
    if end is None:
        return []
    by_start = ctx.index.get(tag, {}).get(end, {})
    return [s for s in by_start if s is not None and in_window(span_days(s, end), window)]


# --- Picking values --------------------------------------------------------------------


def pick_instant(ctx: Context, tags: list[str], end: str) -> Pick | None:
    """First tag in priority order with a balance-sheet value at the period end (latest filed)."""
    for tag in tags:
        fact = latest_fact(ctx, tag, end, None)
        if fact is not None:
            return Pick(fact["val"], "reported", tag, [(tag, fact)])
    return None


def sum_instant(ctx: Context, tags: list[str], end: str) -> Pick | None:
    """Sum whichever of the tags have a value at the period end; None if none do."""
    parts = [p for p in (pick_instant(ctx, [tag], end) for tag in tags) if p]
    if not parts:
        return None
    if len(parts) == 1:
        return parts[0]
    return Pick(
        sum(p.value for p in parts), "summed", " + ".join(p.tag for p in parts),
        [s for p in parts for s in p.sources],
    )


def direct_quarter(ctx: Context, tag: str, end: str) -> Pick | None:
    """A reported 3-month fact ending on the period end (latest filed)."""
    starts = starts_in_window(ctx, tag, end, ctx.cfg["quarter_days"])
    if not starts:
        return None
    start = min(starts, key=lambda s: (abs(span_days(s, end) - 91), s))
    fact = latest_fact(ctx, tag, end, start)
    return Pick(fact["val"], "reported", tag, [(tag, fact)])


def pairing_score(anchor: dict, prior: dict, prior_quarters: int) -> Fraction:
    """How far the derived quarter sits from the prior figure's average quarter, relatively.

    score = |quarter - average| / max(|average|, 1), where quarter = anchor - prior and
    average = prior / prior_quarters. Computed exactly as |n*quarter - prior| / max(|prior|, n).
    """
    n = prior_quarters
    quarter = anchor["val"] - prior["val"]
    return Fraction(abs(n * quarter - prior["val"]), max(abs(prior["val"]), n))


def pairing_order(anchor: dict, prior: dict, prior_quarters: int) -> tuple:
    """Total order for choosing among pairings: lowest score, then later filings, then accession."""
    return (
        pairing_score(anchor, prior, prior_quarters),
        -date.fromisoformat(anchor["filed"]).toordinal(),
        -date.fromisoformat(prior["filed"]).toordinal(),
        anchor["accn"],
        prior["accn"],
    )


def describe_fact(fact: dict) -> str:
    """Short description of a fact's value and filing, for data issues."""
    return f"{fact['val']:,} ({fact['form']} {fact['accn']}, filed {fact['filed']})"


def choose_pairing(
    ctx: Context, anchors: list[dict], priors: list[dict], prior_quarters: int, nonnegative: bool
) -> tuple[tuple[dict, dict] | None, str, str]:
    """Choose which filed versions of the anchor and prior figures to subtract.

    Returns (pair, pairing_note, reason). The rule, from docs/specs/clean-financials.md:
    1. Candidates are every pairing of a filed version of the anchor (annual or YTD) with a
       filed version of the prior figure (9M or prior YTD). With nonnegative, pairings that
       give a negative quarter are discarded; if none is left, the pair is None and reason says why.
    2. The latest-filed pair (latest anchor, latest prior) is used if it is a candidate and its
       score is within vintage_tie_tolerance of the best candidate's score.
    3. Otherwise the candidate first in pairing_order is used, and pairing_note names both filings.
    """
    if not anchors or not priors:
        return None, "", ""
    pairs = [(a, p) for a in anchors for p in priors]
    if nonnegative:
        valid = [(a, p) for a, p in pairs if a["val"] - p["val"] >= 0]
        if not valid:
            listing = "; ".join(f"{a['val'] - p['val']:,} = {a['val']:,} ({a['accn']}) - "
                                f"{p['val']:,} ({p['accn']})" for a, p in pairs)
            return None, "", f"every pairing of filed versions gives a negative quarter: {listing}"
        pairs = valid
    best = min(pairing_score(a, p, prior_quarters) for a, p in pairs)
    tolerance = Fraction(str(ctx.cfg["vintage_tie_tolerance"]))
    latest = (anchors[-1], priors[-1])
    if latest in pairs and pairing_score(*latest, prior_quarters) <= best + tolerance:
        return latest, "", ""
    anchor, prior = min(pairs, key=lambda pair: pairing_order(*pair, prior_quarters))
    note = (
        f"used {describe_fact(anchor)} - {describe_fact(prior)} = {anchor['val'] - prior['val']:,}; "
        f"latest-filed pair {describe_fact(latest[0])} - {describe_fact(latest[1])} "
        f"= {latest[0]['val'] - latest[1]['val']:,}"
    )
    return (anchor, prior), note, ""


def derived_pick(
    pair: tuple[dict, dict] | None, note: str, tag: str, method: str, label: str
) -> Pick | None:
    """Build a Pick for anchor - prior, carrying any pairing note."""
    if pair is None:
        return None
    anchor, prior = pair
    return Pick(anchor["val"] - prior["val"], method, f"{tag} ({label})",
                [(tag, anchor), (tag, prior)], [note] if note else [])


def quarter_from_ytd(
    ctx: Context, tag: str, end: str, fy: int, fq: int, nonnegative: bool
) -> tuple[Pick | None, str]:
    """Q2/Q3 as this quarter's YTD minus the prior quarter's figure with the same start."""
    slack = ctx.cfg["ytd_slack_days"]
    prior_end = ctx.by_fyq.get((fy, fq - 1))
    reason = ""
    for start in sorted(starts_in_window(ctx, tag, end, [fq * 91 - slack, fq * 91 + slack])):
        pair, note, reason = choose_pairing(
            ctx, facts_at(ctx, tag, end, start), facts_at(ctx, tag, prior_end, start), fq - 1, nonnegative
        )
        pick = derived_pick(pair, note, tag, "derived_ytd", "YTD - prior YTD")
        if pick is not None:
            return pick, ""
    return None, reason


def direct_quarter_fact(ctx: Context, tag: str, end: str | None) -> dict | None:
    """The latest-filed 3-month fact for a period, if any."""
    starts = starts_in_window(ctx, tag, end, ctx.cfg["quarter_days"])
    if not starts:
        return None
    start = min(starts, key=lambda s: (abs(span_days(s, end) - 91), s))
    return latest_fact(ctx, tag, end, start)


def quarter_from_annual(
    ctx: Context, tag: str, end: str, fy: int, nonnegative: bool
) -> tuple[Pick | None, str]:
    """Q4 as the annual figure minus the 9M YTD with the same start, or minus Q1 + Q2 + Q3."""
    reason = ""
    for start in sorted(starts_in_window(ctx, tag, end, ctx.cfg["annual_days"])):
        annuals = facts_at(ctx, tag, end, start)
        nines = facts_at(ctx, tag, ctx.by_fyq.get((fy, 3)), start)
        pair, note, reason = choose_pairing(ctx, annuals, nines, 3, nonnegative)
        pick = derived_pick(pair, note, tag, "derived_q4", "annual - 9M YTD")
        if pick is not None:
            return pick, ""
        if nines:
            continue  # pairings existed but none was allowed; reason says why
        parts = [direct_quarter_fact(ctx, tag, ctx.by_fyq.get((fy, q))) for q in (1, 2, 3)]
        if all(parts):
            annual = annuals[-1]
            value = annual["val"] - sum(p["val"] for p in parts)
            if nonnegative and value < 0:
                reason = f"annual {annual['val']:,} - Q1 - Q2 - Q3 gives a negative quarter: {value:,}"
                continue
            return Pick(value, "derived_q4_sum", f"{tag} (annual - Q1 - Q2 - Q3)",
                        [(tag, annual)] + [(tag, p) for p in parts]), ""
    return None, reason


def tag_quarter(
    ctx: Context, tag: str, end: str, period: dict, nonnegative: bool = False
) -> tuple[Pick | None, str]:
    """3-month value for one tag: direct, then YTD difference, then Q4 derivation; plus why not."""
    fy, fq = period["fiscal_year"], period["fiscal_quarter"]
    pick = direct_quarter(ctx, tag, end)
    if pick is not None:
        return pick, ""
    if fq in (2, 3):
        return quarter_from_ytd(ctx, tag, end, fy, fq, nonnegative)
    if fq == 4:
        return quarter_from_annual(ctx, tag, end, fy, nonnegative)
    return None, ""


def pick_flow(
    ctx: Context, tags: list[str], end: str, period: dict, nonnegative: bool = False
) -> tuple[Pick | None, str]:
    """First tag in priority order that yields a 3-month value; else None and the reasons."""
    reasons = []
    for tag in tags:
        pick, reason = tag_quarter(ctx, tag, end, period, nonnegative)
        if pick is not None:
            return pick, ""
        if reason:
            reasons.append(f"{tag}: {reason}")
    return None, "; ".join(reasons)


def tagged_temporary_equity(ctx: Context, end: str) -> Pick | None:
    """Temporary equity as tagged: the combined tag, else the sum of its parts."""
    tags = ctx.cfg["tags"]
    return pick_instant(ctx, tags["temporary_equity"], end) or sum_instant(
        ctx, tags["temporary_equity_parts"], end
    )


def derive_total_liabilities(
    ctx: Context, end: str, equity: Pick | None, temp: Pick | None
) -> Pick | None:
    """Reported Liabilities, else L&SE - total equity - tagged temporary equity."""
    tags = ctx.cfg["tags"]
    reported = pick_instant(ctx, tags["total_liabilities"], end)
    if reported is not None:
        return reported
    lse = pick_instant(ctx, tags["liabilities_and_equity"], end)
    if lse is None or equity is None:
        return None
    value = lse.value - equity.value - (temp.value if temp else 0)
    formula = f"{lse.tag} - {equity.tag}" + (f" - ({temp.tag})" if temp else "")
    sources = lse.sources + equity.sources + (temp.sources if temp else [])
    return Pick(value, "derived_balance", formula, sources)


def pick_temporary_equity(
    ctx: Context, end: str, liabilities: Pick | None, equity: Pick | None
) -> tuple[Pick | None, str]:
    """Tagged temporary equity, else 0 if the reported balance sheet ties; else None and why."""
    tagged = tagged_temporary_equity(ctx, end)
    if tagged is not None:
        return tagged, ""
    if liabilities is None or liabilities.method != "reported":
        return None, "not tagged; tie can't be checked because Liabilities is not reported"
    lse = pick_instant(ctx, ctx.cfg["tags"]["liabilities_and_equity"], end)
    if lse is None or equity is None:
        return None, "not tagged; tie needs L&SE and total equity"
    gap = lse.value - liabilities.value - equity.value
    if abs(gap) <= ctx.cfg["balance_tolerance"] * abs(lse.value):
        formula = f"{lse.tag} - {liabilities.tag} - {equity.tag} ties"
        return Pick(0, "verified_zero", formula, lse.sources + liabilities.sources + equity.sources), ""
    return None, f"not tagged; L&SE - liabilities - equity = {gap:,}"


def derive_gross_profit(
    ctx: Context, end: str, period: dict, revenue: Pick | None
) -> tuple[Pick | None, str]:
    """GrossProfit, else revenue - cost of revenue, else revenue - cost excluding D&A."""
    tags = ctx.cfg["tags"]
    reported, reason = pick_flow(ctx, tags["gross_profit"], end, period)
    if reported is not None:
        return reported, ""
    if revenue is None:
        return None, "no GrossProfit, and revenue is missing so it can't be derived"
    reasons = [reason] if reason else []
    for cost_key, method in (("cost_of_revenue", "derived_cost"),
                             ("cost_of_revenue_excl_da", "derived_excl_da")):
        cost, cost_reason = pick_flow(ctx, tags[cost_key], end, period)
        if cost is not None:
            return Pick(
                revenue.value - cost.value, method, f"{revenue.tag} - {cost.tag}",
                revenue.sources + cost.sources, cost.notes,
            ), ""
        if cost_reason:
            reasons.append(cost_reason)
    return None, "; ".join(reasons)


def pick_intangibles(ctx: Context, end: str) -> Pick | None:
    """Intangibles excluding goodwill, else the sum of finite and indefinite intangibles."""
    tags = ctx.cfg["tags"]
    return pick_instant(ctx, tags["intangibles"], end) or sum_instant(ctx, tags["intangibles_parts"], end)


def derive_goodwill(ctx: Context, end: str, intangibles: Pick | None) -> Pick | None:
    """Goodwill, else intangibles including goodwill minus intangibles excluding goodwill."""
    tags = ctx.cfg["tags"]
    reported = pick_instant(ctx, tags["goodwill"], end)
    if reported is not None:
        return reported
    incl = pick_instant(ctx, tags["intangibles_incl_goodwill"], end)
    if incl is None or intangibles is None:
        return None
    return Pick(
        incl.value - intangibles.value, "derived_from_incl",
        f"{incl.tag} - {intangibles.tag}", incl.sources + intangibles.sources,
    )


def pick_with_unqualified(ctx: Context, key: str, end: str) -> Pick | None:
    """The current-qualified tag, else the unqualified tag marked unqualified_tag."""
    tags = ctx.cfg["tags"]
    pick = pick_instant(ctx, tags[key], end)
    if pick is not None:
        return pick
    pick = pick_instant(ctx, tags[f"{key}_unqualified"], end)
    if pick is not None:
        pick.method = "unqualified_tag"
    return pick


def pick_fields(ctx: Context, end: str, period: dict) -> tuple[dict, dict]:
    """Pick every standard field for one period; return picks and reasons for missing ones."""
    tags = ctx.cfg["tags"]
    picks: dict = {}
    reasons: dict = {}
    for name in ("current_assets", "current_liabilities", "total_equity", "parent_equity", "cash",
                 "prepaid_and_other_current"):
        picks[name] = pick_instant(ctx, tags[name], end)
    picks["total_liabilities"] = derive_total_liabilities(
        ctx, end, picks["total_equity"], tagged_temporary_equity(ctx, end)
    )
    picks["temporary_equity"], reasons["temporary_equity"] = pick_temporary_equity(
        ctx, end, picks["total_liabilities"], picks["total_equity"]
    )
    picks["revenue"], reasons["revenue"] = pick_flow(
        ctx, tags["revenue"], end, period, "revenue" in ctx.cfg["nonnegative_fields"]
    )
    picks["gross_profit"], reasons["gross_profit"] = derive_gross_profit(
        ctx, end, period, picks["revenue"]
    )
    picks["intangibles"] = pick_intangibles(ctx, end)
    picks["goodwill"] = derive_goodwill(ctx, end, picks["intangibles"])
    picks["contract_assets"] = pick_with_unqualified(ctx, "contract_assets", end)
    picks["contract_liabilities"] = pick_with_unqualified(ctx, "contract_liabilities", end)
    return picks, reasons


# --- Data issues -----------------------------------------------------------------------


def new_issue(ticker: str, end: str, field_name: str, kind: str, detail: str) -> dict:
    """Build a data issue record and log it."""
    logger.warning("data issue: %s %s %s %s: %s", ticker, end, field_name, kind, detail)
    return {"ticker": ticker, "period_end": end, "field": field_name, "issue": kind, "detail": detail}


def restatement_issues(ctx: Context, ticker: str, end: str, field_name: str, pick: Pick) -> list[dict]:
    """A restated or scale_mismatch issue for each source fact whose value differs across filings."""
    if pick.method == "verified_zero":
        return []  # its inputs are reported, and checked, under their own fields
    issues = []
    for tag, fact in pick.sources:
        group = ctx.conflicts.get((tag, fact.get("start"), fact["end"]))
        if not group:
            continue
        values = [abs(f["val"]) for f in group if f["val"]]
        scale = bool(values) and max(values) / min(values) >= ctx.cfg["scale_mismatch_ratio"]
        listing = "; ".join(f"{f['val']:,} ({f['accn']}, filed {f['filed']})" for f in group)
        period = f"{fact['start']}..{fact['end']}" if fact.get("start") else fact["end"]
        issues.append(new_issue(
            ticker, end, field_name, "scale_mismatch" if scale else "restated",
            f"{tag} {period}: {listing}; used {fact['accn']}",
        ))
    return issues


def tag_conflict_issues(
    ctx: Context, ticker: str, end: str, period: dict, field_name: str, pick: Pick
) -> list[dict]:
    """Issues where another tag in the field's list disagrees with the picked value."""
    issues = []
    tolerance = ctx.cfg["tag_conflict_tolerance"]
    for tag in ctx.cfg["tags"][field_name]:
        if tag == pick.tag.split(" ")[0]:
            continue
        other, _ = tag_quarter(ctx, tag, end, period, field_name in ctx.cfg["nonnegative_fields"])
        if other is not None and abs(other.value - pick.value) > tolerance * max(abs(pick.value), 1):
            issues.append(new_issue(
                ticker, end, field_name, "tag_conflict",
                f"{pick.tag}={pick.value:,} but {tag}={other.value:,}",
            ))
    return issues


def balance_issues(ctx: Context, ticker: str, end: str, picks: dict) -> list[dict]:
    """balance_mismatch when reported liabilities + equity + tagged temp equity miss L&SE."""
    liabilities, equity, temp = picks["total_liabilities"], picks["total_equity"], picks["temporary_equity"]
    if not (liabilities and equity and temp) or liabilities.method != "reported":
        return []
    if temp.method == "verified_zero":
        return []
    lse = pick_instant(ctx, ctx.cfg["tags"]["liabilities_and_equity"], end)
    if lse is None:
        return []
    gap = lse.value - liabilities.value - equity.value - temp.value
    if abs(gap) <= ctx.cfg["balance_tolerance"] * abs(lse.value):
        return []
    return [new_issue(ticker, end, "total_liabilities", "balance_mismatch",
                      f"L&SE - liabilities - equity - temporary equity = {gap:,}")]


def field_issues(
    ctx: Context, ticker: str, end: str, period: dict, picks: dict, reasons: dict
) -> list[dict]:
    """All data issues for one period's picked fields."""
    issues = []
    tags = ctx.cfg["tags"]
    if period["form"] == "10-KT":
        issues.append(new_issue(ticker, end, "", "transition_period",
                                f"{period['accn']} is a 10-KT; flows may not cover a full year"))
    if period["fiscal_quarter"] is None:
        issues.append(new_issue(ticker, end, "", "unknown_fiscal_period",
                                "period end does not fall on a fiscal quarter boundary"))
    for name in FIELDS:
        pick = picks[name]
        if pick is None:
            detail = reasons.get(name) or f"no value from tags {tags.get(name, [])}"
            issues.append(new_issue(ticker, end, name, "missing_field", detail))
            continue
        issues += restatement_issues(ctx, ticker, end, name, pick)
        for note in pick.notes:
            issues.append(new_issue(ticker, end, name, "derivation_pairing", note))
        if pick.method == "derived_excl_da":
            issues.append(new_issue(ticker, end, name, "derived_excl_da",
                                    "cost of revenue excludes D&A, so gross profit runs high vs peers"))
        if name in ctx.cfg["tag_conflict_fields"]:
            issues += tag_conflict_issues(ctx, ticker, end, period, name, pick)
    revenue = picks["revenue"]
    if revenue is not None and revenue.value < 0:
        issues.append(new_issue(ticker, end, "revenue", "negative_value", f"{revenue.value:,}"))
    issues += balance_issues(ctx, ticker, end, picks)
    return issues


# --- Assembling and writing -------------------------------------------------------------


def lineage_rows(ticker: str, end: str, picks: dict) -> list[dict]:
    """One lineage row per field, naming the tag or formula, method and source filings."""
    rows = []
    for name in FIELDS:
        pick = picks[name]
        if pick is None:
            rows.append({"ticker": ticker, "period_end": end, "field": name, "value": None,
                         "tag": "", "method": "missing", "accn": "", "filed": "", "form": ""})
            continue
        facts = [f for _, f in pick.sources]
        rows.append({
            "ticker": ticker, "period_end": end, "field": name, "value": pick.value,
            "tag": pick.tag, "method": pick.method,
            "accn": ";".join(sorted({f["accn"] for f in facts})),
            "filed": max((f["filed"] for f in facts), default=""),
            "form": ";".join(sorted({f["form"] for f in facts})),
        })
    return rows


def company_context(raw: dict, cfg: dict) -> Context:
    """Index a company's facts and build its fiscal calendar."""
    us_gaap = raw.get("facts", {}).get("us-gaap", {})
    index, conflicts = build_index(us_gaap, config_tags(cfg), cfg["forms"])
    calendar = fiscal_calendar(us_gaap, cfg["forms"])
    label_fiscal_periods(calendar, cfg["fiscal_year_rollback_days"])
    return Context(index, conflicts, calendar, quarter_lookup(calendar), cfg)


def clean_company(company: dict, raw: dict, cfg: dict) -> tuple[list, list, list]:
    """Build the clean rows, lineage and data issues for one company's raw facts."""
    ticker = company["ticker"]
    ctx = company_context(raw, cfg)
    rows, lineage, issues = [], [], []
    for end in sorted(e for e in ctx.calendar if e >= cfg["start_date"]):
        period = ctx.calendar[end]
        picks, reasons = pick_fields(ctx, end, period)
        row_issues = field_issues(ctx, ticker, end, period, picks, reasons)
        issues += row_issues
        restated = sorted({i["field"] for i in row_issues if i["issue"] in ("restated", "scale_mismatch")})
        rows.append({
            "ticker": ticker, "cik": company["cik"], "company": company["name"],
            "fiscal_year": period["fiscal_year"], "fiscal_quarter": period["fiscal_quarter"],
            "period_end": end, "form": period["form"], "accn": period["accn"],
            "filed": period["filed"],
            **{name: (picks[name].value if picks[name] else None) for name in FIELDS},
            "derived_fields": ";".join(n for n in FIELDS if picks[n] and picks[n].method != "reported"),
            "restated_fields": ";".join(restated),
        })
        lineage += lineage_rows(ticker, end, picks)
    return rows, lineage, issues


def write_csv(rows: list[dict], path: Path, columns: list[str]) -> None:
    """Write rows to a CSV with a fixed column order; None becomes an empty cell."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=columns)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: ("" if row.get(k) is None else row.get(k)) for k in columns})


def clean_watchlist(config: dict) -> dict:
    """Clean every watchlist company's raw file and write the three CSVs; return counts per ticker."""
    cfg = config["clean"]
    all_rows, all_lineage, all_issues = [], [], []
    summary = {}
    for company in config["watchlist"]:
        ticker = company["ticker"]
        path = edgar.raw_path(config["edgar"]["raw_dir"], ticker, company["cik"])
        if not path.exists():
            all_issues.append(new_issue(ticker, "", "", "missing_raw_file", str(path)))
            summary[ticker] = {"rows": 0, "issues": 1}
            continue
        rows, lineage, issues = clean_company(company, load_company_facts(path), cfg)
        all_rows += rows
        all_lineage += lineage
        all_issues += issues
        summary[ticker] = {"rows": len(rows), "issues": len(issues)}
    clean_dir = Path(cfg["clean_dir"])
    write_csv(all_rows, clean_dir / "financials.csv", ROW_COLUMNS)
    write_csv(all_lineage, clean_dir / "lineage.csv", LINEAGE_COLUMNS)
    write_csv(all_issues, clean_dir / "data_issues.csv", ISSUE_COLUMNS)
    for ticker, counts in summary.items():
        logger.info("%s: %d rows, %d data issues", ticker, counts["rows"], counts["issues"])
    return summary


def main() -> None:
    """Clean the raw EDGAR files for the watchlist in config.toml."""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    clean_watchlist(load_config())


if __name__ == "__main__":
    main()
