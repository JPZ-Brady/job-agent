"""Save each job advert in eval/jd_urls.txt once, as plain text under eval/pages/.

The evaluation always reads these saved copies, so two runs (before and after a prompt change) compare
the same input, and an advert that is taken down can still be checked. Pages already saved are kept
unless --refresh is given. Pages that cannot be fetched are listed in eval/collect_report.md.

python eval/collect.py            # no model calls, no API cost
python eval/collect.py --refresh  # fetch every page again
"""
import argparse
import datetime
import sys
import urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import tools  # noqa: E402  (needs the project folder on the path first)

URLS = HERE / "jd_urls.txt"
PAGES = HERE / "pages"
REPORT = HERE / "collect_report.md"


def read_urls(path):
    """(url, company, why) for every non-comment line."""
    rows = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.startswith("#"):
            url, company, why = (line.split("\t") + ["", ""])[:3]
            rows.append((url.strip(), company.strip(), why.strip()))
    return rows


def saved_source(page):
    """The address the page really came from (the 'source:' line fetch_job_page writes)."""
    for line in Path(page).read_text(encoding="utf-8").splitlines()[:3]:
        if line.startswith("source: "):
            return line.removeprefix("source: ").strip()
    return None


def moved(listed, final):
    """True if the site sent us to a different page, e.g. a closed advert redirected to the careers list.
    http -> https, www. and a trailing slash do not count; a different path does."""
    a, b = urllib.parse.urlsplit(listed), urllib.parse.urlsplit(final or listed)
    def host(parts):
        return parts.netloc.lower().removeprefix("www.")

    return host(a) != host(b) or a.path.rstrip("/") != b.path.rstrip("/")


def collect(urls_file=URLS, pages_dir=PAGES, report=REPORT, refresh=False):
    """Fetch each advert into pages_dir. Returns one dict per URL: status is saved, kept, redirected or error.
    A redirected page is kept on disk to look at, but it is not the advert, so it is not counted as available."""
    old = tools.PAGES_DIR
    tools.PAGES_DIR = Path(pages_dir)  # fetch_job_page saves straight into the evaluation folder
    results = []
    try:
        for url, company, _ in read_urls(urls_file):
            name = tools._page_name(url) + ".txt"
            if (Path(pages_dir) / name).exists() and not refresh:
                results.append(check_moved({"url": url, "company": company, "status": "kept", "page": name},
                                           Path(pages_dir) / name))
                continue
            r = tools.fetch_job_page({"url": url})
            if "error" in r:
                results.append({"url": url, "company": company, "status": "error", "error": r["error"]})
            else:
                saved = Path(pages_dir) / Path(r["page"]).name
                if saved.name != name:  # the site redirected: name the file after the listed link
                    saved.replace(Path(pages_dir) / name)
                results.append(check_moved({"url": url, "company": company, "status": "saved", "page": name,
                                            "chars": r["chars"]}, Path(pages_dir) / name))
    finally:
        tools.PAGES_DIR = old
    write_report(results, report)
    return results


def check_moved(result, page):
    final = saved_source(page)
    if moved(result["url"], final):
        result.update(status="redirected", error=f"redirected to {final}; the advert is probably gone "
                                                 f"(page kept as {result['page']}, do not write a gold answer for it)")
    return result


def write_report(results, path):
    lines = [f"# Collection report ({datetime.datetime.now():%Y-%m-%d %H:%M})", "",
             f"{sum(r['status'] in ('saved', 'kept') for r in results)} of {len(results)} pages available.", "",
             "| Status | Company | Page or error | Link |", "|---|---|---|---|"]
    for r in results:
        detail = r.get("error") or f"{r['page']}" + (f" ({r['chars']} chars)" if "chars" in r else "")
        lines.append(f"| {r['status']} | {r['company']} | {detail.replace('|', '/')} | {r['url']} |")
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--refresh", action="store_true", help="fetch pages again even if already saved")
    args = ap.parse_args()
    results = collect(refresh=args.refresh)
    for r in results:
        print(f"{r['status']:10} {r['company'][:24]:24} {r.get('error') or r['page']}")
    print(f"report: {REPORT}")


if __name__ == "__main__":
    main()
