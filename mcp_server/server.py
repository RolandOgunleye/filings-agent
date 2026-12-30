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
LEGAL = {"the", "inc", "corp", "corporation", "co", "company", "ltd", "limited", "plc"}
# Mentions in an annual report that make a name the company's own. Measured on FY2024 filings: own brands 18 (Coke)
# to 289 (Google), other companies 0 to 6 (Huawei in Qualcomm's). SpaceX is named once by Boeing, Tesla and Rocket Lab
OWN_NAME = 10
STOP = {"the", "a", "an", "of", "and", "in", "to", "for", "is", "what", "how", "on"}


async def companies(client: EdgarClient) -> list[dict]:
    """[{cik, ticker, name}]; the client caches it for an hour."""
    rows = json.loads(await client.get(TICKERS)).values()
    return [{"cik": r["cik_str"], "ticker": r["ticker"], "name": r["title"]} for r in rows]


def _name(text: str) -> list[str]:
    """A company name's words without the legal form: 'The Coca-Cola Company' and 'COCA COLA CO' are equal."""
    return [w for w in re.findall(r"[a-z0-9]+", re.sub("['\u2019]", "", text.lower())) if w not in LEGAL]


def match(rows: list[dict], query: str, limit: int = 5) -> list[dict]:
    """Best first: callers may take the first hit. Ties keep the SEC's order, largest company first."""
    q = query.strip()
    if q.isdigit():
        return [r for r in rows if r["cik"] == int(q)] or [{"cik": int(q), "ticker": None, "name": None}]
    exact = [r for r in rows if r["ticker"].upper() == q.upper()]
    want = _name(q)
    if not want:
        return exact
    named = [(r, _name(r["name"])) for r in rows]
    starts = [r for r, n in named if n[:len(want)] == want]
    if exact and not (q.istitle() and starts):  # "Ford" is Ford Motor, not the ticker FORD of another company
        return exact
    joined = "".join(want)
    if len(joined) >= 5:  # "Exxon Mobil" = "ExxonMobil"; shorter ones hit unrelated names (Mars, Marsh)
        starts += [r for r, n in named if "".join(n).startswith(joined) and r not in starts]
    inside = [r for r, n in named if f" {' '.join(want)} " in f" {' '.join(n)} " and r not in starts]
    if hits := starts + inside:
        return hits[:limit]
    # typos only: at a lower cutoff Costco becomes Comcast, and private companies become listed ones
    names = {" ".join(n): r for r, n in reversed(named)}
    return [names[n] for n in difflib.get_close_matches(" ".join(want), names, n=limit, cutoff=0.85)]


async def resolve(client: EdgarClient, company: str) -> dict:
    """{'company': {...}} for a ticker or CIK; a name gets not_found with candidates so the agent picks."""
    q = company.strip()
    hits = match(await companies(client), q)
    # dual-class companies have several tickers for one CIK (GOOGL, GOOG): still one company
    if len({h["cik"] for h in hits}) == 1 and (q.isdigit() or hits[0]["ticker"].upper() == q.upper()):
        return {"company": hits[0]}
    return {"status": "not_found", "candidates": hits,
            "reason": f"{company!r} is not an exact ticker or CIK; pick a candidate and pass its cik"}


def _mentioned(name: str, text: str) -> bool:
    want = _name(name)
    for t in (text, re.sub("['\u2019]s\\b", "", text)):  # "McDonald's" is a name, "Apple's" a possessive
        have = _name(t)
        if want and (f" {' '.join(want)} " in f" {' '.join(have)} " or len("".join(want)) >= 5 and "".join(want) in "".join(have)):
            return True
    return False


async def confirm(client: EdgarClient, question: str, name: str, ticker: str, fiscal_year: int) -> dict:
    """{'status': 'ok', 'company'} only with proof that the question is about it: a model asked about an
    unknown company makes up a real ticker, and every number checked after that is right for the wrong company."""
    rows = await companies(client)
    name = re.sub("['\u2019]s?$", "", name.strip())
    hits, guess = match(rows, name), match(rows, ticker)[:1]
    if _mentioned(name, question):
        # "Coke" is also the ticker of a bottler, so a nickname that only matches a ticker needs the filing's proof
        if hits and not (name.istitle() and not _mentioned(name, hits[0]["name"] or "")):
            return {"status": "ok", "company": hits[0]}
        try:  # "Google" is not Alphabet's SEC name, but its annual report uses it
            word = re.compile(rf"\b{re.escape(name)}\b", re.I)
            if guess and sum(len(word.findall(p["text"])) for p in
                             (await get_sections(client, guess[0]["cik"], fiscal_year))["passages"]) >= OWN_NAME:
                return {"status": "ok", "company": guess[0]}
        except LookupError:
            pass  # no filing, no proof
    elif guess and any(_mentioned(w, question) for w in [guess[0]["ticker"] or "", *_name(guess[0]["name"] or "")[:1]]):
        return {"status": "ok", "company": guess[0]}  # the model wrote the name its own way
    return {"status": "not_found", "reason": f"couldn't confirm that {ticker!r} is {name!r} from the question"}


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
    # f.cik: the filing may belong to the company's predecessor
    return {"company": co | {"cik": f.cik}, "filing": asdict(f)}, f, await xbrl.company_facts(client, f.cik)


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
async def confirm_company(question: str, name: str, ticker: str, fiscal_year: int, ctx: Context) -> dict:
    """The company a question is about, with proof. name = the company as the question writes it, ticker = your guess.
    not_found means the guess has no support in the question, the SEC's company list or that year's annual filing."""
    return await confirm(_client(ctx), question, name, ticker, fiscal_year)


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
