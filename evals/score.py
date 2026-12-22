"""Scores one agent result against one golden case. Pure: no network, so it is unit-tested."""


def as_dict(claim) -> dict:
    return claim if isinstance(claim, dict) else claim.model_dump()  # the agent returns pydantic Claims


def about(claim: dict, names: list[str]) -> bool:
    return any(n.lower() in str(claim["company"]).lower() for n in names)


def found(e: dict, verified: list[dict], names: list[str]) -> bool:
    """e may name its own company (comparison cases) and may require the growth percentage itself."""
    return any(c["metric"] == e["metric"] and c["fiscal_year"] == e["fiscal_year"] and about(c, e.get("company", names))
               and (not e.get("growth") or "%" in c["text"]) for c in verified)


def score(case: dict, state: dict) -> tuple[bool, list[str]]:
    """Pass = every expected fact is a verified claim about the right company.
    A case expecting nothing passes only if nothing is verified: the agent must not invent an answer."""
    names = case["company"]
    verified = [c for c in map(as_dict, state.get("claims", [])) if c["status"] == "verified"]
    if not case["expect"]:
        invented = [c for c in verified if about(c, names)]
        return (not invented, [f"invented: {c['text']}" for c in invented])
    missing = [f"missing verified {'growth ' if e.get('growth') else ''}{e['metric']} FY{e['fiscal_year']}"
               + (f" for {e['company'][0]}" if "company" in e else "")
               for e in case["expect"] if not found(e, verified, names)]
    return (not missing, missing)
