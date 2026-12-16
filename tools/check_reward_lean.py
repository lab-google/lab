"""Run from repo root with python -m tools.check_reward_lean."""
from pathlib import Path
import subprocess

from core.reward_ir import lean_example, solve


def campaign_examples(terms):
    from fractions import Fraction
    from core.campaign_ir import build, conditional_inputs, evaluate
    ir = build(terms, "fixture")
    rate = Fraction(terms["rate"])
    cap, total = terms["period_cap"], terms["total_reported_cap"]
    for prior, spend, paid, ok in [(10, 10, 0, True), (0, 6655, 0, True),
                                    (0, 6656, 0, True), (0, 6656, 590, True),
                                    (0, 6656, 0, False), (1000, 1000, 300, True)]:
        inputs = conditional_inputs(prior, spend, paid)
        inputs["excluded"] = not ok
        credit = evaluate(ir, inputs)
        yield (f"example : extra {rate.numerator} {rate.denominator} {cap} {total} "
               f"{prior} {spend} {paid} {str(ok).lower()} = {credit} := by decide")


def check():
    model = Path("formal/Reward.lean").read_text(encoding="utf-8")
    text = "每自然月合格消費累計滿1000元，按當月合格消費總額回饋5%，無條件捨去至分，每月最高200元，不含儲值。"
    cases = [(0, 99999, False), (99999, 1, False), (100000, 19, False),
             (399999, 401, False), (400000, 1, False), (0, 100000, True)]
    witnesses = [solve(text, *case) for case in cases]

    campaign = list(campaign_examples({"rate": "9/200", "period_cap": 300,
                                       "total_reported_cap": 600, "status": "PARTIAL",
                                       "aggregate_span": {"text": "fixture"}}))
    model += "\n" + "\n".join(campaign)

    def run(rows):
        code = model + "\n" + "\n".join(lean_example(text, row) for row in rows)
        return subprocess.run(["lean", "-DwarningAsError=true", "--stdin"],
                              input=code, encoding="utf-8", capture_output=True, timeout=90)

    result = run(witnesses)
    if result.returncode:
        raise SystemExit(result.stdout + result.stderr)
    forged = dict(witnesses[1], credit=witnesses[1]["credit"] + 1)
    negative = run([forged])
    if not negative.returncode or "decide" not in negative.stdout + negative.stderr:
        raise SystemExit("expected Lean to reject a one-cent forgery")
    print(f"Lean verified {len(cases) + len(campaign)} witnesses and rejected a one-cent forgery")


if __name__ == "__main__":
    check()
