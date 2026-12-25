"""MCP server: resolve companies, read cited passages, look up and verify XBRL facts."""
import difflib
import json
import re
from contextlib import asynccontextmanager
from dataclasses import asdict

from mcp.server.mcpserver import Context, MCPServer

from mcp_server import xbrl
from mcp_server.edgar_client import EdgarClient
from mcp_server.sections import find_annual, get_sections

TICKERS = "https://www.sec.gov/files/company_tickers.json"
STOP = {"the", "a", "an", "of", "and", "in", "to", "for", "is", "what", "how", "on"}


async def companies(client: EdgarClient) -> list[dict]:
    """[{cik, ticker, name}]; the client caches it for an hour."""
    rows = json.loads(await client.get(TICKERS)).values()
    return [{"cik": r["cik_str"], "ticker": r["ticker"], "name": r["title"]} for r in rows]


def match(rows: list[dict], query: str, limit: int = 5) -> list[dict]:
    q = query.strip()
    if q.isdigit():
        return [r for r in rows if r["cik"] == int(q)] or [{"cik": int(q), "ticker": None, "name": None}]
    exact = [r for r in rows if r["ticker"].upper() == q.upper()]
    if exact:
        return exact
    # shortcut: stdlib difflib + substring; switch to rapidfuzz if names rank badly
    names = {r["name"].lower(): r for r in rows}
    hits = [names[n] for n in difflib.get_close_matches(q.lower(), names, n=limit, cutoff=0.6)]
    hits += [r for r in rows if q.lower() in r["name"].lower() and r not in hits]
    return hits[:limit]


async def resolve(client: EdgarClient, company: str) -> dict:
    """{'company': {...}} for a ticker or CIK; a name gets not_found with candidates so the agent picks."""
    q = company.strip()
    hits = match(await companies(client), q)
    # dual-class companies have several tickers for one CIK (GOOGL, GOOG): still one company
    if len({h["cik"] for h in hits}) == 1 and (q.isdigit() or hits[0]["ticker"].upper() == q.upper()):
        return {"company": hits[0]}
    return {"status": "not_found", "candidates": hits,
            "reason": f"{company!r} is not an exact ticker or CIK; pick a candidate and pass its cik"}


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower())) - STOP


def rank(passages: list[dict], query: str) -> list[dict]:
    # shortcut: keyword overlap; move to BM25 or embeddings if relevant passages get missed
    q = _words(query)
    scored = [(len(q & _words(p["text"])), i, p) for i, p in enumerate(passages)]
    return [p for s, _, p in sorted(scored, key=lambda t: (-t[0], t[1])) if s > 0]


async def search_passages(client, company, fiscal_year, query, sections=None, k=8, cursor=0) -> dict:
    r = await resolve(client, company)
    if "company" not in r:
        return r
    co = r["company"]
    try:
        got = await get_sections(client, co["cik"], fiscal_year, set(sections) if sections else None)
    except LookupError as e:
        return {"status": "not_found", "company": co, "reason": str(e)}
    hits = rank(got["passages"], query)
    page = hits[cursor:cursor + k]
    if not page:
        return {"status": "not_found", "company": co, "filing": got["filing"],
                "reason": f"no passage matches {query!r} in {sections or 'any section'}",
                "available_sections": sorted({p["section"] for p in got["passages"]})}
    more = cursor + k < len(hits)
    return {"status": "ok", "company": co, "filing": got["filing"], "passages": page,
            "total_matches": len(hits), "truncated": more, "next_cursor": cursor + k if more else None}


async def _annual_facts(client, company, fiscal_year):
    """(base response, filing, companyfacts); filing is None when base is already a not_found."""
    r = await resolve(client, company)
    if "company" not in r:
        return r, None, None
    co = r["company"]
    try:
        f = await find_annual(client, co["cik"], fiscal_year)
    except LookupError as e:
        return {"status": "not_found", "company": co, "reason": str(e)}, None, None
    return {"company": co, "filing": asdict(f)}, f, await xbrl.company_facts(client, co["cik"])


async def lookup_fact(client, company, metric, fiscal_year) -> dict:
    if metric not in xbrl.METRICS:
        raise ValueError(f"unknown metric {metric!r}; use one of {sorted(xbrl.METRICS)}")
    base, f, facts = await _annual_facts(client, company, fiscal_year)
    if f is None:
        return base
    fact = xbrl.find_fact(facts, metric, f.report_date, f.accession)
    if fact is None:
        return base | {"status": "not_found",
                       "reason": f"no {metric} fact for period ending {f.report_date} in {f.accession}"}
    return base | {"status": "ok", "fact": asdict(fact)}


async def verify_claim(client, company, metric, fiscal_year, claim) -> dict:
    base, f, facts = await _annual_facts(client, company, fiscal_year)
    if f is None:
        return base
    out = xbrl.verify(facts, claim, metric, f.report_date, f.accession)
    if "fact" in out:
        out["fact"] = asdict(out["fact"])
    return base | out


# ---------- MCP wiring ----------

@asynccontextmanager
async def lifespan(_server):
    client = EdgarClient()  # one client = one rate limiter and one cache shared by every tool call
    try:
        yield client
    finally:
        await client.aclose()


mcp = MCPServer("sec-filings", lifespan=lifespan,
                instructions="Answer only from SEC filings. Cite passage ids; check every number with check_claim.")


def _client(ctx: Context) -> EdgarClient:
    return ctx.request_context.lifespan_context


@mcp.tool()
async def resolve_company(query: str, ctx: Context) -> dict:
    """Find companies by ticker, CIK or name. Returns candidates; pass the chosen cik to the other tools."""
    hits = match(await companies(_client(ctx)), query)
    return {"status": "ok" if hits else "not_found", "candidates": hits}


@mcp.tool()
async def get_passages(company: str, fiscal_year: int, query: str, ctx: Context,
                       sections: list[str] | None = None, k: int = 8, cursor: int = 0) -> dict:
    """Top-k passages from the 10-K or 40-F for fiscal_year that match query. company = ticker or CIK.
    sections: 10-K item numbers like ["1A", "7"], or 40-F heading words. Cite each passage by its id;
    pass next_cursor back as cursor for more."""
    return await search_passages(_client(ctx), company, fiscal_year, query, sections, min(k, 25), max(cursor, 0))


@mcp.tool(description="The XBRL value of a metric as reported in that fiscal year's annual filing. "
                      f"company = ticker or CIK. metric: one of {', '.join(xbrl.METRICS)}.")
async def get_fact(company: str, metric: str, fiscal_year: int, ctx: Context) -> dict:
    return await lookup_fact(_client(ctx), company, metric, fiscal_year)


@mcp.tool()
async def check_claim(company: str, metric: str, fiscal_year: int, claim: str, ctx: Context) -> dict:
    """Check a quoted number (e.g. "revenue was $391.0 billion") against that fiscal year's annual filing.
    status: verified | mismatch | unverified, with the reason."""
    return await verify_claim(_client(ctx), company, metric, fiscal_year, claim)


if __name__ == "__main__":
    mcp.run()
