"""Look up XBRL facts for a fiscal period and check numbers quoted in text against them."""
import json
import re
from dataclasses import dataclass
from datetime import date

from mcp_server.edgar_client import EdgarClient

COMPANY_FACTS = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
ANNUAL_DAYS = (350, 380)  # covers 52/53-week years (364/371 days), excludes quarters and 9-month YTD

# Tried in order; the first concept with a fact for the period wins (companies switch concepts over time)
METRICS = {
    "revenue": {
        # Revenues first: it is the total. Contract revenue leaves out e.g. Walmart's membership fees, Pfizer's alliances
        "us-gaap": ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet",
                    "RevenueFromContractWithCustomerIncludingAssessedTax"],
        "ifrs-full": ["Revenue", "RevenueFromContractsWithCustomers"],
    },
    "net_income": {"us-gaap": ["NetIncomeLoss", "ProfitLoss"], "ifrs-full": ["ProfitLoss", "ProfitLossAttributableToOwnersOfParent"]},
    "operating_income": {"us-gaap": ["OperatingIncomeLoss"], "ifrs-full": ["ProfitLossFromOperatingActivities"]},
    "operating_cash_flow": {
        "us-gaap": ["NetCashProvidedByUsedInOperatingActivities"],
        "ifrs-full": ["CashFlowsFromUsedInOperatingActivities"],
    },
    "total_assets": {"us-gaap": ["Assets"], "ifrs-full": ["Assets"]},
    "total_liabilities": {"us-gaap": ["Liabilities"], "ifrs-full": ["Liabilities"]},
    "cash": {
        "us-gaap": ["CashAndCashEquivalentsAtCarryingValue"],
        "ifrs-full": ["CashAndCashEquivalents"],
    },
}
INSTANT = {"total_assets", "total_liabilities", "cash"}  # balances at a date, no start

SCALES = {"thousand": 1e3, "k": 1e3, "million": 1e6, "m": 1e6, "mm": 1e6, "mn": 1e6,
          "billion": 1e9, "b": 1e9, "bn": 1e9, "trillion": 1e12, "t": 1e12}
CURRENCIES = {"us$": "USD", "usd": "USD", "c$": "CAD", "ca$": "CAD", "cad": "CAD", "$": None}
AMOUNT_RE = re.compile(
    r"(?P<neg>[-−(])?\s*(?P<cur>US\$|C\$|CA\$|USD|CAD|\$)?\s*(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"\)?\s*(?P<scale>thousand|million|billion|trillion|bn|mm|mn|[kmbt])?\b\)?\s*(?P<cur2>USD|CAD)?",
    re.I,
)


@dataclass
class Fact:
    metric: str
    taxonomy: str
    concept: str
    value: float
    unit: str
    start: str | None
    end: str
    accn: str
    form: str
    filed: str
    restated_value: float | None = None  # a later filing reports a different value for the same period
    restated_accn: str | None = None
    prior_value: float | None = None  # last year's value as printed in this same filing


@dataclass
class Amount:
    value: float
    currency: str | None  # None = bare "$", currency not stated
    tolerance: float      # half of the last stated digit


async def company_facts(client: EdgarClient, cik: int) -> dict:
    return json.loads(await client.get(COMPANY_FACTS.format(cik=cik)))


def _period_ok(f: dict, end: str, instant: bool) -> bool:
    if f.get("end") != end:
        return False
    if instant:
        return "start" not in f
    if "start" not in f:
        return False
    days = (date.fromisoformat(f["end"]) - date.fromisoformat(f["start"])).days
    return ANNUAL_DAYS[0] <= days <= ANNUAL_DAYS[1]


def find_fact(facts: dict, metric: str, end: str, accn: str | None = None) -> Fact | None:
    """The fact for `metric` in the fiscal year ending `end`.

    With accn, the copy reported in that filing (what a citation to it must match);
    without, the latest filed copy. Either way a later differing value is reported as a restatement.
    """
    instant = metric in INSTANT
    for taxonomy, concepts in METRICS[metric].items():
        for concept in concepts:
            units = facts.get("facts", {}).get(taxonomy, {}).get(concept, {}).get("units", {})
            for unit, rows in units.items():
                hits = [f for f in rows if _period_ok(f, end, instant)]
                if not hits:
                    continue
                latest = max(hits, key=lambda f: f["filed"])
                chosen = latest if accn is None else next((f for f in hits if f["accn"] == accn), None)
                if chosen is None:
                    continue
                fact = Fact(metric, taxonomy, concept, chosen["val"], unit, chosen.get("start"), end,
                            chosen["accn"], chosen.get("form", ""), chosen["filed"])
                if latest["val"] != chosen["val"]:
                    fact.restated_value, fact.restated_accn = latest["val"], latest["accn"]
                year_ago = [f for f in rows if f["accn"] == chosen["accn"] and _period_ok(f, f["end"], instant)
                            and 350 <= (date.fromisoformat(end) - date.fromisoformat(f["end"])).days <= 380]
                fact.prior_value = year_ago[0]["val"] if year_ago else None
                return fact
    return None


def parse_amount(text: str) -> Amount | None:
    # skip years ("FY2023", "in 2024"): a bare 4-digit 19xx/20xx with no currency or scale isn't an amount
    m = next((m for m in AMOUNT_RE.finditer(text)
              if m["cur"] or m["cur2"] or m["scale"] or not re.fullmatch(r"(19|20)\d\d", m["num"])), None)
    if not m:
        return None
    num = m["num"].replace(",", "")
    decimals = len(num.split(".")[1]) if "." in num else 0
    scale = SCALES[m["scale"].lower()] if m["scale"] else 1.0
    cur = m["cur"] or m["cur2"]
    sign = -1 if m["neg"] else 1
    return Amount(sign * float(num) * scale, CURRENCIES[cur.lower()] if cur else None,
                  0.5 * 10 ** -decimals * scale)


# How filings and questions name each metric. "Cost of revenue" and "deferred revenue" are other things
NAMES = {
    "revenue": r"(?<!cost of )(?<!costs of )(?<!deferred )(?<!unearned )\b(?:revenues?|net sales|total sales)\b",
    "net_income": r"\bnet (?:income|loss|earnings|profit)\b",
    "operating_income": r"\boperating (?:income|loss|profit)\b",
    "operating_cash_flow": r"\boperating cash flows?\b|\bcash (?:flows? )?(?:provided by|from|generated by) operat(?:ing activities|ions)\b",
    "total_assets": r"\btotal assets\b",
    "total_liabilities": r"\btotal liabilities\b",
    "cash": r"\bcash and cash equivalents\b|\bhow much cash\b|\bcash (?:balance|position|on hand)\b",
}


def named_metrics(text: str) -> list[str]:
    return [m for m, words in NAMES.items() if re.search(words, text, re.I)]


def states_total(text: str, metric: str) -> bool:
    """"Intel's revenue was..." is the company's total; "Services revenue", "Apple's revenue from iPhone"
    and "19% of total revenues" are parts of it."""
    if re.search(r"(?:%|per ?cent)\s+of\b", text, re.I):
        return False
    return bool(re.search(rf"(?:^\s*|[,:]\s+|(?:['\u2019]s?|\b(?:total|its))\s+)(?:total\s+|net\s+)?(?:{NAMES[metric]})"
                          r"(?!\s+(?:from|by|(?:in|for)\s+(?!(?:the\s+)?(?:fiscal|fy|year|(?:19|20)\d\d))))", text, re.I))


PERCENT_RE = re.compile(r"(\d+(?:,\d{3})*(?:\.\d+)?)\)?\s*(?:%|per ?cent)", re.I)


def _tolerance(num: str) -> float:
    return 0.5 * 10 ** -(len(num.split(".")[1]) if "." in num else 0)


def missing_numbers(claim: str, passage: str) -> list[str]:
    """The claim's amounts and percentages that the passage doesn't contain. Years and small counts are ignored."""
    percents = [float(p.replace(",", "")) for p in PERCENT_RE.findall(passage)]
    out = [f"{p}%" for p in PERCENT_RE.findall(claim)
           if not any(abs(x - float(p.replace(",", ""))) <= _tolerance(p) for x in percents)]
    have = []
    for m in AMOUNT_RE.finditer(passage):
        v = float(m["num"].replace(",", ""))
        if m["scale"]:
            have.append(v * SCALES[m["scale"].lower()])
        else:  # tables print "54,228" and say "in millions" elsewhere; a bare "3" is too common to stand for 3 billion
            have += [v * s for s in ((1, 1e3, 1e6, 1e9) if v >= 100 or "." in m["num"] else (1,))]
    for m in AMOUNT_RE.finditer(PERCENT_RE.sub(" ", claim)):
        num, scale = m["num"], SCALES[m["scale"].lower()] if m["scale"] else 1
        v = float(num.replace(",", ""))
        if not (m["cur"] or m["cur2"] or m["scale"] or "," in num or "." in num or v >= 2100):
            continue
        if not any(abs(x - v * scale) <= _tolerance(num) * scale for x in have):
            out.append(m[0].strip())
    return out


def verify(facts: dict, claim: str, metric: str, end: str, accn: str) -> dict:
    """Check a quoted number against the fact in the cited filing.

    status: verified | mismatch | unverified. Never guesses: no fact or no parseable number is unverified.
    """
    if metric not in METRICS:
        return {"status": "unverified", "reason": f"no XBRL mapping for {metric!r} (ratios are not checked yet)"}
    if "%" in claim or re.search(r"\bper ?cent\b", claim, re.I):
        return {"status": "unverified", "reason": "percentages are checked by the agent loop, not against one fact"}
    amount = parse_amount(claim)
    if amount is None:
        return {"status": "unverified", "reason": "no number found in claim"}
    fact = find_fact(facts, metric, end, accn)
    if fact is None:
        return {"status": "unverified", "reason": f"no {metric} fact for period ending {end} in filing {accn}"}
    out = {"fact": fact, "claimed": amount.value}
    if amount.currency and amount.currency != fact.unit:
        return out | {"status": "mismatch", "reason": f"claim is in {amount.currency}, filing reports {fact.unit}"}
    if abs(amount.value - fact.value) > amount.tolerance:
        return out | {"status": "mismatch", "reason": f"claimed {amount.value:,.0f}, filing reports {fact.value:,.0f} {fact.unit}"}
    reason = "matches filing" if amount.currency else f"matches filing; currency assumed {fact.unit}"
    if fact.restated_value is not None:
        reason += f"; later restated to {fact.restated_value:,.0f} in {fact.restated_accn}"
    return out | {"status": "verified", "reason": reason}
