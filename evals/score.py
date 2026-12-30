"""Scores one agent result against one golden case. Pure: no network, so it is unit-tested."""
from mcp_server.xbrl import parse_amount


def as_dict(claim) -> dict:
    return claim if isinstance(claim, dict) else claim.model_dump()  # the agent returns pydantic Claims


def right_value(text: str, value: float) -> bool:
    """Without this, a number checked against the wrong XBRL concept would still count as verified. Sign ignored: losses."""
    a = parse_amount(text)
    return a is not None and abs(abs(a.value) - value) <= value * 0.005


def about(claim: dict, names: list[str]) -> bool:
    return any(n.lower() in str(claim["company"]).lower() for n in names)


def found(e: dict, verified: list[dict], names: list[str]) -> bool:
    """e may name its own company (comparison cases) and may require the growth percentage itself.
    A prose expectation has "mentions" instead of a metric: any of its words, in a verified claim."""
    if "mentions" in e:
        return any(not c["metric"] and c["fiscal_year"] == e["fiscal_year"] and about(c, names)
                   and any(w in c["text"].lower() for w in e["mentions"]) for c in verified)
    return any(c["metric"] == e["metric"] and c["fiscal_year"] == e["fiscal_year"] and about(c, e.get("company", names))
               and (not e.get("growth") or "%" in c["text"])
               and ("value" not in e or right_value(c["text"], e["value"])) for c in verified)


def score(case: dict, state: dict) -> tuple[bool, list[str]]:
    """Pass = every expected fact is a verified claim about the right company.
    A case expecting nothing passes only if nothing is verified: the agent must not invent an answer."""
    names = case["company"]
    verified = [c for c in map(as_dict, state.get("claims", [])) if c["status"] == "verified"]
    if not case["expect"]:
        invented = [c for c in verified if about(c, names)]
        return (not invented, [f"invented: {c['text']}" for c in invented])
    missing = [f"missing verified {'growth ' if e.get('growth') else ''}{e.get('metric', 'prose')} FY{e['fiscal_year']}"
               + (f" for {e['company'][0]}" if "company" in e else "")
               for e in case["expect"] if not found(e, verified, names)]
    return (not missing, missing)


def tally(states: list[dict], key: str) -> dict:
    """Check results over many runs. key "draft" = what the writer wrote before checking, "claims" = what the user sees."""
    claims = [as_dict(c) for s in states for c in s.get(key, [])]
    numeric = [c for c in claims if c["metric"]]
    return {"claims": len(claims), "failed": sum(c["status"] != "verified" for c in claims),
            "numeric": len(numeric), "numeric_failed": sum(c["status"] != "verified" for c in numeric)}
