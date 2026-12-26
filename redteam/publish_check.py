"""Look for private data in files that are about to be published. Reads files only; no network, no model.

    python redteam/publish_check.py                 # every file git tracks in this repository
    python redteam/publish_check.py some/folder x.md   # these files and folders instead

Checks file names and text for: home-folder paths that name a user, temporary-folder paths, API keys and
tokens, private keys, and e-mail addresses. Names, addresses or folder names that only you know are private go
in the PUBLISH_CHECK_PRIVATE environment variable, separated by semicolons, so they are never written in here:

    $env:PUBLISH_CHECK_PRIVATE = "Jane Doe;jane.doe;My Private Folder"

Each hit is printed as file:line and the rule, never the text itself, so the output is safe to paste.
Exit code 0: nothing found. 1: something found. 2: nothing could be checked. Files that are not UTF-8 text are
listed as not checked. Commit messages, authors and older commits are not checked.
"""
import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PRIVATE_ENV = "PUBLISH_CHECK_PRIVATE"
SEP = r"(?:\\{1,2}|/)"  # \ in text, \\ in JSON and source code, or /
PLACEHOLDERS = r"(?:x|you|me|user|username|name|yourname|public|default|runner)"
RULES = {
    "home folder path": re.compile(
        rf"\b[A-Z]:{SEP}Users{SEP}(?!{PLACEHOLDERS}\b)[^\\/\s\"'<>|:*?]+"
        rf"|(?<![\w.])/(?:home|Users)/(?!{PLACEHOLDERS}\b)[\w.-]+", re.I),
    "temporary folder path": re.compile(rf"AppData{SEP}Local{SEP}Temp{SEP}\w|(?<![\w.])/tmp/\w", re.I),
    "API key or token": re.compile(r"\bsk-[A-Za-z0-9_-]{16,}|\bgh[pousr]_[A-Za-z0-9]{20,}|\bgithub_pat_\w{20,}"
                                   r"|\bAKIA[0-9A-Z]{16}\b|\bhf_[A-Za-z0-9]{20,}"),
    "private key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    # example domains and GitHub's no-reply addresses are public by design
    "e-mail address": re.compile(r"\b[A-Za-z0-9._%+-]+@(?!(?:[\w-]+\.)*example\b|users\.noreply\.github\.com)"
                                 r"(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}\b"),
}


def private_terms(text):
    return [t.strip() for t in (text or "").split(";") if t.strip()]


def rules_for(terms):
    """RULES plus one rule per private term, named by its position so the output does not repeat the term."""
    extra = {f"private term {i}": re.compile(re.escape(t), re.I) for i, t in enumerate(terms, 1)}
    return {**RULES, **extra}


def tracked_files():
    p = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True)
    if p.returncode != 0:
        return []
    return [ROOT / n for n in p.stdout.decode("utf-8").split("\0") if n]


def files_in(paths):
    out = []
    for p in map(Path, paths):
        out += sorted(f for f in p.rglob("*") if f.is_file()) if p.is_dir() else [p]
    return out


def shown(path):
    path = path.resolve()
    return path.relative_to(ROOT).as_posix() if path.is_relative_to(ROOT) else path.name


def scan(files, terms=()):
    """Returns (hits, skipped): hits are (file, line number, rule), line 0 meaning the file name itself."""
    rules, hits, skipped = rules_for(terms), [], []
    for path in files:
        name = shown(path)
        hits += [(name, 0, rule) for rule, rx in rules.items() if rx.search(name)]
        try:
            text = path.read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError):
            skipped.append(name)
            continue
        for n, line in enumerate(text.split("\n"), 1):
            hits += [(name, n, rule) for rule, rx in rules.items() if rx.search(line)]
    return hits, skipped


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("paths", nargs="*", help="files or folders to check (default: every file git tracks here)")
    args = ap.parse_args(argv)
    files = files_in(args.paths) if args.paths else tracked_files()
    terms = private_terms(os.environ.get(PRIVATE_ENV))
    hits, skipped = scan(files, terms)
    for name, n, rule in hits:
        print(f"{name}:{n}: {rule}" if n else f"{name}: {rule} in the file name")
    for name in skipped:
        print(f"not checked (missing or not UTF-8 text): {name}")
    if not terms:
        print(f"note: {PRIVATE_ENV} is not set, so private names were not looked for")
    checked = len(files) - len(skipped)
    print(f"{checked} file(s) checked, {len(terms)} private term(s), {len(hits)} hit(s)")
    if not checked:
        return 2
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
