import asyncio
import json

from mcp_server import server as s

ROWS = [{"cik": 320193, "ticker": "AAPL", "name": "Apple Inc."},
        {"cik": 1017413, "ticker": "CNQ", "name": "Canadian Natural Resources Ltd"},
        {"cik": 1, "ticker": "APLE", "name": "Apple Hospitality REIT, Inc."}]


class FakeClient:
    async def get(self, url):
        assert url == s.TICKERS
        return json.dumps({str(i): {"cik_str": r["cik"], "ticker": r["ticker"], "title": r["name"]}
                           for i, r in enumerate(ROWS)}).encode()


def test_match_ticker_cik_and_name():
    assert s.match(ROWS, "aapl") == [ROWS[0]]
    assert s.match(ROWS, "0000320193") == [ROWS[0]]
    assert {r["ticker"] for r in s.match(ROWS, "apple")} == {"AAPL", "APLE"}


def test_match_ranks_the_named_company_first_and_never_a_lookalike():
    rows = [{"cik": i, "ticker": t, "name": n} for i, (t, n) in enumerate([
        ("XOM", "ExxonMobil Holdings Corp"), ("COST", "COSTCO WHOLESALE CORP /NEW"), ("KO", "COCA COLA CO"),
        ("CMCSA", "COMCAST CORP"), ("MRSH", "Marsh & McLennan"), ("F", "FORD MOTOR CO"), ("DIS", "Walt Disney Co"),
        ("STE", "STERIS plc"), ("MSFT", "MICROSOFT CORP"), ("FORD", "FORWARD INDUSTRIES, INC.")])]
    best = {"Costco": "COST", "Costco Wholesale Corporation": "COST", "Exxon Mobil Corporation": "XOM", "Exxon": "XOM",
            "The Coca-Cola Company": "KO", "Disney": "DIS", "Micorsoft": "MSFT", "Ford": "F", "FORD": "FORD"}
    assert {q: s.match(rows, q)[0]["ticker"] for q in best} == best
    assert not any(s.match(rows, q) for q in ("Stripe", "Mars", "Zorblax Dynamics", "The Company"))


def test_resolve_name_is_ambiguous_not_guessed():
    r = asyncio.run(s.resolve(FakeClient(), "Apple"))
    assert r["status"] == "not_found" and len(r["candidates"]) == 2
    assert asyncio.run(s.resolve(FakeClient(), "CNQ"))["company"]["cik"] == 1017413


def test_rank_and_paging(monkeypatch):
    ps = [{"id": f"p{i}", "section": "Item 1A", "text": t} for i, t in
          enumerate(["supply chain risk in China", "weather", "China tariffs", "supply chain"])]

    async def fake_sections(client, cik, fy, wanted):
        return {"filing": {"accession": "x"}, "passages": ps}
    monkeypatch.setattr(s, "get_sections", fake_sections)

    first = asyncio.run(s.search_passages(FakeClient(), "AAPL", 2024, "China supply chain", k=2))
    assert [p["id"] for p in first["passages"]] == ["p0", "p3"]
    assert first["truncated"] and first["next_cursor"] == 2 and first["total_matches"] == 3
    rest = asyncio.run(s.search_passages(FakeClient(), "AAPL", 2024, "China supply chain", k=2, cursor=2))
    assert [p["id"] for p in rest["passages"]] == ["p2"] and rest["next_cursor"] is None
    none = asyncio.run(s.search_passages(FakeClient(), "AAPL", 2024, "bitcoin"))
    assert none["status"] == "not_found" and none["available_sections"] == ["Item 1A"]


def test_cik_with_several_share_classes_is_one_company(monkeypatch):
    monkeypatch.setitem(globals(), "ROWS", [{"cik": 1652044, "ticker": t, "name": "Alphabet Inc."} for t in ("GOOGL", "GOOG")])
    assert asyncio.run(s.resolve(FakeClient(), "1652044"))["company"]["ticker"] == "GOOGL"
    assert asyncio.run(s.resolve(FakeClient(), "GOOG"))["company"]["ticker"] == "GOOG"


def test_a_company_needs_proof_from_the_question_or_the_filing(monkeypatch):
    rows = [("GOOGL", "Alphabet Inc."), ("COST", "COSTCO WHOLESALE CORP /NEW"), ("CMCSA", "COMCAST CORP"), ("KO", "COCA COLA CO"),
            ("COKE", "Coca-Cola Consolidated, Inc."), ("GD", "GENERAL DYNAMICS CORP"), ("MCD", "MCDONALDS CORP")]
    monkeypatch.setitem(globals(), "ROWS", [{"cik": i, "ticker": t, "name": n} for i, (t, n) in enumerate(rows, 1)])
    text = {1: "Google Search. " * 10, 4: "We sell Coke. " * 10, 6: "Our competitors include SpaceX."}

    async def fake_sections(client, cik, fy, wanted=None):
        if fy != 2024:
            raise LookupError("no filing")
        return {"passages": [{"text": text[cik]}]}
    monkeypatch.setattr(s, "get_sections", fake_sections)

    def ask(question, name, ticker, fy=2024):
        return asyncio.run(s.confirm(FakeClient(), question, name, ticker, fy)).get("company", {}).get("ticker")
    assert ask("What was Costco's net income?", "Costco's", "CMCSA") == "COST"        # the name beats the model's ticker
    assert ask("What was Costco's net income?", "Costco Wholesale", "COST") == "COST"  # not the question's wording
    assert ask("What was McDonald's revenue?", "McDonald's", "MCD") == "MCD"
    assert ask("GD revenue?", "GD", "GD") == "GD"
    assert ask("What was Google's revenue?", "Google", "GOOGL") == "GOOGL"            # the filing says so
    assert ask("What was Google's revenue?", "Google", "GOOGL", 2050) is None
    assert ask("What was Coke's revenue?", "Coke", "KO") == "KO"                      # not the ticker COKE
    assert ask("What was Zorblax Dynamics' net income?", "Zorblax Dynamics", "GD") is None
    assert ask("What was Zorblax Dynamics' net income?", "General Dynamics", "GD") is None
    assert ask("What was SpaceX's revenue?", "SpaceX", "GD") is None                  # a competitor, named once
    assert ask("What was the revenue last year?", "the company", "GD") is None
