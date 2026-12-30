"""LangGraph research agent: planner -> parallel researchers -> synthesizer -> verifier.

Tools only fetch evidence (through the MCP server, a separate process). This graph interprets
the question and claims; all arithmetic is plain Python, never the model.
"""
import asyncio
import json
import operator
import os
import re
import sys
import time
from contextvars import ContextVar
from typing import Annotated, Literal, TypedDict

import httpx
from google import genai
from google.genai import types
from langgraph.graph import END, START, StateGraph
from langgraph.types import Send
from langsmith import traceable
from mcp import StdioServerParameters
from mcp.client import Client
from pydantic import BaseModel, Field

from mcp_server.xbrl import METRICS, missing_numbers, named_metrics, parse_amount, states_total

# ollama (default): local, free, no rate limits. gemini: free tier, 20 requests/day on the writer model
PROVIDER = os.environ.get("LLM_PROVIDER", "ollama")
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
_DEFAULTS = {"ollama": ("qwen3:4b", "gemma3:4b"), "gemini": ("gemini-4-hydrogen", "gemini-3.5-flash-lite")}
WRITER = os.environ.get("WRITER_MODEL", _DEFAULTS[PROVIDER][0])  # planner + synthesizer
JUDGE = os.environ.get("JUDGE_MODEL", _DEFAULTS[PROVIDER][1])    # a different model grades the writer's claims
FALLBACK = os.environ.get("LLM_FALLBACK")  # optional second provider; opt-in because it sends questions there
FALLBACK_MODELS = _DEFAULTS[FALLBACK] if FALLBACK else None

Metric = Literal[tuple(METRICS)]


# ---------- state ----------

class SubTask(BaseModel):
    id: str
    company_name: str = Field(description="The company exactly as the question writes it, e.g. Google")
    company: str = Field(description="Ticker (e.g. AAPL) or CIK. Never a company name.")
    fiscal_year: int
    query: str = Field(description="Words to search the annual filing for")
    metrics: list[Metric] = Field(default_factory=list)


class Plan(BaseModel):
    subtasks: list[SubTask]
    need_more_detail: str | None = Field(None, description="Set instead of subtasks when the question is unclear")


class Claim(BaseModel):
    text: str
    source_ids: list[str]
    company: str
    fiscal_year: int
    metric: Metric | None = Field(None, description="Set when the claim quotes a number for a metric")
    status: str = "pending"
    reason: str = ""


class Report(BaseModel):
    claims: list[Claim]


class State(TypedDict, total=False):
    question: str
    subtasks: list[SubTask]
    note: str
    evidence: Annotated[list[dict], operator.add]
    errors: Annotated[list[str], operator.add]
    claims: list[Claim]
    draft: list[Claim]  # the writer's own first-round claims with their check results, for the evals
    verify_rounds: int
    retry_subtasks: list[SubTask]


_llm = None
usage: ContextVar[dict | None] = ContextVar("usage", default=None)  # the caller sets {"input": 0, "output": 0} to count tokens
_failures: list[float] = []  # when the main provider failed recently


def count_tokens(tokens_in: int | None, tokens_out: int | None):
    if (u := usage.get()) is not None:
        u["input"] += tokens_in or 0
        u["output"] += tokens_out or 0


@traceable(run_type="llm")  # no-op unless LANGSMITH_TRACING=true
async def ask(model: str, schema, prompt: str):
    if not FALLBACK:
        return await ask_provider(PROVIDER, model, schema, prompt)
    # circuit breaker: after 5 failures in 60s skip the main provider until they age out
    _failures[:] = [t for t in _failures if time.monotonic() - t < 60]
    if len(_failures) < 5:
        try:
            return await ask_provider(PROVIDER, model, schema, prompt)
        except Exception as e:  # noqa: BLE001 — any provider failure means: try the other one
            _failures.append(time.monotonic())
            print(f"{PROVIDER} failed, using {FALLBACK}: {e!r}", file=sys.stderr)
    return await ask_provider(FALLBACK, FALLBACK_MODELS[0 if model == WRITER else 1], schema, prompt)


async def ask_provider(provider: str, model: str, schema, prompt: str):
    return await (ask_ollama if provider == "ollama" else ask_gemini)(model, schema, prompt)


async def ask_gemini(model: str, schema, prompt: str):
    global _llm
    # reads GEMINI_API_KEY; created on first use so tests need no key. Free tier often returns 429/503: back off and retry
    _llm = _llm or genai.Client(http_options=types.HttpOptions(timeout=120_000, retry_options=types.HttpRetryOptions(
        attempts=6, initial_delay=2, max_delay=60, http_status_codes=[429, 500, 503, 504])))
    r = await _llm.aio.models.generate_content(
        model=model, contents=prompt,
        config=types.GenerateContentConfig(response_mime_type="application/json", response_schema=schema))
    if m := r.usage_metadata:
        count_tokens(m.prompt_token_count, (m.total_token_count or 0) - (m.prompt_token_count or 0))  # output includes thinking
    if not isinstance(r.parsed, schema):
        raise RuntimeError(f"{model} returned no valid {schema.__name__}: {(r.text or '')[:200]}")
    return r.parsed


async def ask_ollama(model: str, schema, prompt: str):
    # format = the JSON schema: Ollama constrains decoding to it, like Gemini's response_schema
    # num_ctx: Ollama's 4k default silently cuts the synthesizer's evidence; 16k still fits a 4b model on a 6 GB GPU
    async with httpx.AsyncClient(timeout=600) as http:  # local models on a laptop GPU are slow, not stuck
        r = await http.post(f"{OLLAMA_URL}/api/chat", json={
            "model": model, "messages": [{"role": "user", "content": prompt}], "stream": False,
            "format": schema.model_json_schema(), "think": False, "options": {"temperature": 0, "num_ctx": 16384}})
    r.raise_for_status()
    count_tokens(r.json().get("prompt_eval_count"), r.json().get("eval_count"))
    try:
        return schema.model_validate_json(r.json()["message"]["content"])
    except ValueError as e:
        raise RuntimeError(f"{model} returned no valid {schema.__name__}: {e}") from e


@traceable(run_type="tool")
async def call(config, name: str, args: dict) -> dict:
    """One MCP tool call; returns the tool's JSON."""
    r = await config["configurable"]["mcp"].call_tool(name, args)
    text = r.content[0].text if r.content else ""
    if r.is_error:
        raise RuntimeError(f"{name}: {text}")
    return json.loads(text)


# ---------- nodes ----------

async def planner(state: State):
    plan = await ask(WRITER, Plan, (
        "Split this analyst question about SEC annual filings into 1-6 research sub-tasks.\n"
        f"Metrics with XBRL data: {', '.join(METRICS)}. For growth questions, add a sub-task for the prior year.\n"
        "Use tickers for company, and copy company_name from the question. If the company or period can't be worked out, leave subtasks empty and say what's missing.\n\n"
        f"Question: {state['question']}"))
    named = named_metrics(state["question"])  # small models plan "find Apple's revenue" and leave metrics empty
    tasks = [t.model_copy(update={"metrics": list(dict.fromkeys([*t.metrics, *named]))}) for t in plan.subtasks[:6]]
    return {"subtasks": add_prior_years(state["question"], tasks), "note": plan.need_more_detail or ""}


GROWTH = re.compile(r"\b(grow|growth|grew|chang\w*|increas\w*|decreas\w*|declin\w*|compar\w*)\b", re.I)


def add_prior_years(question: str, tasks: list[SubTask]) -> list[SubTask]:
    """Growth needs last year too; small models forget the prompt's rule, so enforce it here."""
    if not GROWTH.search(question):
        return tasks
    have = {(t.company, t.fiscal_year) for t in tasks}
    return tasks + [t.model_copy(update={"id": f"{t.id}-prior", "fiscal_year": t.fiscal_year - 1})
                    for t in tasks if t.metrics and (t.company, t.fiscal_year - 1) not in have]


async def researcher(state: dict, config):
    t: SubTask = state["subtask"]
    ev, errs = [], []
    if "question" in state:  # not on a retry: those use the CIK of evidence that was confirmed here
        try:
            r = await call(config, "confirm_company", {"question": state["question"], "name": t.company_name, "ticker": t.company,
                                                       "fiscal_year": t.fiscal_year})
        except Exception as e:
            r = {"reason": str(e)}
        if r.get("status") != "ok":  # no evidence at all: numbers for the wrong company would pass every later check
            return {"evidence": [], "errors": [f"{t.id} company: {r.get('reason')}"]}
        t = t.model_copy(update={"company": str(r["company"]["cik"])})
    try:
        r = await call(config, "get_passages", {"company": t.company, "fiscal_year": t.fiscal_year, "query": t.query, "k": 6})
        if r.get("status") == "ok":
            ev += [{"source_id": p["id"], "text": p["text"], "url": p["url"], "cik": r["company"]["cik"],
                    "company": r["company"]["name"]} for p in r["passages"]]
        else:
            errs.append(f"{t.id} passages: {r.get('reason')}")
    except Exception as e:  # one failed tool must never crash the graph
        errs.append(f"{t.id} passages: {e}")
    for m in t.metrics:
        try:
            r = await call(config, "get_fact", {"company": t.company, "metric": m, "fiscal_year": t.fiscal_year})
            if r.get("status") != "ok":
                errs.append(f"{t.id} {m}: {r.get('reason')}")
                continue
            f = r["fact"]
            ev.append({"source_id": f"xbrl:{f['accn']}:{m}:{f['end']}", "fact": f | {"fiscal_year": t.fiscal_year, "cik": r["company"]["cik"]},
                       "text": f"{r['company']['ticker'] or t.company} {m} FY{t.fiscal_year} = {f['value']:,.0f} {f['unit']}",
                       "url": r["filing"]["url"], "company": r["company"]["name"]})
        except Exception as e:
            errs.append(f"{t.id} {m}: {e}")
    return {"evidence": ev, "errors": errs}


def cite_facts(c: Claim, evidence: list[dict]) -> Claim:
    """Attach the XBRL facts a numeric claim needs; the writer model sometimes cites only the prose passage."""
    if not c.metric:
        return c
    years = {c.fiscal_year, c.fiscal_year - 1} if PCT.search(c.text) else {c.fiscal_year}
    found = {e["source_id"]: e["fact"]["cik"] for e in evidence
             if (f := e.get("fact")) and f["metric"] == c.metric and f["fiscal_year"] in years}
    if len(set(found.values())) != 1:  # none, or several companies: can't tell which one the claim means
        return c
    return c.model_copy(update={"source_ids": list(dict.fromkeys(c.source_ids + list(found)))})


def bad_citations(claims: list[Claim], ids: set[str]) -> list[str]:
    return [s for c in claims for s in c.source_ids if s not in ids] + [c.text for c in claims if not c.source_ids]


async def synthesizer(state: State):
    if not state.get("evidence"):
        return {"claims": [], "errors": ["no evidence found; nothing to report"]}
    unique = {e["source_id"]: e for e in state["evidence"]}  # retries can fetch the same passage again
    ids = set(unique)
    evidence = "\n".join(f"[{e['source_id']}] {e['text'][:1500]}" for e in unique.values())
    prompt = (f"Question: {state['question']}\n\nEvidence:\n{evidence}\n\n"
              "Answer as a list of claims. Each claim cites only ids from the evidence above. "
              "Put at most one number in each claim. Quote numbers as the evidence gives them; "
              "state growth as a percentage and cite both years' facts.")
    report = await ask(WRITER, Report, prompt)
    if bad := bad_citations(report.claims, ids):  # one retry, then drop what still cites nothing real
        report = await ask(WRITER, Report, prompt + f"\n\nYour last answer cited ids that don't exist: {bad[:10]}. Use only listed ids.")
    keep = [cite_facts(c, state["evidence"]) for c in report.claims if c.source_ids and all(s in ids for s in c.source_ids)]
    dropped = len(report.claims) - len(keep)
    keep += fact_claims(state["evidence"], keep)
    return {"claims": keep, "errors": [f"dropped {dropped} claim(s) citing unknown sources"] if dropped else []}


def fact_claims(evidence: list[dict], claims: list[Claim]) -> list[Claim]:
    """Claims built straight from fetched XBRL facts the writer left out, plus growth computed here
    when both years are there. The writer still adds the prose; numbers never depend on it."""
    facts = {(f["metric"], f["fiscal_year"], str(f["cik"])): e for e in evidence if (f := e.get("fact"))}
    said = {(c.metric, c.fiscal_year, bool(PCT.search(c.text))) for c in claims}
    out = []
    for (m, y, cik), e in facts.items():
        if (m, y, False) not in said:
            out.append(Claim(text=e["text"], source_ids=[e["source_id"]], company=cik, fiscal_year=y, metric=m))
        p = facts.get((m, y - 1, cik))
        if p and (m, y, True) not in said:
            cur, prior = e["fact"]["value"], e["fact"].get("prior_value")
            prior = p["fact"]["value"] if prior is None else prior
            if prior:
                out.append(Claim(text=f"{m} changed {(cur - prior) / abs(prior) * 100:+.1f}% from FY{y - 1} to FY{y}",
                                 source_ids=[p["source_id"], e["source_id"]], company=cik, fiscal_year=y, metric=m))
    return out


PCT = re.compile(r"(-?\d+(?:\.\d+)?)\s*(?:%|per ?cent)", re.I)
DOWN = re.compile(r"\b(fell|fall|declin\w*|decreas\w*|drop\w*|down|lower)\b", re.I)


def growth_check(claim: str, current: float, prior: float) -> tuple[str, str]:
    """Recompute YoY growth and compare at the claim's precision ("2%" covers 1.5% to 2.5%)."""
    m = PCT.search(claim)
    if not m or not prior:
        return "unverified", "no percentage or no prior-year value"
    stated = float(m[1]) * (-1 if DOWN.search(claim) and float(m[1]) > 0 else 1)
    decimals = len(m[1].split(".")[1]) if "." in m[1] else 0
    actual = (current - prior) / abs(prior) * 100
    ok = abs(actual - stated) <= 0.5 * 10 ** -decimals
    return ("verified" if ok else "mismatch"), f"computed {actual:+.2f}% from XBRL, claim says {stated:+g}%"


CHANGE = re.compile(r"\b(?:grew|rose|fell|(?:increas|decreas|declin|dropp)ed)\s+(?:by\s+)?(?:about\s+|approximately\s+)?(?=[$\d]|[CU]S?\$)"
                    r"|\b(?:increase|decrease|decline|drop)\s+of\s+", re.I)


def states_change(text: str) -> bool:
    """"Revenue fell $41.8 billion" states a change; "fell to $58.5 billion" states the level."""
    m = CHANGE.search(text)
    return bool(m) and not PCT.search(text) and parse_amount(text[:m.start()]) is None


def change_check(claim: str, current: float, prior: float) -> tuple[str, str]:
    """Compare a stated change in money with the two years' difference, at the claim's precision."""
    a = parse_amount(claim)
    if a is None:
        return "unverified", "no number found in claim"
    stated = abs(a.value) * (-1 if DOWN.search(claim) else 1)
    ok = abs(current - prior - stated) <= a.tolerance
    return ("verified" if ok else "mismatch"), f"computed a change of {current - prior:+,.0f} from XBRL, claim says {stated:+,.0f}"


def facts_for(evidence: list[dict], c: Claim) -> dict[int, float]:
    """fiscal_year -> value of the claim's metric among the facts it cites. The prior year comes from the
    claim year's own filing when it is there: mixing years restated in different filings gives a wrong growth rate."""
    out, printed = {}, None
    for e in evidence:
        f = e.get("fact")
        if f and e["source_id"] in c.source_ids and f["metric"] == c.metric:
            out[f["fiscal_year"]] = f["value"]
            if f["fiscal_year"] == c.fiscal_year and f.get("prior_value") is not None:
                printed = f["prior_value"]
    if printed is not None:
        out[c.fiscal_year - 1] = printed
    return out


def cik_of(evidence: list[dict], c: Claim) -> str:
    """The CIK of what the claim cites, facts first; the model's own company field may be a name or made up."""
    cited = [e for e in evidence if e["source_id"] in c.source_ids]
    return next((str(cik) for e in sorted(cited, key=lambda e: "fact" not in e)
                 if (cik := e.get("fact", e).get("cik"))), c.company)


class Judgement(BaseModel):
    verdict: Literal["supported", "partially_supported", "unsupported"]
    reason: str


async def check_metric(c: Claim, evidence: list[dict], config) -> tuple[str, str]:
    """Compare a claim that has a metric with XBRL, in code."""
    if PCT.search(c.text) or states_change(c.text):
        vals = facts_for(evidence, c)
        if c.fiscal_year not in vals or c.fiscal_year - 1 not in vals:
            return "unverified", "growth needs both years' XBRL facts cited"
        compare = growth_check if PCT.search(c.text) else change_check
        return compare(c.text, vals[c.fiscal_year], vals[c.fiscal_year - 1])
    r = await call(config, "check_claim", {"company": cik_of(evidence, c), "metric": c.metric,
                                           "fiscal_year": c.fiscal_year, "claim": c.text})
    return r.get("status", "unverified"), r.get("reason", "")


async def check(c: Claim, by_id: dict, evidence: list[dict], config) -> Claim:
    c = c.model_copy()
    try:
        if c.metric:
            c.status, c.reason = await check_metric(c, evidence, config)
        else:
            # the judge alone must never pass a number: it once approved Intel revenue of $254.3 billion (really $54.2)
            cited = "\n".join(f"[{s}] {by_id[s]['text'][:3000]}" for s in c.source_ids)
            named = named_metrics(c.text)
            if len(named) == 1 and states_total(c.text, named[0]) and (PCT.search(c.text) or parse_amount(c.text)):
                as_metric = cite_facts(c.model_copy(update={"metric": named[0]}), evidence)
                status, reason = await check_metric(as_metric, evidence, config)
                if status == "verified":
                    return as_metric.model_copy(update={"status": status, "reason": reason})
                if status == "mismatch":
                    return c.model_copy(update={"status": "unverified", "reason": reason})
            if missing := missing_numbers(c.text, cited):
                return c.model_copy(update={"status": "unverified", "reason": f"not in the cited passage: {', '.join(missing)}"})
            j = await ask(JUDGE, Judgement, f"Claim: {c.text}\n\nCited passages:\n{cited}\n\n"
                                            "Do these passages alone support the claim?")
            c.status = {"supported": "verified", "partially_supported": "partial", "unsupported": "unsupported"}[j.verdict]
            c.reason = j.reason
    except Exception as e:
        c.status, c.reason = "unverified", f"check failed: {e}"
    return c


RETRY = {"unsupported", "partial", "unverified"}  # "mismatch" is a real contradiction: report it, don't re-research it
MAX_ROUNDS = 2


def retry_tasks(claims: list[Claim], evidence: list[dict]) -> list[SubTask]:
    """One narrow sub-task per weak claim: search for that claim's own words."""
    out = []
    for i, c in enumerate(claims):
        if c.status not in RETRY:
            continue
        cik = cik_of(evidence, c)
        task = SubTask(id=f"retry{i}", company_name=cik, company=cik, fiscal_year=c.fiscal_year,
                       query=c.text, metrics=[c.metric] if c.metric else named_metrics(c.text))
        out.append(task)
        if task.metrics and PCT.search(c.text):  # growth needs the prior year's fact too
            out.append(task.model_copy(update={"id": f"retry{i}-prior", "fiscal_year": c.fiscal_year - 1}))
    return out


async def verifier(state: State, config):
    by_id = {e["source_id"]: e for e in state["evidence"]}
    claims = list(await asyncio.gather(*(check(c, by_id, state["evidence"], config) for c in state["claims"])))
    rounds = state.get("verify_rounds", 0) + 1
    if rounds == 1:
        ours = {c.text for c in fact_claims(state["evidence"], [])}  # built in code, so not the writer's
        draft = [c for c in claims if c.text not in ours]
    else:
        draft = state.get("draft", [])
    if rounds < MAX_ROUNDS and (retry := retry_tasks(claims, state["evidence"])):
        return {"claims": claims, "draft": draft, "verify_rounds": rounds, "retry_subtasks": retry}
    kept = [c for c in claims if c.status != "unsupported"]  # last round: drop what still has no support
    removed = [f"removed unsupported claim: {c.text}" for c in claims if c.status == "unsupported"]
    return {"claims": kept, "draft": draft, "verify_rounds": rounds, "retry_subtasks": [], "errors": removed}


def after_planner(state: State):
    return [Send("researcher", {"subtask": t, "question": state["question"]}) for t in state["subtasks"]] or END


def after_verifier(state: State):
    return [Send("researcher", {"subtask": t}) for t in state.get("retry_subtasks", [])] or END


g = StateGraph(State)
g.add_node("planner", planner)
g.add_node("researcher", researcher)
g.add_node("synthesizer", synthesizer)
g.add_node("verifier", verifier)
g.add_edge(START, "planner")
g.add_conditional_edges("planner", after_planner, ["researcher", END])
g.add_edge("researcher", "synthesizer")
g.add_edge("synthesizer", "verifier")
g.add_conditional_edges("verifier", after_verifier, ["researcher", END])
graph = g.compile()


async def print_progress(msg: str):
    print(msg)


async def run(question: str, on_progress=print_progress) -> State:
    """on_progress is awaited, so a caller can write progress to a database."""
    # One server process per run: parallel researchers share its rate limit and cache
    # stdio passes only a safe subset of env vars by default; the server needs SEC_USER_AGENT
    server = StdioServerParameters(command=sys.executable, args=["-m", "mcp_server.server"],
                                   env=dict(os.environ), cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    async with Client(server) as mcp:
        await on_progress("planning")
        state = {}
        async for mode, chunk in graph.astream({"question": question}, {"configurable": {"mcp": mcp}},
                                               stream_mode=['updates', 'values']):
            if mode == "values":
                state = chunk
            elif "planner" in chunk:
                await on_progress(f"researching {len(chunk['planner']['subtasks'])} sub-tasks")
            elif "synthesizer" in chunk:
                await on_progress(f"verifying {len(chunk['synthesizer']['claims'])} claims")
        return state


if __name__ == "__main__":
    result = asyncio.run(run(" ".join(sys.argv[1:])))
    if result.get("note"):
        print("Need more detail:", result["note"])
    for c in result.get("claims", []):
        print(f"[{c.status}] {c.text}\n    {c.reason}\n    sources: {', '.join(c.source_ids)}")
    for e in result.get("errors", []):
        print("error:", e)
