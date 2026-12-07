"""Measure how well extract_jd copies each field out of the saved job adverts.

For every page in eval/pages/ that has a gold answer in eval/gold/<same name>.json, call extract_jd
once and compare its JSON with the gold answer, field by field, in code (no model acts as judge):

- title, company, location, deadline, visa_sponsorship, salary: right only if equal after lower-casing
  and collapsing spaces. null must match null.
- must_have, nice_to_have: each extracted item is paired with at most one gold item. Two items pair up
  when at least half the words of the longer one also appear in the other (small words such as "and"
  or "the" are ignored). Precision, recall and F1 are counted over all pages together.

The gold answers were drafted by Claude from the saved pages and have not been checked line by line
by a person; the results file says so too.

python eval/eval_extract.py --prompt v1 --label before    # the week-6 prompt; ~10 Haiku calls, < $0.02
python eval/eval_extract.py --prompt v2 --label after     # the week-7 prompt with field descriptions
python eval/eval_extract.py --model claude-sonnet-5-5 --label sonnet   # reference only, ~$0.2
python eval/eval_extract.py --compare results/A.json results/B.json ...  # table of runs, no model calls
python eval/eval_extract.py --compare ... --set heldout   # only pages saved after the v2 prompt was written
"""
import argparse
import datetime
import json
import re
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import tools  # noqa: E402  (needs the project folder on the path first)
from agent import cost_usd  # noqa: E402

PAGES = HERE / "pages"
GOLD = HERE / "gold"
RESULTS = HERE / "results"
TUNING = HERE / "tuning_pages.txt"  # pages saved before the v2 prompt was finished; see the file
PAGE_SETS = ("all", "tuning", "heldout")
SCALAR_FIELDS = ["title", "company", "location", "deadline", "visa_sponsorship", "salary"]
LIST_FIELDS = ["must_have", "nice_to_have"]
MIN_OVERLAP = 0.5
SMALL_WORDS = {"a", "an", "the", "and", "or", "of", "in", "on", "to", "for", "with", "as", "at", "by",
               "is", "are", "be", "your", "you", "our", "we", "e", "g", "etc"}
GOLD_NOTE = "Gold answers drafted by Claude from the saved pages; not checked line by line by a person."


def norm(value):
    """Lower case, single spaces, no spaces at the ends; None stays None."""
    return None if value is None else re.sub(r"\s+", " ", str(value)).strip().casefold()


def words(item):
    return set(re.findall(r"[a-z0-9+#]+", item.casefold())) - SMALL_WORDS


def overlap(a, b):
    """Share of the longer item's words that the other item also has (0 to 1)."""
    wa, wb = words(a), words(b)
    if not wa or not wb:
        return 0.0
    return len(wa & wb) / max(len(wa), len(wb))


def match_lists(predicted, gold):
    """Pair items one to one, best overlaps first. Returns (pairs, unmatched predicted, unmatched gold)."""
    candidates = sorted(((overlap(p, g), i, j) for i, p in enumerate(predicted) for j, g in enumerate(gold)),
                        reverse=True)
    used_p, used_g, pairs = set(), set(), []
    for score, i, j in candidates:
        if score < MIN_OVERLAP:
            break
        if i not in used_p and j not in used_g:
            used_p.add(i)
            used_g.add(j)
            pairs.append((predicted[i], gold[j]))
    return (pairs, [p for i, p in enumerate(predicted) if i not in used_p],
            [g for j, g in enumerate(gold) if j not in used_g])


def compare(predicted, gold):
    """Field-by-field comparison of one page. predicted is None when the extraction failed."""
    result = {}
    for f in SCALAR_FIELDS:
        got = None if predicted is None else predicted.get(f)
        result[f] = {"ok": predicted is not None and norm(got) == norm(gold[f]), "got": got, "gold": gold[f]}
    for f in LIST_FIELDS:
        got = [] if predicted is None else predicted.get(f) or []
        pairs, extra, missed = match_lists(got, gold[f])
        result[f] = {"matched": len(pairs), "predicted": len(got), "gold": len(gold[f]),
                     "extra": extra, "missed": missed}
    return result


def prf(matched, predicted, gold):
    """Precision, recall and F1. With nothing extracted there is nothing wrong (precision 1); with
    nothing expected there is nothing to miss (recall 1). So nothing expected and nothing found is perfect."""
    precision = matched / predicted if predicted else 1.0
    recall = matched / gold if gold else 1.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return precision, recall, f1


def summarise(pages):
    """One score per field across all pages."""
    summary = {}
    for f in SCALAR_FIELDS:
        right = sum(p["fields"][f]["ok"] for p in pages)
        summary[f] = {"accuracy": right / len(pages) if pages else 0.0, "right": right, "pages": len(pages)}
    for f in LIST_FIELDS:
        m, pr, g = (sum(p["fields"][f][k] for p in pages) for k in ("matched", "predicted", "gold"))
        precision, recall, f1 = prf(m, pr, g)
        summary[f] = {"precision": precision, "recall": recall, "f1": f1, "matched": m, "predicted": pr, "gold": g}
    return summary


def evaluate(client, pages_dir=PAGES, gold_dir=GOLD, model=tools.EXTRACT_MODEL, prompt="v2"):
    """Run extract_jd on every page that has a gold answer. Returns (pages, skipped, usage)."""
    pages_dir, gold_dir = Path(pages_dir), Path(gold_dir)
    pages, skipped, usage = [], [], {"input_tokens": 0, "output_tokens": 0, "calls": 0, "cost": 0.0}
    old = tools.PAGES_DIR, tools.JD_DIR
    with tempfile.TemporaryDirectory() as jd_tmp:
        tools.PAGES_DIR, tools.JD_DIR = pages_dir, Path(jd_tmp)  # extracted JSON is thrown away afterwards
        try:
            for page in sorted(pages_dir.glob("*.txt")):
                gold_file = gold_dir / (page.stem + ".json")
                if not gold_file.is_file():
                    skipped.append(page.name)  # no gold answer: not sent to the model at all
                    continue
                gold = json.loads(gold_file.read_text(encoding="utf-8"))
                r = tools.extract_jd({"page": f"pages/{page.name}"}, client, model=model, prompt=prompt)
                if "_usage" in r:
                    u = r["_usage"]
                    usage["calls"] += u.get("calls", 1)  # a reply with bad JSON is asked for again
                    usage["input_tokens"] += u["input_tokens"]
                    usage["output_tokens"] += u["output_tokens"]
                    usage["cost"] += cost_usd(u["input_tokens"], u["output_tokens"], u["model"])
                predicted = r.get("fields")
                entry = {"page": page.name, "fields": compare(predicted, gold), "extracted": predicted}
                if "error" in r:
                    entry["error"] = r["error"]  # every field counts as wrong for this page
                pages.append(entry)
        finally:
            tools.PAGES_DIR, tools.JD_DIR = old
    return pages, skipped, usage


def write_results(pages, skipped, usage, label, out_dir=RESULTS, model=tools.EXTRACT_MODEL, prompt="v2"):
    """Write <date>-<label>.md (for reading) and .json (for comparing runs later). Returns the .md path."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = f"{datetime.date.today():%Y-%m-%d}-{label}"
    summary = summarise(pages)
    data = {"label": label, "date": f"{datetime.datetime.now():%Y-%m-%d %H:%M}", "model": model, "prompt": prompt,
            "gold_note": GOLD_NOTE, "summary": summary, "usage": usage, "skipped": skipped, "pages": pages}
    (out_dir / f"{stem}.json").write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    lines = [f"# Extraction accuracy: {label} ({data['date']})", "",
             f"Model `{model}`, prompt {prompt}, {len(pages)} pages, {usage['calls']} calls, "
             f"{usage['input_tokens']} input + {usage['output_tokens']} output tokens, ${usage['cost']:.4f}.", "",
             f"{GOLD_NOTE}", "", "| Field | Score | Detail |", "|---|---|---|"]
    for f in SCALAR_FIELDS:
        s = summary[f]
        lines.append(f"| {f} | {s['accuracy']:.0%} | {s['right']} of {s['pages']} pages exactly right |")
    for f in LIST_FIELDS:
        s = summary[f]
        lines.append(f"| {f} | F1 {s['f1']:.2f} | precision {s['precision']:.2f}, recall {s['recall']:.2f} "
                     f"({s['matched']} paired, {s['predicted']} extracted, {s['gold']} in gold) |")
    lines += ["", "## Where each page went wrong", ""]
    for p in pages:
        problems = [f"extraction failed: {p['error']}"] if "error" in p else []
        for f in SCALAR_FIELDS:
            if not p["fields"][f]["ok"]:
                problems.append(f"{f}: got {p['fields'][f]['got']!r}, gold {p['fields'][f]['gold']!r}")
        for f in LIST_FIELDS:
            for item in p["fields"][f]["missed"]:
                problems.append(f"{f} missed: {item!r}")
            for item in p["fields"][f]["extra"]:
                problems.append(f"{f} extra: {item!r}")
        lines.append(f"- **{p['page']}**: " + ("all fields right" if not problems else ""))
        lines += [f"  - {x}".replace("|", "/") for x in problems]
    if skipped:
        lines += ["", "Skipped (no gold answer): " + ", ".join(skipped)]
    md = out_dir / f"{stem}.md"
    md.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return md


def tuning_pages(path=TUNING):
    """File names of the pages that existed while the v2 prompt was written (empty if the list is missing)."""
    path = Path(path)
    if not path.is_file():
        return set()
    return {line.strip() for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.startswith("#")}


def set_note(pages, tuning):
    """One sentence on whether the prompt could have been fitted to these pages."""
    seen = len(set(pages) & tuning)
    if seen == 0:
        return "None of these pages existed while the prompts were written, so this is a held-out test."
    if seen == len(pages):
        return ("The prompt was improved while looking at these same pages, so the scores may be higher than "
                "on adverts it has never seen; this is not an independent test set.")
    return (f"{seen} of these pages existed while the v2 prompt was written, so scores on them may be optimistic; "
            "`--set heldout` scores only the others.")


def score_cell(field_summary):
    return f"{field_summary['accuracy']:.0%}" if "accuracy" in field_summary else f"F1 {field_summary['f1']:.2f}"


def compare_runs(result_files, out=None, page_set="all", tuning=None):
    """One table with a column per saved run (the .json files write_results makes). Returns the .md path.
    Every run must have scored the same pages, or the columns would not be comparable. page_set "tuning"
    or "heldout" scores only the pages in, or not in, tuning_pages.txt; no model is called again."""
    if page_set not in PAGE_SETS:
        raise ValueError(f"page_set must be one of {PAGE_SETS}, got {page_set!r}")
    tuning = tuning_pages() if tuning is None else set(tuning)
    runs = [json.loads(Path(f).read_text(encoding="utf-8")) for f in result_files]
    if page_set != "all":
        for r in runs:
            r["pages"] = [p for p in r["pages"] if (p["page"] in tuning) == (page_set == "tuning")]
            r["summary"] = summarise(r["pages"])
    pages = [sorted(p["page"] for p in r["pages"]) for r in runs]
    if any(p != pages[0] for p in pages):
        raise SystemExit("these runs scored different pages, so their numbers cannot be compared")
    if not pages[0]:
        raise SystemExit(f"no page of these runs is in the {page_set} set")
    head = [f"{r['label']} ({r['model']}, {r.get('prompt', 'v1')})" for r in runs]
    which = "" if page_set == "all" else f" ({page_set} set)"
    lines = [f"# Extraction accuracy: {' vs '.join(r['label'] for r in runs)}{which}", "",
             f"{len(pages[0])} pages, the same in every run. {GOLD_NOTE}", set_note(pages[0], tuning), "",
             "| Field | " + " | ".join(head) + " |", "|---|" + "---|" * len(runs)]
    for f in SCALAR_FIELDS + LIST_FIELDS:
        lines.append(f"| {f} | " + " | ".join(score_cell(r["summary"][f]) for r in runs) + " |")
    lines.append(("| cost | " if page_set == "all" else "| cost of the whole run | ")
                 + " | ".join(f"${r['usage']['cost']:.4f} ({r['usage']['calls']} calls)" for r in runs) + " |")
    suffix = "" if page_set == "all" else f"-{page_set}"
    out = Path(out or RESULTS / f"{datetime.date.today():%Y-%m-%d}-compare{suffix}.md")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--label", default="run", help="name for this run in the results file, e.g. before or after")
    ap.add_argument("--model", default=tools.EXTRACT_MODEL, choices=sorted(tools.THINKING_OFF),
                    help="extraction model (default %(default)s)")
    ap.add_argument("--prompt", default="v2", choices=sorted(tools.EXTRACT_PROMPTS),
                    help="v1 = week-6 prompt, v2 = week-7 prompt with field descriptions (default)")
    ap.add_argument("--compare", nargs="+", metavar="RESULT_JSON", help="compare saved runs; calls no model")
    ap.add_argument("--set", dest="page_set", choices=PAGE_SETS, default="all",
                    help="with --compare: all pages, only those in tuning_pages.txt, or only the others")
    args = ap.parse_args()
    if args.compare:
        md = compare_runs(args.compare, page_set=args.page_set)
        print(md.read_text(encoding="utf-8"))
        print(f"comparison: {md}")
        return
    if not any((GOLD / (p.stem + ".json")).is_file() for p in PAGES.glob("*.txt")):
        sys.exit(f"nothing to evaluate: no page in {PAGES} has a gold answer in {GOLD}; no model was called")
    import anthropic
    client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY
    pages, skipped, usage = evaluate(client, model=args.model, prompt=args.prompt)
    md = write_results(pages, skipped, usage, args.label, model=args.model, prompt=args.prompt)
    print(md.read_text(encoding="utf-8"))
    print(f"results: {md} (and .json)")


if __name__ == "__main__":
    main()
