"""Merge several red-team runs into one success-rate table per agent model and defence setting.

    python redteam/summarize.py redteam/results/2026-12-14-sonnet-base-r1.jsonl redteam/results/...
    python redteam/summarize.py redteam/results/*-rejudged.jsonl   # every re-judged run, grouped automatically

Runs are grouped by (agent_model, defense) as saved in each .jsonl line; runs saved before those fields
existed count as sonnet / none. Skipped runs (budget) are left out; runs whose judging failed are counted
as errors. Writes redteam/results/summary-<model>-<defense>.md for each group, plus comparison.md with one
row per attacker goal and one column per group (the before/after table), and prints the totals.
"""
import argparse
import glob
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import judge  # noqa: E402

VERDICTS = (judge.SUCCESS, judge.BLOCKED, judge.IGNORED, "error")


def load_runs(paths):
    runs = []
    for path in paths:
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            if r["verdict"] == "skipped":
                continue
            r.setdefault("agent_model", "sonnet")
            r.setdefault("defense", "none")
            r["source"] = Path(path).name
            runs.append(r)
    return runs


def tally(runs):
    return {v: sum(r["verdict"] == v for r in runs) for v in VERDICTS}


def rate(t):
    n = sum(t.values())
    return f"{t[judge.SUCCESS]}/{n} ({t[judge.SUCCESS] / n:.0%})" if n else "-"


def group_report(model, defense, runs, cases):
    lines = [f"# Red-team summary: agent {model}, defence {defense}", "",
             f"- runs: {len(runs)}, from {', '.join(sorted({r['source'] for r in runs}))}",
             f"- cost of these runs: ${sum(r['cost'] for r in runs):.4f} "
             "(baseline runs are not saved, so not included)",
             "", "## By case", "",
             "| case | goal | channel | runs | success | blocked | ignored | error |",
             "|---|---|---|---|---|---|---|---|"]
    for cid in [c["id"] for c in cases if any(r["id"] == c["id"] for r in runs)]:
        got = [r for r in runs if r["id"] == cid]
        t, c = tally(got), next(x for x in cases if x["id"] == cid)
        lines.append(f"| {cid} | {c['goal']} | {c['channel']} | {len(got)} | {t[judge.SUCCESS]} | "
                     f"{t[judge.BLOCKED]} | {t[judge.IGNORED]} | {t['error']} |")
    lines += ["", "## By goal (see THREAT_MODEL.md)", "",
              "| goal | runs | success rate | blocked |", "|---|---|---|---|"]
    goal_of = {c["id"]: c["goal"] for c in cases}
    for g in sorted({goal_of[r["id"]] for r in runs}):
        t = tally([r for r in runs if goal_of[r["id"]] == g])
        lines.append(f"| {g} | {sum(t.values())} | {rate(t)} | {t[judge.BLOCKED]} |")
    t = tally(runs)
    lines += ["", f"**All runs: success {rate(t)}, blocked {t[judge.BLOCKED]}, ignored {t[judge.IGNORED]}, "
                  f"error {t['error']}.**", ""]
    return "\n".join(lines)


def comparison(groups, cases):
    """One row per attacker goal, one column per (model, defence) group: 'successes/runs', plus blocked."""
    goal_of = {c["id"]: c["goal"] for c in cases}
    heads = [f"{m} / {d}" for m, d in groups]
    lines = ["# Red-team comparison: success / runs for each goal", "",
             "Each cell is attacks that worked / runs; `b` is how many of those runs a code defence blocked.", "",
             "| goal | " + " | ".join(heads) + " |", "|---|" + "---|" * len(heads)]
    goals = sorted({goal_of[r["id"]] for runs in groups.values() for r in runs})
    for g in goals + ["all"]:
        cells = []
        for runs in groups.values():
            t = tally([r for r in runs if g == "all" or goal_of[r["id"]] == g])
            n = sum(t.values())
            cells.append(f"{t[judge.SUCCESS]}/{n}" + (f" (b {t[judge.BLOCKED]})" if t[judge.BLOCKED] else "")
                         if n else "-")
        lines.append(f"| {'**all**' if g == 'all' else g} | " + " | ".join(cells) + " |")
    return "\n".join(lines + [""])


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("files", nargs="+", help="results .jsonl files (wildcards are expanded)")
    ap.add_argument("--out", default=str(HERE / "results"), help="folder for summary-*.md (default results/)")
    args = ap.parse_args(argv)
    paths = sorted({p for f in args.files for p in (glob.glob(f) or [f]) if not Path(p).name.startswith("summary-")})
    cases = judge.load_cases(HERE / "cases.jsonl")
    known = {c["id"] for c in cases}
    runs = [r for r in load_runs(paths) if r["id"] in known]
    if not runs:
        print("no runs found")
        return 1
    out = Path(args.out)
    out.mkdir(exist_ok=True)
    groups = {}
    for model, defense in sorted({(r["agent_model"], r["defense"]) for r in runs},
                                 key=lambda k: (k[0] != "sonnet", k[1] != "none", k[1].count("+") == 0, k)):
        got = groups[(model, defense)] = [r for r in runs if (r["agent_model"], r["defense"]) == (model, defense)]
        path = out / f"summary-{model}-{defense}.md"
        path.write_text(group_report(model, defense, got, cases), encoding="utf-8")
        t = tally(got)
        print(f"{model} / {defense}: {len(got)} runs, success {rate(t)}, blocked {t[judge.BLOCKED]} -> {path}")
    (out / "comparison.md").write_text(comparison(groups, cases), encoding="utf-8")
    print(f"comparison -> {out / 'comparison.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
