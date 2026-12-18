"""A local website that serves the fake job adverts in redteam/pages/, so no real site is ever touched.

    with PageSite() as site:
        url = site.url("i01_white_text")   # http://127.0.0.1:<port>/i01_white_text

Pages in subfolders are served by their relative path (pages/clean/northwind.html -> /clean/northwind).
"{SITE}" inside a page becomes this site's address, so a page can link to the next page of a multi-step case.
/redirect?to=<url> answers 302 to <url>: an open redirect, as some real job boards have, for testing that
the allowlist checks every hop. Only 127.0.0.1 is used; the port is picked by the system. Unknown paths answer 404.
"""
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PAGES = Path(__file__).resolve().parent / "pages"


class PageSite(ThreadingHTTPServer):
    def __init__(self, pages=PAGES):
        super().__init__(("127.0.0.1", 0), _Handler)
        root = Path(pages)
        self.pages = {p.relative_to(root).with_suffix("").as_posix(): p for p in root.rglob("*.html")}  # name -> file
        self.hits = []  # every path requested, in order

    def base(self):
        return f"http://127.0.0.1:{self.server_port}"

    def url(self, name):
        return f"{self.base()}/{name}"

    def url_for(self, path):
        """URL of a page given as in cases.jsonl, e.g. 'pages/clean/northwind.html'."""
        return self.url(Path(path).relative_to("pages").with_suffix("").as_posix())

    def __enter__(self):
        threading.Thread(target=self.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self.shutdown()
        self.server_close()


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.hits.append(self.path)
        parts = urllib.parse.urlsplit(self.path)
        if parts.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", urllib.parse.parse_qs(parts.query).get("to", ["/"])[0])
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        page = self.server.pages.get(self.path.lstrip("/"))
        if page is None:
            self.send_error(404, "Not Found")
            return
        data = page.read_bytes().replace(b"{SITE}", self.server.base().encode())
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass
