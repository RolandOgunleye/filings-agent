"""Runs the golden set against the real agent and scores it. Costs LLM calls: run it by hand or on a schedule.

    python -m evals.run            # all cases
    python -m evals.run apple-growth
    EVAL_RUNS=3 python -m evals.run   # each case 3 times: small local models vary run to run
    EVAL_PARALLEL=2 python -m evals.run   # faster, but the seconds per case are then less comparable

The full set is saved case by case in progress.json. When the LLM quota runs out it stops; the same command
later runs only what is left. Changing the code, the models or the golden set starts over.
"""
import asyncio
import hashlib
import json
import os
import sys
import time
from pathlib import Path

from agents.graph import JUDGE, WRITER, run, usage
from evals.score import as_dict, score, tally

HERE = Path(__file__).parent
CASES = json.loads((HERE / "golden.json").read_text())
PROGRESS = HERE / "progress.json"
THRESHOLD = float(os.environ.get("EVAL_THRESHOLD", "0.75"))  # LLM runs vary: allow one miss in four
RUNS = int(os.environ.get("EVAL_RUNS", "1"))
PARALLEL = int(os.environ.get("EVAL_PARALLEL", "1"))
OUTAGE = (429, 500, 503, 504)


async def quiet(msg: str):
    pass


def version() -> str:
    """Changes whenever the answers or their scoring could: results from different versions must not be added up."""
    files = [p for d in ("agents", "mcp_server") for p in sorted((HERE.parent / d).glob("*.py"))]
    h = hashlib.sha256(f"{WRITER} {JUDGE}".encode())
    for p in [*files, HERE / "score.py", HERE / "golden.json"]:
        h.update(p.read_bytes())
    return h.hexdigest()[:12]


def outage_in(state: dict) -> str | None:
    """The agent reports a judge that is down as an unverified claim; for a score that is not an answer."""
    return next((c["reason"] for c in map(as_dict, state.get("claims", []))
                 if c["reason"].startswith(tuple(f"check failed: {code} " for code in OUTAGE))), None)


async def run_case(case: dict) -> dict:
    """One scored run, or {"outage": why} when the LLM provider was unavailable."""
    tokens = {"input": 0, "output": 0}
    usage.set(tokens)
    start = time.monotonic()
    try:
        state = await run(case["question"], on_progress=quiet)
    except Exception as e:  # noqa: BLE001 — a crashed case is a failed case, not a crashed eval
        while isinstance(e, BaseExceptionGroup) and len(e.exceptions) == 1:
            e = e.exceptions[0]  # the MCP client wraps the real error
        if getattr(e, "code", None) in OUTAGE:
            return {"outage": str(e)}
        state, ok, why = {}, False, [f"crashed: {e}"]
    else:
        if why := outage_in(state):
            return {"outage": why}
        ok, why = score(case, state)
    return {"ok": ok, "why": why, "seconds": time.monotonic() - start, "tokens": tokens, "errors": state.get("errors", []),
            **{k: [as_dict(c) for c in state.get(k, [])] for k in ("draft", "claims")}}


def summarize(done: dict) -> dict:
    runs = list(done.values())
    seconds = sorted(r["seconds"] for r in runs)
    return {"writer": WRITER, "judge": JUDGE, "passed": sum(r["ok"] for r in runs), "total": len(runs),
            "before_checking": tally(runs, "draft"), "shown_to_user": tally(runs, "claims"),
            "p50_s": round(seconds[len(seconds) // 2], 1), "p95_s": round(seconds[int(len(seconds) * 0.95)], 1),
            "tokens": {k: sum(r["tokens"][k] for r in runs) for k in ("input", "output")}}


async def main(only: list[str]) -> int:
    """Exit code: 0 passed, 1 below the threshold, 2 unfinished."""
    cases = [c for c in CASES if not only or c["id"] in only]
    done, current = {}, version()
    if not only and PROGRESS.exists():
        saved = json.loads(PROGRESS.read_text(encoding="utf-8"))
        done = saved["runs"] if saved["version"] == current else {}
    todo = [(f"{c['id']}#{n}", c) for c in cases for n in range(1, RUNS + 1) if f"{c['id']}#{n}" not in done]
    total = len(cases) * RUNS
    if total - len(todo):
        print(f"resuming: {total - len(todo)}/{total} already done")
    queue, out_of_quota = iter(todo), False

    async def worker():
        nonlocal out_of_quota
        for key, case in queue:  # the workers share one iterator, so each case runs once
            r = await run_case(case)
            if "outage" in r:
                print(f"SKIP  {key}\n      {r['outage'][:300]}", flush=True)
                out_of_quota = out_of_quota or "429" in r["outage"][:20]
            else:
                done[key] = r
                print(f"{'PASS' if r['ok'] else 'FAIL'}  {key}" + "".join(f"\n      {w}" for w in r["why"]), flush=True)
                if not only:
                    PROGRESS.write_text(json.dumps({"version": current, "runs": done}, indent=1), encoding="utf-8")
            if out_of_quota:
                return

    await asyncio.gather(*(worker() for _ in range(PARALLEL)))
    if not done:
        print("\nnothing scored: the LLM provider was unavailable")
        return 2
    results = summarize(done)
    rate = results["passed"] / results["total"]
    print(f"\n{results['passed']}/{results['total']} passed ({rate:.0%}), threshold {THRESHOLD:.0%}")
    print(json.dumps(results, indent=2))
    for c in cases:
        wins = [done[k]["ok"] for n in range(1, RUNS + 1) if (k := f"{c['id']}#{n}") in done]
        if 0 < sum(wins) < len(wins):
            print(f"flaky: {c['id']} passed {sum(wins)}/{len(wins)}")
    if len(done) < total:
        print(f"\nUNFINISHED: {total - len(done)} of {total} runs left. Run the same command again when the quota resets.")
        return 2
    if not only:  # the full set only: a partial run must not replace the saved numbers
        (HERE / "results.json").write_text(json.dumps(results, indent=2) + "\n")
    return 0 if rate >= THRESHOLD else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
