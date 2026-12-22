import json
from pathlib import Path

from agents.graph import Claim
from evals.score import score

APPLE = {"id": "a", "company": ["AAPL", "Apple", "320193"],
         "expect": [{"metric": "revenue", "fiscal_year": 2024}, {"metric": "revenue", "fiscal_year": 2023}]}


def claim(fy, status="verified", company="Apple", metric="revenue"):
    return Claim(text="x", source_ids=["s"], company=company, fiscal_year=fy, metric=metric, status=status)


def test_passes_when_every_expected_fact_is_verified():
    assert score(APPLE, {"claims": [claim(2024), claim(2023)]}) == (True, [])


def test_unverified_wrong_company_or_missing_facts_fail():
    ok, why = score(APPLE, {"claims": [claim(2024), claim(2023, status="contradicted")]})
    assert not ok and why == ["missing verified revenue FY2023"]
    assert not score(APPLE, {"claims": [claim(2024, company="MSFT"), claim(2023, company="MSFT")]})[0]
    assert not score(APPLE, {"claims": [], "errors": ["Gemini down"]})[0]


def test_no_answer_case_fails_if_anything_is_verified():
    none = APPLE | {"expect": []}
    assert score(none, {"claims": [claim(2050, status="unverified")]}) == (True, [])
    assert not score(none, {"claims": [claim(2050)]})[0]


def test_scores_dict_claims_as_stored_by_the_api():
    assert score(APPLE, {"claims": [claim(2024).model_dump(), claim(2023).model_dump()]})[0]


def test_golden_set_is_well_formed():
    cases = json.loads(Path("evals/golden.json").read_text())
    assert len({c["id"] for c in cases}) == len(cases)
    assert all(c["question"] and c["company"] and isinstance(c["expect"], list) for c in cases)


def test_comparison_and_growth_expectations():
    case = {"id": "c", "company": ["AAPL", "Apple", "320193"],
            "expect": [{"metric": "revenue", "fiscal_year": 2024, "growth": True},
                       {"metric": "revenue", "fiscal_year": 2024, "company": ["MSFT", "789019"]}]}
    growth = claim(2024).model_copy(update={"text": "revenue changed +2.0%"})
    assert score(case, {"claims": [growth, claim(2024, company="789019")]}) == (True, [])
    ok, why = score(case, {"claims": [claim(2024), claim(2024, company="789019")]})
    assert not ok and why == ["missing verified growth revenue FY2024"]
    assert score(case, {"claims": [growth]})[1] == ["missing verified revenue FY2024 for MSFT"]
