import asyncio
import json

import httpx
import pytest

from mcp_server import sections as s
from mcp_server.edgar_client import EdgarClient

BODY = "Real content sentence. " * 60  # longer than STUB_MAX


def test_html_to_text_drops_hidden_xbrl_and_decodes_cp1252():
    html = "<div><ix:header>hidden 123</ix:header></div><p>Management\x92s view</p>".encode("latin-1")
    assert s.html_to_text(html) == "Management’s view"


def test_split_10k_skips_toc():
    text = f"Item 1A. Risk Factors 12\nItem 7. MD&A 30\nItem 1A. Risk Factors\n{BODY}\nItem 7. MD&A\n{BODY}"
    secs = s.split_10k(text)
    assert secs["1A"].startswith("Risk Factors\nReal content")
    assert set(secs) == {"1A", "7"}


def test_cross_reference_mid_line_is_not_a_heading():
    secs = s.split_10k(f"Item 7. MD&A\nAs discussed in Item 1A above, {BODY}")
    assert set(secs) == {"7"}


def test_stub_detection_and_target():
    proxy = "The information required by this Item is incorporated herein by reference to the 2025 Proxy Statement."
    assert s.is_stub(proxy) and s.stub_target(proxy) == "proxy"
    assert s.stub_target("Incorporated by reference to Exhibit 13.") == "EX-13"
    assert s.is_stub("Not applicable.") and s.stub_target("Not applicable.") is None
    assert not s.is_stub(BODY + " incorporated by reference")


def test_split_headings_longest_wins_and_normalizes_apostrophe():
    text = f"Risk Factors\nManagement’s Discussion and Analysis\nRisk Factors\n{BODY}\nManagement's Discussion and Analysis\nshort"
    secs = s.split_headings(text, s.SECTIONS_40F)
    assert secs["Risk Factors"].startswith("Real content")
    assert "Management's Discussion and Analysis" in secs


def test_extract_proxy_stops_at_next_part_iii_heading():
    text = "Executive Compensation\ncomp text\nFees Paid to Auditors\nfees text\nRelated Party Policy\nrp text"
    assert s.extract_proxy(text, "14") == "fees text"
    assert s.extract_proxy("nothing relevant", "12") is None


def test_passage_ids_stable_and_unique():
    f = s.Filing(1, "10-K", "0000000001-24-000001", "2024-12-31", "2025-02-01", "https://x/a.htm")
    a = s.passages("Same para.\n12\nSame  para.\nOther.", "Item 7", f, f.url)
    b = s.passages("Intro added.\nSame para.\nSame para.\nOther.", "Item 7", f, f.url)
    assert [p.text for p in a] == ["Same para.", "Same  para.", "Other."]  # page number dropped
    assert len({p.id for p in a}) == 3
    assert {p.id for p in a} <= {p.id for p in b}  # inserting a paragraph doesn't move other ids


def test_parse_index():
    html = """<table class="tableFile"><tr><th>Seq</th></tr>
    <tr><td>1</td><td>Annual report</td><td><a href="/ix?doc=/Archives/edgar/data/1/2/a.htm">a.htm</a></td><td>10-K</td><td>9</td></tr>
    <tr><td>2</td><td>EX-13</td><td><a href="/Archives/edgar/data/1/2/ex13.htm">ex13.htm</a></td><td>EX-13</td><td>9</td></tr></table>"""
    rows = s.parse_index(html)
    assert rows[0] == {"description": "Annual report", "type": "10-K", "url": "https://www.sec.gov/Archives/edgar/data/1/2/a.htm"}
    assert rows[1]["type"] == "EX-13"


def test_get_sections_follows_proxy_stub_one_hop(tmp_path):
    sub = {"filings": {"recent": {
        "form": ["DEF 14A", "10-K"], "accessionNumber": ["0000000001-25-000002", "0000000001-25-000001"],
        "reportDate": ["", "2024-12-31"], "filingDate": ["2025-03-01", "2025-02-01"],
        "primaryDocument": ["proxy.htm", "tenk.htm"]}}}
    stub = "The information required is incorporated by reference to our Proxy Statement."
    pages = {
        "/submissions/CIK0000000001.json": json.dumps(sub),
        "/tenk.htm": f"<p>Item 1A. Risk Factors</p><p>{BODY}</p><p>Item 11. Executive Compensation</p><p>{stub}</p>",
        "/proxy.htm": "<p>Executive Compensation</p><p>We pay people.</p><p>Fees Paid to Auditors</p><p>x</p>",
    }

    def handler(req):
        return httpx.Response(200, text=next(v for k, v in pages.items() if req.url.path.endswith(k)))

    async def run():
        c = EdgarClient(str(tmp_path / "c.sqlite"), user_agent="Test test@example.com")
        c.http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            return await s.get_sections(c, 1, 2024)
        finally:
            await c.aclose()
    r = asyncio.run(run())
    item11 = [p for p in r["passages"] if p["section"] == "Item 11"]
    assert [p["text"] for p in item11] == ["We pay people."]
    assert item11[0]["form"] == "DEF 14A" and item11[0]["url"].endswith("proxy.htm")
    assert r["filing"]["form"] == "10-K"


def test_years_before_a_reorganisation_come_from_the_predecessor(monkeypatch):
    async def rows(client, cik):
        if cik == 34088:
            yield {"form": "10-K", "reportDate": "2024-12-31", "filingDate": "2025-02-19", "accessionNumber": "a-1", "primaryDocument": "x.htm"}
    monkeypatch.setattr("mcp_server.sections._filing_rows", rows)
    assert asyncio.run(s.find_annual(None, 2115436, 2024)).cik == 34088
    with pytest.raises(LookupError):
        asyncio.run(s.find_annual(None, 2115436, 2019))
