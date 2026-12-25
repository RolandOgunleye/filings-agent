from mcp_server import xbrl as x

A23, A24, A25 = "0000000001-23-000001", "0000000001-24-000001", "0000000001-25-000001"


def row(val, accn, filed, end, start=None, form="10-K"):
    r = {"val": val, "accn": accn, "filed": filed, "end": end, "form": form}
    return r | ({"start": start} if start else {})


FACTS = {"facts": {
    "us-gaap": {
        # Old concept used for FY2022 only; new concept from FY2023 on
        "Revenues": {"units": {"USD": [row(300e9, "0000000001-22-000001", "2022-10-28", "2022-09-24", "2021-09-26")]}},
        "RevenueFromContractWithCustomerExcludingAssessedTax": {"units": {"USD": [
            row(383_285e6, A23, "2023-11-03", "2023-09-30", "2022-09-25"),
            row(90e9, A23, "2023-11-03", "2023-09-30", "2023-07-02"),                  # Q4 inside the 10-K
            row(290e9, A23, "2023-11-03", "2023-07-01", "2022-09-25"),                  # nine months YTD
            row(383_285e6, A24, "2024-11-01", "2023-09-30", "2022-09-25"),              # comparative, same value
            row(383_000e6, A25, "2025-10-31", "2023-09-30", "2022-09-25"),              # restated later
            row(391_035e6, A24, "2024-11-01", "2024-09-28", "2023-10-01"),
        ]}},
        "Assets": {"units": {"USD": [row(364_980e6, A24, "2024-11-01", "2024-09-28")]}},
    },
}}

CAD_FACTS = {"facts": {"ifrs-full": {"Revenue": {"units": {"CAD": [
    row(41_000e6, "0000000002-25-000001", "2025-03-20", "2024-12-31", "2024-01-01", form="40-F"),
]}}}}}


def test_annual_only_excludes_quarter_and_ytd():
    f = x.find_fact(FACTS, "revenue", "2023-09-30", A23)
    assert f.value == 383_285e6 and f.concept == "RevenueFromContractWithCustomerExcludingAssessedTax"


def test_comparative_in_later_filing_matches_cited_filing_and_flags_restatement():
    f = x.find_fact(FACTS, "revenue", "2023-09-30", A24)
    assert f.accn == A24 and f.value == 383_285e6
    assert f.restated_value == 383_000e6 and f.restated_accn == A25


def test_latest_without_accn_and_concept_change_across_years():
    assert x.find_fact(FACTS, "revenue", "2023-09-30").accn == A25
    assert x.find_fact(FACTS, "revenue", "2022-09-24").concept == "Revenues"


def test_instant_metric_and_missing_filing():
    assert x.find_fact(FACTS, "total_assets", "2024-09-28").value == 364_980e6
    assert x.find_fact(FACTS, "revenue", "2024-09-28", A23) is None


def test_parse_amount_scales_signs_and_tolerance():
    a = x.parse_amount("revenue of $391.0 billion")
    assert a.value == 391e9 and a.currency is None and abs(a.tolerance - 0.05e9) < 1
    assert x.parse_amount("391,035 million").value == 391_035e6
    assert x.parse_amount("US$391.0B").currency == "USD"
    assert x.parse_amount("a loss of (1,234) million").value == -1_234e6
    assert x.parse_amount("C$41.0 billion").currency == "CAD"
    assert x.parse_amount("no figure here") is None


def test_verify_rounding_edge():
    assert x.verify(FACTS, "$391.0 billion", "revenue", "2024-09-28", A24)["status"] == "verified"
    assert x.verify(FACTS, "$391.04 billion", "revenue", "2024-09-28", A24)["status"] == "verified"
    assert x.verify(FACTS, "$391.1 billion", "revenue", "2024-09-28", A24)["status"] == "mismatch"


def test_verify_currency_and_unverified_paths():
    assert x.verify(CAD_FACTS, "US$41.0 billion", "revenue", "2024-12-31", "0000000002-25-000001")["status"] == "mismatch"
    ok = x.verify(CAD_FACTS, "C$41.0 billion", "revenue", "2024-12-31", "0000000002-25-000001")
    assert ok["status"] == "verified" and ok["fact"].taxonomy == "ifrs-full"
    assert x.verify(FACTS, "46%", "gross_margin", "2024-09-28", A24)["status"] == "unverified"
    assert x.verify(FACTS, "$391.0 billion", "revenue", "2024-09-28", A23)["status"] == "unverified"


def test_percentage_claim_is_unverified_not_mismatch():
    for claim in ("revenue grew 2%", "revenue rose 2 percent"):
        r = x.verify(FACTS, claim, "revenue", "2024-09-28", A24)
        assert r["status"] == "unverified", claim


def test_years_are_not_amounts():
    assert x.parse_amount("Apple's revenue in FY2024 was 391,035,000,000 USD.").value == 391_035e6
    assert x.parse_amount("In 2024 revenue was $391.0 billion").value == 391e9
    assert x.parse_amount("FY2024") is None


def test_total_revenue_wins_over_contract_revenue_in_the_same_filing():
    def one(v):
        return {"units": {"USD": [row(v, "0000000009-24-000001", "2024-03-15", "2024-01-31", "2023-02-01")]}}
    facts = {"facts": {"us-gaap": {"RevenueFromContractWithCustomerExcludingAssessedTax": one(642_637e6), "Revenues": one(648_125e6)}}}
    assert x.find_fact(facts, "revenue", "2024-01-31").value == 648_125e6  # Walmart: net sales plus membership income


def test_prior_value_comes_from_the_same_filing():
    assert x.find_fact(FACTS, "revenue", "2024-09-28", A24).prior_value == 383_285e6  # not the 383,000 restated later
    assert x.find_fact(FACTS, "revenue", "2023-09-30", A23).prior_value is None
