"""Runs the golden set against the real agent and scores it. Costs LLM calls: run it by hand or on a schedule.

    python -m evals.run            # all cases
    python -m evals.run apple-growth
    EVAL_RUNS=3 python -m evals.run   # each case 3 times: small local models vary run to run
"""
import asyncio
import json
import os
import sys
import time
from pathlib import Path

from agents.graph import JUDGE, WRITER, run, usage
from evals.score import score, tally

CASES = json.loads((Path(__file__).parent / "golden.json").read_text())
THRESHOLD = float(os.environ.get("EVAL_THRESHOLD", "0.75"))  # LLM runs vary: allow one miss in four
RUNS = int(os.environ.get("EVAL_RUNS", "1"))


async def quiet(msg: str):
    pass


async def main(only: list[str]) -> float:
    cases = [c for c in CASES if not only or c["id"] in only]
    passed = total = 0
    states, seconds, tokens = [], [], {"input": 0, "output": 0}
    usage.set(tokens)
    for case in cases:  # one at a time: parallel runs trip LLM rate limits
        wins = 0
        for _ in range(RUNS):
            start = time.monotonic()
            try:
                state = await run(case["question"], on_progress=quiet)
                states.append(state)
                ok, why = score(case, state)
            except Exception as e:  # noqa: BLE001 — a crashed case is a failed case, not a crashed eval
                ok, why = False, [f"crashed: {e}"]
            seconds.append(time.monotonic() - start)
            wins += ok
            print(f"{'PASS' if ok else 'FAIL'}  {case['id']}" + "".join(f"\n      {w}" for w in why), flush=True)
        if 0 < wins < RUNS:
            print(f"      flaky: passed {wins}/{RUNS}", flush=True)
        passed, total = passed + wins, total + RUNS
    rate = passed / total
    print(f"\n{passed}/{total} passed ({rate:.0%}), threshold {THRESHOLD:.0%}")
    seconds.sort()
    results = {"writer": WRITER, "judge": JUDGE, "passed": passed, "total": total,
               "before_checking": tally(states, "draft"), "shown_to_user": tally(states, "claims"),
               "p50_s": round(seconds[len(seconds) // 2], 1), "p95_s": round(seconds[int(len(seconds) * 0.95)], 1),
               "tokens": tokens}
    print(json.dumps(results, indent=2))
    if not only:  # the full set only: a partial run must not replace the saved numbers
        (Path(__file__).parent / "results.json").write_text(json.dumps(results, indent=2) + "\n")
    return rate


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(main(sys.argv[1:])) >= THRESHOLD else 1)
