"""Run from repo root with python -m tools.check_reward_lean."""
from pathlib import Path
import subprocess

from core.reward_ir import lean_example, solve


def check():
    model = Path("formal/Reward.lean").read_text(encoding="utf-8")
    text = "每自然月合格消費累計滿1000元，按當月合格消費總額回饋5%，無條件捨去至分，每月最高200元，不含儲值。"
    cases = [(0, 99999, False), (99999, 1, False), (100000, 19, False),
             (399999, 401, False), (400000, 1, False), (0, 100000, True)]
    witnesses = [solve(text, *case) for case in cases]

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
    print(f"Lean verified {len(cases)} witnesses and rejected a one-cent forgery")


if __name__ == "__main__":
    check()
