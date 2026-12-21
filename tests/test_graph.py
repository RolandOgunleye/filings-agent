import asyncio

from agents import graph as g


def test_growth_check_uses_claim_precision():
    # 391.035 / 383.285 - 1 = +2.02%
    assert g.growth_check("revenue grew 2%", 391_035, 383_285)[0] == "verified"
    assert g.growth_check("revenue grew 2.0%", 391_035, 383_285)[0] == "verified"
    assert g.growth_check("revenue grew 2.5%", 391_035, 383_285)[0] == "mismatch"
    assert g.growth_check("revenue fell 2%", 391_035, 383_285)[0] == "mismatch"
    assert g.growth_check("revenue declined 3 percent", 97, 100)[0] == "verified"
    assert g.growth_check("revenue was flat", 1, 1)[0] == "unverified"


def test_citations_to_unknown_ids_are_flagged():
    def c(ids):
        return g.Claim(text="x", source_ids=ids, company="AAPL", fiscal_year=2024)
    assert g.bad_citations([c(["a"]), c(["a", "zz"]), c([])], {"a"}) == ["zz", "x"]


def test_numeric_claim_gets_its_xbrl_facts_attached():
    fact = {"metric": "revenue", "cik": 320193, "value": 1, "restated_value": None}
    ev = [{"source_id": "p1", "text": "Item 7"},
          {"source_id": "f24", "fact": fact | {"fiscal_year": 2024}},
          {"source_id": "f23", "fact": fact | {"fiscal_year": 2023}},
          {"source_id": "f22", "fact": fact | {"fiscal_year": 2022}}]
    claim = g.Claim(text="Revenue was $391B", source_ids=["p1"], company="Apple", fiscal_year=2024, metric="revenue")
    assert g.cite_facts(claim, ev).source_ids == ["p1", "f24"]
    growth = claim.model_copy(update={"text": "Revenue grew 2%"})
    assert g.cite_facts(growth, ev).source_ids == ["p1", "f24", "f23"]
    two_companies = ev + [{"source_id": "m24", "fact": fact | {"fiscal_year": 2024, "cik": 789019}}]
    assert g.cite_facts(claim, two_companies).source_ids == ["p1"]  # ambiguous: leave it alone


def test_growth_claim_needs_both_years_cited():
    ev = [{"source_id": "f24", "fact": {"metric": "revenue", "fiscal_year": 2024, "value": 391_035, "restated_value": None}},
          {"source_id": "f23", "fact": {"metric": "revenue", "fiscal_year": 2023, "value": 383_285, "restated_value": None}}]
    claim = g.Claim(text="Revenue grew 2%", source_ids=["f24", "f23"], company="AAPL", fiscal_year=2024, metric="revenue")
    out = asyncio.run(g.check(claim, {}, ev, config=None))
    assert out.status == "verified", out.reason
    one = asyncio.run(g.check(claim.model_copy(update={"source_ids": ["f24"]}), {}, ev, config=None))
    assert one.status == "unverified"


def test_no_subtasks_ends_early():
    assert g.after_planner({"subtasks": []}) == g.END


def _claim(status, **kw):
    return g.Claim(text="t", source_ids=["s"], company="AAPL", fiscal_year=2024, status=status, **kw)


def test_weak_claims_get_one_retry_then_unsupported_are_removed(monkeypatch):
    async def fake_check(c, *a):
        return c
    monkeypatch.setattr(g, "check", fake_check)
    state = {"evidence": [], "claims": [_claim("verified"), _claim("unsupported"), _claim("mismatch")]}

    first = asyncio.run(g.verifier(state, None))
    assert [t.query for t in first["retry_subtasks"]] == ["t"]   # only the unsupported one; mismatch isn't retried
    assert g.after_verifier(first)[0].node == "researcher"

    last = asyncio.run(g.verifier(state | {"verify_rounds": first["verify_rounds"]}, None))
    assert [c.status for c in last["claims"]] == ["verified", "mismatch"]
    assert last["errors"] == ["removed unsupported claim: t"] and g.after_verifier(last) == g.END


def test_growth_retry_fetches_prior_year_too():
    c = _claim("unverified", metric="revenue").model_copy(update={"text": "revenue grew 2%"})
    assert [(t.fiscal_year, t.metrics) for t in g.retry_tasks([c], [])] == [(2024, ["revenue"]), (2023, ["revenue"])]


def test_slow_threaded_progress_callback_does_not_stall_run(monkeypatch):
    """A progress callback that blocks in a thread (like the Postgres store) must not hang the agent."""
    import time

    class FakeClient:
        def __init__(self, server): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *exc): pass

    class FakeGraph:
        async def astream(self, *args, **kwargs):
            yield "updates", {"planner": {"subtasks": [1, 2]}}
            yield "updates", {"synthesizer": {"claims": [1]}}
            yield "values", {"claims": ["ok"]}

    monkeypatch.setattr(g, "Client", FakeClient)
    monkeypatch.setattr(g, "graph", FakeGraph())
    seen = []

    async def slow(msg):
        await asyncio.to_thread(time.sleep, 0.2)
        seen.append(msg)

    state = asyncio.run(asyncio.wait_for(g.run("q", on_progress=slow), timeout=5))
    assert state == {"claims": ["ok"]}
    assert seen == ["planning", "researching 2 sub-tasks", "verifying 1 claims"]


def test_company_names_resolve_to_the_best_candidate_cik():
    calls = []

    class FakeResult:
        is_error = False
        def __init__(self, text):
            self.content = [type("C", (), {"text": text})()]

    class FakeMCP:
        async def call_tool(self, name, args):
            calls.append(args["query"])
            return FakeResult('{"status": "ok", "candidates": [{"cik": 320193, "ticker": "AAPL"}, {"cik": 1418121}]}')

    config = {"configurable": {"mcp": FakeMCP()}}
    assert asyncio.run(g.company_id(config, "Apple Inc.")) == "320193"
    assert asyncio.run(g.company_id(config, "AAPL")) == "AAPL"      # tickers and CIKs skip the lookup
    assert asyncio.run(g.company_id(config, "320193")) == "320193"
    assert calls == ["Apple Inc."]


def test_growth_questions_always_fetch_the_prior_year():
    t = g.SubTask(id="a", company="AAPL", fiscal_year=2024, query="revenue", metrics=["revenue"])
    assert [x.fiscal_year for x in g.add_prior_years("How much did revenue grow?", [t])] == [2024, 2023]
    assert [x.fiscal_year for x in g.add_prior_years("What was revenue?", [t])] == [2024]


def test_facts_the_writer_skipped_become_claims_and_growth_is_computed():
    def fact(y, v):
        return {"source_id": f"f{y}", "text": f"AAPL revenue FY{y} = {v}",
                "fact": {"metric": "revenue", "fiscal_year": y, "cik": 320193, "value": v, "restated_value": None}}
    ev = [fact(2024, 391_035), fact(2023, 383_285)]
    said = [g.Claim(text="revenue was 391,035", source_ids=["f2024"], company="AAPL", fiscal_year=2024, metric="revenue")]
    added = g.fact_claims(ev, said)
    assert sorted(c.text for c in added) == ["AAPL revenue FY2023 = 383285", "revenue changed +2.0% from FY2023 to FY2024"]
    growth = next(c for c in added if "%" in c.text)
    assert g.growth_check(growth.text, 391_035, 383_285)[0] == "verified"
    assert g.facts_for(ev, growth) == {2024: 391_035, 2023: 383_285}
