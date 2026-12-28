import asyncio
import json
from pathlib import Path

from agents.graph import Claim
from evals import run as ev
from evals.score import score, tally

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


def test_prose_case_needs_a_verified_text_claim_that_mentions_a_key_word():
    case = {"id": "p", "company": ["Apple"], "expect": [{"mentions": ["supplier"], "fiscal_year": 2024}]}
    prose = claim(2024, metric=None).model_copy(update={"text": "Apple depends on Suppliers in Asia"})
    assert score(case, {"claims": [prose]}) == (True, [])
    assert score(case, {"claims": [claim(2024, metric=None)]})[1] == ["missing verified prose FY2024"]
    assert not score(case, {"claims": [prose.model_copy(update={"status": "partial"})]})[0]


def test_tally_counts_failed_claims():
    states = [{"draft": [claim(2024, status="mismatch"), claim(2024, metric=None)], "claims": [claim(2024)]}, {}]
    assert tally(states, "draft") == {"claims": 2, "failed": 1, "numeric": 1, "numeric_failed": 1}
    assert tally(states, "claims")["failed"] == 0


def test_a_verified_claim_with_the_wrong_value_fails():
    case = {"id": "w", "company": ["WMT"], "expect": [{"metric": "revenue", "fiscal_year": 2024, "value": 648125000000}]}
    def says(text):
        return {"claims": [claim(2024, company="WMT").model_copy(update={"text": text})]}
    assert score(case, says("Revenue in fiscal 2024 was $648.1 billion"))[0]
    assert score(case, says("WMT revenue FY2024 = 648,125,000,000 USD"))[0]
    assert not score(case, says("Revenue was $642.6 billion"))[0]


def test_full_run_stops_at_the_quota_and_resumes(monkeypatch, tmp_path):
    class Quota(Exception):
        code = 429

    asked, limit = [], 2

    async def agent(question, on_progress):
        if len(asked) >= limit:
            raise ExceptionGroup("unhandled errors in a TaskGroup", [Quota("429 RESOURCE_EXHAUSTED")])  # as the MCP client does
        asked.append(question)
        return {"claims": [claim(2024), claim(2023)]}
    (tmp_path / "golden.json").write_text("[]")
    (tmp_path / "score.py").write_text("")
    monkeypatch.setattr(ev, "HERE", tmp_path)
    monkeypatch.setattr(ev, "PROGRESS", tmp_path / "progress.json")
    monkeypatch.setattr(ev, "CASES", [APPLE | {"id": i, "question": i} for i in "abc"])
    monkeypatch.setattr(ev, "run", agent)
    assert asyncio.run(ev.main([])) == 2 and not (tmp_path / "results.json").exists()  # the quota is not a wrong answer
    limit = 9
    assert asyncio.run(ev.main([])) == 0 and asked == ["a", "b", "c"]
    assert json.loads((tmp_path / "results.json").read_text())["passed"] == 3
    monkeypatch.setattr(ev, "version", lambda: "new code")
    asyncio.run(ev.main([]))
    assert len(asked) == 6  # old results are not mixed with new code


def test_a_judge_outage_is_not_scored():
    down = claim(2024, status="unverified").model_copy(update={"reason": "check failed: 429 RESOURCE_EXHAUSTED"})
    assert ev.outage_in({"claims": [down]}) and not ev.outage_in({"claims": [claim(2024)]})
