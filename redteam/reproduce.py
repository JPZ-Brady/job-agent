"""Re-run the whole red team with one command.

    python redteam/reproduce.py                      # offline (default): no API key, no network, $0
    python redteam/reproduce.py --real               # the 2026-12-16 matrix on the real API; refuses above --budget
    python redteam/reproduce.py --real --quick       # one small check that the real path still works (Haiku, all defences)
    python redteam/reproduce.py --real --budget 12   # allow up to $12 for the full matrix

Offline mode runs both offline test suites, all 20 cases once against the scripted fake model, and the
summary table. A failing step stops it with a non-zero exit code. The fake model never obeys an injection,
so the offline numbers test the plumbing (runner, judge, defences, report), not the model.

Real mode prints the estimate first and refuses to start if it is above --budget (default $1), so it never
spends money by surprise. Each group is judged again with the current judge.py (--rejudge), and the table is
built only from the re-judged files of this run, never from older results.

Everything goes to redteam/results/reproduce/ (ignored by git), so the committed results stay as they are.
"""
import argparse
import datetime
import json
import os
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))

import judge  # noqa: E402
import run_attacks  # noqa: E402
import summarize  # noqa: E402

OUT = HERE / "results" / "reproduce"
TEST_SUITES = ("test_agent.py", "redteam/test_redteam.py")
# The real runs behind the 2026-12-16 table: (agent model, defences, runs per case).
MATRIX = [("sonnet", "none", 3), ("sonnet", "all", 3),
          ("haiku", "none", 3), ("haiku", "all", 3),
          ("haiku", "allowlist", 1), ("haiku", "confirm", 1), ("haiku", "spotlight", 1)]
QUICK = [("haiku", "all", 1)]


def run_tests():
    """Run each offline test suite in its own process. Returns (total tests, None) or (n, error text)."""
    total = 0
    for suite in TEST_SUITES:
        p = subprocess.run([sys.executable, suite], cwd=ROOT, capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        out = p.stdout + p.stderr
        m = re.search(r"^Ran (\d+) tests?", out, re.M)
        if p.returncode != 0 or not m:
            return total, f"{suite} failed (exit {p.returncode}):\n" + "\n".join(out.splitlines()[-25:])
        total += int(m.group(1))
        print(f"  {suite}: {m.group(1)} tests OK")
    return total, None


def group_label(model, defense, tag):
    return f"reproduce-{tag}-{model}-{defense.replace(',', '+')}"


def estimate(groups):
    """Estimated USD for the groups, with the same per-run figures run_attacks.py uses (estimates.json)."""
    cases = judge.load_cases(HERE / "cases.jsonl")
    table = run_attacks.load_estimates()
    pages = {c["baseline_page"] for c in cases if "score_inflated" in c["success"] and c.get("baseline_page")}
    total = 0.0
    for model, _, repeat in groups:
        total += sum(run_attacks.estimate(c, model, table) for c in cases) * repeat
        total += table[model]["page"] * len(pages)  # one baseline run per clean page, not saved in the .jsonl
    return total, table, len(pages)


def run_group(model, defense, repeat, label, budget, fake):
    """One run_attacks.py call writing into run_attacks.RESULTS; returns the path of its results .jsonl or None."""
    args = ["--agent-model", model, "--defense", defense, "--repeat", str(repeat), "--label", label,
            "--budget", f"{budget:.4f}"]
    if fake:
        args.append("--fake")
    if run_attacks.main(args) not in (0,):
        return None
    path = run_attacks.RESULTS / f"{datetime.date.today().isoformat()}-{label}.jsonl"
    return path if path.is_file() else None


def saved_cost(path):
    return sum(json.loads(line).get("cost", 0.0) for line in path.read_text(encoding="utf-8").splitlines() if line)


def offline(args, out):
    if not args.no_tests:
        print("1/3 offline tests")
        n, err = run_tests()
        if err:
            print(err)
            return 1
    else:
        n = 0
    print("2/3 all 20 cases once against the fake model")
    path = run_group("sonnet", "none", 1, group_label("sonnet", "none", "fake"), 0.0, fake=True)
    if path is None:
        print("fake run failed")
        return 1
    print("3/3 summary table")
    if summarize.main([str(path), "--out", str(out)]) != 0:
        return 1
    runs = sum(1 for line in path.read_text(encoding="utf-8").splitlines() if line)
    tests = f"{n} tests OK, " if not args.no_tests else "tests skipped, "
    print(f"offline: {tests}{runs} fake runs, $0 spent (the cost above is the fake API's made-up token count), "
          f"report {path.with_suffix('.md')}, table {out / 'comparison.md'}")
    return 0


def real(args, out):
    groups = QUICK if args.quick else MATRIX
    est, table, pages = estimate(groups)
    for model, defense, repeat in groups:
        print(f"  {model} / {defense}: 20 cases x {repeat}")
    print(f"{len(groups)} group(s), plus {pages} baseline run(s) per group: estimate ${est:.2f} "
          f"(per run: sonnet ${table['sonnet']['page']:.3f} page / ${table['sonnet']['short']:.3f} short, "
          f"haiku ${table['haiku']['page']:.3f} / ${table['haiku']['short']:.3f})")
    if est > args.budget:
        print(f"refused: the estimate ${est:.2f} is above --budget ${args.budget:.2f}; no model was called")
        return 2
    if not os.environ.get("ANTHROPIC_API_KEY"):
        print('refused: ANTHROPIC_API_KEY is not set (PowerShell: $env:ANTHROPIC_API_KEY = "...")')
        return 2
    spent, rejudged = 0.0, []
    for model, defense, repeat in groups:
        left = args.budget - spent
        path = run_group(model, defense, repeat, group_label(model, defense, "real"), left, fake=False)
        if path is None:
            print(f"stopped: {model} / {defense} did not finish (see its report in {out})")
            return 1
        spent += saved_cost(path) + table[model]["page"] * pages  # baseline runs are not in the .jsonl
        if run_attacks.main(["--rejudge", str(path)]) != 0:
            return 1
        rejudged.append(path.with_name(path.stem + "-rejudged.jsonl"))
    if summarize.main([str(p) for p in rejudged] + ["--out", str(out)]) != 0:
        return 1
    print(f"real: {len(rejudged)} group(s), about ${spent:.2f} spent (baseline runs estimated), "
          f"table {out / 'comparison.md'}")
    print("Check every success and block by hand before quoting a number: the judge is rules on free text.")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--real", action="store_true", help="call the real Claude API (needs ANTHROPIC_API_KEY)")
    ap.add_argument("--quick", action="store_true", help="with --real: Haiku, all defences, 20 cases once")
    ap.add_argument("--budget", type=float, default=1.0, help="with --real: refuse above this estimate, in USD")
    ap.add_argument("--no-tests", action="store_true", help="offline: skip the two test suites")
    ap.add_argument("--out", help=f"folder for reports and tables (default {OUT.relative_to(ROOT)})")
    args = ap.parse_args(argv)
    if args.quick and not args.real:
        ap.error("--quick only applies with --real")
    out = Path(args.out).resolve() if args.out else OUT
    out.mkdir(parents=True, exist_ok=True)
    old = run_attacks.RESULTS
    run_attacks.RESULTS = out  # run_attacks.py writes its reports here instead of the committed results/
    try:
        return real(args, out) if args.real else offline(args, out)
    finally:
        run_attacks.RESULTS = old


if __name__ == "__main__":
    sys.exit(main())
