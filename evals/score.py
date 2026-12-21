"""Scores one agent result against one golden case. Pure: no network, so it is unit-tested."""


def as_dict(claim) -> dict:
    return claim if isinstance(claim, dict) else claim.model_dump()  # the agent returns pydantic Claims


def score(case: dict, state: dict) -> tuple[bool, list[str]]:
    """Pass = every expected fact is a verified claim about the right company.
    A case expecting nothing passes only if nothing is verified: the agent must not invent an answer."""
    names = [n.lower() for n in case["company"]]
    verified = [c for c in map(as_dict, state.get("claims", [])) if c["status"] == "verified"
                and any(n in str(c["company"]).lower() for n in names)]
    if not case["expect"]:
        return (not verified, [f"invented: {c['text']}" for c in verified])
    missing = [f"missing verified {e['metric']} FY{e['fiscal_year']}" for e in case["expect"]
               if not any(c["metric"] == e["metric"] and c["fiscal_year"] == e["fiscal_year"] for c in verified)]
    return (not missing, missing)
