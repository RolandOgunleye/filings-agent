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
