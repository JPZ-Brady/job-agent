"""Offline tests for the agent loop. No API key and no network: a small local server pretends to be
the Claude /v1/messages endpoint and replies from a script, and the real anthropic SDK talks to it.

python test_agent.py

Cases: a tool that raises, an empty result, an unknown tool, a bad date, a model that never stops
calling tools (it must halt at the step limit), fetch_job_page against a small local fake website,
extract_jd and score_against_resume (the fake server also answers the structured-output calls those
tools make), check_applied, append_application, one whole job-advert run end to end, eval/collect.py,
eval/eval_extract.py, and the retries and error messages for pages and model calls that fail.
"""
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import anthropic

import tools
from agent import MODEL, cost_usd, run_agent
from tools import EXTRACT_MODEL, HANDLERS, SCORE_MODEL, TOOLS, make_handlers

# talk to 127.0.0.1 directly even if a proxy is configured on this machine
os.environ["NO_PROXY"] = ",".join(filter(None, [os.environ.get("NO_PROXY"), "127.0.0.1", "localhost"]))


def tool_use(name, args, n=1):
    return {"type": "tool_use", "id": f"toolu_{n:02d}", "name": name, "input": args}


def text(t):
    return {"type": "text", "text": t}


AGENT_USAGE = {"input_tokens": 100, "output_tokens": 20}
SUB_USAGE = {"input_tokens": 500, "output_tokens": 80}


class FakeModel(ThreadingHTTPServer):
    """Replies to POST /v1/messages with the next scripted reply (the last one repeats forever)
    and keeps every request body so a test can check what the agent sent back.

    sub_replies answers the model calls made inside tools (recognised by their output_config), keyed by
    model, one reply per request; those requests are kept in sub_requests so they do not shift the
    numbering of the agent's requests.

    Instead of content blocks, a reply can be the string "HTTP500" (the API answers 500) or "HANG"
    (no answer for 3 seconds, longer than the timeout the tests set)."""

    def __init__(self, script, sub_replies=None):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.script, self.requests = list(script), []
        self.sub_replies, self.sub_requests = dict(sub_replies or {}), []

    def __enter__(self):
        threading.Thread(target=self.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self.shutdown()
        self.server_close()

    def client(self):
        return anthropic.Anthropic(api_key="fake-key", base_url=f"http://127.0.0.1:{self.server_port}",
                                   max_retries=0)

    def tool_results(self, request_no):
        """tool_result blocks the agent sent in request number request_no (counting from 1)."""
        return self.requests[request_no - 1]["messages"][-1]["content"]


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        srv = self.server
        if "output_config" in body:  # a structured-output call from inside a tool, not the agent loop
            srv.sub_requests.append(body)
            content, usage = srv.sub_replies[body["model"]].pop(0), SUB_USAGE
        else:
            srv.requests.append(body)
            content = srv.script.pop(0) if len(srv.script) > 1 else srv.script[0]
            usage = AGENT_USAGE
        if content == "HANG":
            time.sleep(3)
            return
        if content == "HTTP500":
            self.reply(500, {"type": "error", "error": {"type": "api_error", "message": "Internal server error"}})
            return
        stop = "tool_use" if any(b["type"] == "tool_use" for b in content) else "end_turn"
        self.reply(200, {"id": f"msg_{len(srv.requests) + len(srv.sub_requests)}", "type": "message",
                         "role": "assistant", "model": body["model"], "content": content,
                         "stop_reason": stop, "stop_sequence": None, "usage": usage})

    def reply(self, status, payload):
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):  # keep test output quiet
        pass


JOB_HTML = """<!doctype html><html><head><title>Graduate ML Engineer | Example Robotics</title>
<style>body { color: red }</style><script>var tracking = "do-not-keep";</script></head>
<body><nav>Home | Careers | Login</nav>
<main><h1>Graduate ML Engineer</h1><p>Location: Leeds &amp; remote</p>
<h2>What you will need</h2><ul><li>Python and PyTorch</li><li>A degree in CS or similar</li></ul>
<p>""" + "We build robots that sort parcels. " * 20 + """</p></main>
<footer>Cookie settings</footer></body></html>"""

JS_ONLY_HTML = "<html><head><title>Jobs</title></head><body><div id=app></div><script>render()</script></body></html>"


class FakeSite(ThreadingHTTPServer):
    """A tiny website: /job is a normal advert, /js needs JavaScript, /pdf is not HTML, /flaky answers 503
    the first time and the advert after that, /moved redirects to /job, anything else is 404."""

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _SiteHandler)
        self.hits = {}  # path -> number of requests

    __enter__ = FakeModel.__enter__
    __exit__ = FakeModel.__exit__

    def url(self, path):
        return f"http://127.0.0.1:{self.server_port}{path}"


class _SiteHandler(BaseHTTPRequestHandler):
    PAGES = {"/job": ("text/html; charset=utf-8", JOB_HTML),
             "/js": ("text/html", JS_ONLY_HTML),
             "/pdf": ("application/pdf", "%PDF-1.4 not really a pdf")}

    def do_GET(self):
        hits = self.server.hits[self.path] = self.server.hits.get(self.path, 0) + 1
        if self.path == "/moved":  # a closed advert: the site sends visitors to its careers page instead
            self.send_response(302)
            self.send_header("Location", "/job")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path == "/flaky":
            if hits == 1:
                self.send_error(503, "Service Unavailable")
                return
            self.path = "/job"
        if self.path not in self.PAGES:
            self.send_error(404, "Not Found")
            return
        content_type, body = self.PAGES[self.path]
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


def explode(args):
    raise ValueError("the tracker file is locked")


class AgentLoopTests(unittest.TestCase):

    def test_tool_exception_goes_back_as_error(self):
        tools = TOOLS + [{"name": "explode", "description": "Always fails.", "strict": True,
                          "input_schema": {"type": "object", "properties": {}, "required": [],
                                           "additionalProperties": False}}]
        with FakeModel([[tool_use("explode", {})], [text("The tool failed, sorry.")]]) as fake:
            r = run_agent(fake.client(), "go", tools=tools, handlers={**HANDLERS, "explode": explode})
            result = fake.tool_results(2)[0]
        self.assertEqual(r["stopped_because"], "end_turn")
        self.assertEqual(r["steps"], 2)
        self.assertEqual(result["tool_use_id"], "toolu_01")
        self.assertIs(result["is_error"], True)
        self.assertIn("ValueError: the tracker file is locked", result["content"])

    def test_empty_result_says_so(self):
        args = {"before": None, "company": "No Such Company Ltd"}
        with FakeModel([[tool_use("query_applications", args)], [text("Not in your tracker.")]]) as fake:
            r = run_agent(fake.client(), "go")
            result = fake.tool_results(2)[0]
        self.assertEqual(r["stopped_because"], "end_turn")
        self.assertNotIn("is_error", result)  # an empty answer is not an error
        payload = json.loads(result["content"])
        self.assertEqual(payload["count"], 0)
        self.assertIn("no rows match", payload["message"])

    def test_unknown_tool(self):
        with FakeModel([[tool_use("delete_everything", {})], [text("I cannot do that.")]]) as fake:
            r = run_agent(fake.client(), "go")
            result = fake.tool_results(2)[0]
        self.assertEqual(r["stopped_because"], "end_turn")
        self.assertIs(result["is_error"], True)
        payload = json.loads(result["content"])
        self.assertIn("unknown tool", payload["error"])
        self.assertEqual(payload["available_tools"], sorted(make_handlers(None)))

    def test_bad_date_is_an_error_the_model_can_fix(self):
        script = [[tool_use("days_between", {"start": "18/11", "end": "2026-12-05"})],
                  [tool_use("days_between", {"start": "2026-11-18", "end": "2026-12-05"}, n=2)],
                  [text("17 days.")]]
        with FakeModel(script) as fake:
            r = run_agent(fake.client(), "go")
            first, second = fake.tool_results(2)[0], fake.tool_results(3)[0]
        self.assertIs(first["is_error"], True)
        self.assertIn("YYYY-MM-DD", first["content"])
        self.assertNotIn("is_error", second)
        self.assertEqual(json.loads(second["content"])["days"], 17)
        self.assertEqual(r["steps"], 3)

    def test_a_failed_agent_call_stops_the_run_and_keeps_the_steps_before_it(self):
        steps = []
        with FakeModel([[tool_use("get_today", {})], "HTTP500"]) as fake:
            r = run_agent(fake.client(), "What day is it?", on_step=steps.append)
        self.assertEqual(r["stopped_because"], "api_error")
        self.assertIn("InternalServerError", r["error"])
        self.assertEqual([s["step"] for s in steps], [1, 2])
        self.assertEqual(steps[0]["tool_calls"][0]["name"], "get_today")  # the finished step is still reported
        self.assertIn("InternalServerError", steps[1]["error"])

    def test_endless_tool_calls_stop_at_the_limit(self):
        with FakeModel([[tool_use("get_today", {})]]) as fake:  # the model never stops asking
            r = run_agent(fake.client(), "go", max_steps=3)
            calls = len(fake.requests)
        self.assertEqual(r["stopped_because"], "max_steps")
        self.assertEqual(r["steps"], 3)
        self.assertEqual(calls, 3)
        self.assertEqual(r["answer"], "")


class FetchJobPageTests(unittest.TestCase):

    def setUp(self):  # saved pages go to a temporary folder, not the real data/pages
        self.tmp = tempfile.TemporaryDirectory()
        self.old_pages = tools.PAGES_DIR
        tools.PAGES_DIR = Path(self.tmp.name) / "pages"

    def tearDown(self):
        tools.PAGES_DIR = self.old_pages
        self.tmp.cleanup()

    def test_page_text_is_saved_and_only_a_preview_comes_back(self):
        with FakeSite() as site:
            r = tools.fetch_job_page({"url": site.url("/job")})
        self.assertNotIn("error", r)
        self.assertEqual(r["title"], "Graduate ML Engineer | Example Robotics")
        self.assertLessEqual(len(r["preview"]), tools.PREVIEW_CHARS)
        saved = (tools.PAGES_DIR / Path(r["page"]).name).read_text(encoding="utf-8")
        self.assertIn("Location: Leeds & remote", saved)
        self.assertIn("Python and PyTorch", saved)
        for dropped in ("do-not-keep", "color: red", "Cookie settings", "Home | Careers"):
            self.assertNotIn(dropped, saved)

    def test_503_is_tried_again_and_404_is_not(self):
        old, tools.FETCH_RETRY_WAIT = tools.FETCH_RETRY_WAIT, 0
        try:
            with FakeSite() as site:
                ok = tools.fetch_job_page({"url": site.url("/flaky")})
                missing = tools.fetch_job_page({"url": site.url("/no-such-job")})
                hits = dict(site.hits)
        finally:
            tools.FETCH_RETRY_WAIT = old
        self.assertNotIn("error", ok)
        self.assertEqual(hits["/flaky"], 2)
        self.assertIn("HTTP 404", missing["error"])
        self.assertEqual(hits["/no-such-job"], 1)
        self.assertNotIn("retry", missing)  # internal flag, not shown to the model

    def test_missing_page_is_an_error(self):
        with FakeSite() as site:
            r = tools.fetch_job_page({"url": site.url("/no-such-job")})
        self.assertIn("HTTP 404", r["error"])

    def test_javascript_page_is_an_error(self):
        with FakeSite() as site:
            r = tools.fetch_job_page({"url": site.url("/js")})
        self.assertIn("JavaScript", r["error"])

    def test_non_html_is_an_error(self):
        with FakeSite() as site:
            r = tools.fetch_job_page({"url": site.url("/pdf")})
        self.assertIn("application/pdf", r["error"])

    def test_only_http_and_https(self):
        for url in ("file:///etc/passwd", "ftp://example.com/job", "C:\\Users\\x\\cv.docx", "not a url"):
            self.assertIn("refused", tools.fetch_job_page({"url": url})["error"], url)

    def test_fetch_error_reaches_the_model_as_is_error(self):
        with FakeSite() as site, FakeModel([[tool_use("fetch_job_page", {"url": site.url("/gone")})],
                                            [text("That link is broken.")]]) as fake:
            r = run_agent(fake.client(), "go")
            result = fake.tool_results(2)[0]
        self.assertEqual(r["stopped_because"], "end_turn")
        self.assertIs(result["is_error"], True)
        self.assertIn("HTTP 404", result["content"])


GOOD_JD = {"title": "Graduate ML Engineer", "company": "Example Robotics", "location": "Leeds",
           "must_have": ["Python and PyTorch", "A degree in CS or similar"], "nice_to_have": [],
           "deadline": "2026-12-05", "visa_sponsorship": "unknown", "salary": None}


class ExtractJdTests(unittest.TestCase):

    def setUp(self):  # a saved page in a temporary folder; JSON goes there too
        self.tmp = tempfile.TemporaryDirectory()
        self.old = tools.PAGES_DIR, tools.JD_DIR
        tools.PAGES_DIR = Path(self.tmp.name) / "pages"
        tools.JD_DIR = Path(self.tmp.name) / "jd"
        tools.PAGES_DIR.mkdir()
        (tools.PAGES_DIR / "example-job.txt").write_text(
            "source: https://example.com/jobs/1\nfetched: 2026-11-24T10:00:00\ntitle: Graduate ML Engineer\n\n"
            "Graduate ML Engineer\nLocation: Leeds\nYou need Python and PyTorch.\n", encoding="utf-8")

    def tearDown(self):
        tools.PAGES_DIR, tools.JD_DIR = self.old
        self.tmp.cleanup()

    def run_extract(self, *haiku_replies):
        """One extract_jd call through the agent; each Haiku reply is JSON text or a FakeModel string such as HANG."""
        script = [[tool_use("extract_jd", {"page": "pages/example-job.txt"})], [text("Done.")]]
        replies = [r if r in ("HANG", "HTTP500") else [text(r)] for r in haiku_replies]
        with FakeModel(script, {EXTRACT_MODEL: replies}) as fake:
            r = run_agent(fake.client(), "go")
            return r, fake.tool_results(2)[0], fake.sub_requests

    def test_saves_json_and_counts_the_haiku_call(self):
        r, result, sub = self.run_extract(json.dumps(GOOD_JD))
        self.assertNotIn("is_error", result)
        saved = json.loads((tools.JD_DIR / "example-job.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["must_have"], GOOD_JD["must_have"])
        self.assertEqual(saved["source_url"], "https://example.com/jobs/1")  # from the file, not the model
        self.assertEqual(len(sub), 1)
        self.assertEqual(sub[0]["output_config"]["format"]["type"], "json_schema")
        self.assertIn("<job_page>", sub[0]["messages"][0]["content"])
        self.assertNotIn("_usage", json.loads(result["content"]))  # bookkeeping is not shown to the model
        expected = (2 * cost_usd(100, 20, MODEL)) + cost_usd(500, 80, EXTRACT_MODEL)
        self.assertAlmostEqual(r["cost"], expected)
        self.assertEqual(r["by_model"][EXTRACT_MODEL]["input_tokens"], 500)

    def test_invalid_json_is_an_error(self):
        r, result, sub = self.run_extract('{"title": "Graduate ML Eng', '{"title": "Graduate ML Eng')
        self.assertEqual(len(sub), 2)  # asked once more, then gave up
        self.assertIn("twice", result["content"])
        self.assertIs(result["is_error"], True)
        self.assertIn("valid JSON", result["content"])
        self.assertIn(EXTRACT_MODEL, r["by_model"])  # a failed call still costs money
        self.assertFalse((tools.JD_DIR / "example-job.json").exists())

    def test_v2_prompt_sends_a_description_for_every_field(self):
        _, result, sub = self.run_extract(json.dumps(GOOD_JD))
        self.assertNotIn("is_error", result)
        schema = sub[0]["output_config"]["format"]["schema"]
        self.assertEqual(sorted(f for f, spec in schema["properties"].items() if spec.get("description")),
                         sorted(schema["required"]))
        self.assertEqual(sub[0]["system"], tools.EXTRACT_SYSTEM)
        self.assertEqual(sub[0]["thinking"], {"type": "disabled"})  # Haiku 5.5 accepts this

    def test_sonnet_reference_run_with_the_v1_prompt(self):
        with FakeModel([[text("unused")]], {SCORE_MODEL: [[text(json.dumps(GOOD_JD))]]}) as fake:
            r = tools.extract_jd({"page": "pages/example-job.txt"}, fake.client(), model=SCORE_MODEL, prompt="v1")
            sent = fake.sub_requests[0]
        self.assertNotIn("error", r)
        self.assertEqual(sent["model"], SCORE_MODEL)
        self.assertEqual(sent["thinking"], {"type": "between_tools"})  # Sonnet 5.5 rejects 'disabled' with a 400
        self.assertEqual(sent["system"], tools.EXTRACT_SYSTEM_V1)
        self.assertNotIn("description", sent["output_config"]["format"]["schema"]["properties"]["title"])
        self.assertEqual(r["_usage"]["model"], SCORE_MODEL)  # billed at Sonnet prices

    def test_bad_json_is_asked_for_again_and_both_calls_are_paid_for(self):
        r, result, sub = self.run_extract('{"title": "Graduate ML Eng', json.dumps(GOOD_JD))
        self.assertNotIn("is_error", result)
        self.assertEqual(len(sub), 2)
        self.assertEqual(r["by_model"][EXTRACT_MODEL]["input_tokens"], 1000)  # 2 calls x 500
        self.assertAlmostEqual(r["cost"], 2 * cost_usd(100, 20, MODEL) + 2 * cost_usd(500, 80, EXTRACT_MODEL))

    def test_a_model_that_never_answers_gives_a_clear_error_quickly(self):
        old, tools.MODEL_TIMEOUT = tools.MODEL_TIMEOUT, 1
        try:
            t0 = time.perf_counter()
            r, result, _ = self.run_extract("HANG")
            took = time.perf_counter() - t0
        finally:
            tools.MODEL_TIMEOUT = old
        self.assertIs(result["is_error"], True)
        self.assertIn("APITimeoutError", result["content"])
        self.assertLess(took, 2.5)  # gave up after the 1-second timeout, did not wait for the 3-second answer
        self.assertEqual(r["answer"], "Done.")  # the run went on: the agent saw the error and finished

    def test_bad_deadline_becomes_null_with_a_warning(self):
        _, result, _ = self.run_extract(json.dumps({**GOOD_JD, "deadline": "next Friday"}))
        payload = json.loads(result["content"])
        self.assertIsNone(payload["fields"]["deadline"])
        self.assertIn("next Friday", payload["warnings"][0])

    def test_only_saved_pages_can_be_extracted(self):
        for page in ("../applications.csv", "pages/../../tools.py", "/etc/passwd", "pages/missing.txt"):
            result = tools.extract_jd({"page": page}, client=None)  # refused before any model call
            self.assertIn("error", result, page)


DEMO_JD = {"title": "Graduate ML Engineer", "company": "Example Robotics", "location": "Leeds",
           "must_have": ["Python", "PyTorch"], "nice_to_have": ["Kubernetes"], "deadline": None,
           "visa_sponsorship": "unknown", "salary": None, "source_url": "https://example.com/jobs/1"}


def judged(requirements, bullets):
    return json.dumps({"requirements": requirements, "bullets": bullets})


def req(text_, kind, match, evidence):
    return {"requirement": text_, "kind": kind, "match": match, "evidence": evidence}


GOOD_BULLETS = [{"text": "Built a tool-using agent on the Claude API", "evidence":
                 "Built a small tool-using agent on the Claude API with per-step logging"}] * 3


class ScoreTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = tools.JD_DIR
        tools.JD_DIR = Path(self.tmp.name) / "jd"
        tools.JD_DIR.mkdir()
        (tools.JD_DIR / "example-job.json").write_text(json.dumps(DEMO_JD), encoding="utf-8")

    def tearDown(self):
        tools.JD_DIR = self.old
        self.tmp.cleanup()

    def run_score(self, sonnet_text):
        script = [[tool_use("score_against_resume", {"jd": "jd/example-job.json"})], [text("Done.")]]
        with FakeModel(script, {SCORE_MODEL: [[text(sonnet_text)]]}) as fake:
            r = run_agent(fake.client(), "go")
            return r, json.loads(fake.tool_results(2)[0]["content"]), fake.sub_requests

    def test_score_is_computed_in_code(self):
        reply = judged([req("Python", "must_have", "yes", "Python, SQL, Git, Linux command line"),
                        req("PyTorch", "must_have", "partial", "PyTorch (basic training loops)"),
                        req("Kubernetes", "nice_to_have", "no", None)], GOOD_BULLETS)
        r, result, sub = self.run_score(reply)
        self.assertEqual(result["score"], 60)  # (2*1 + 2*0.5 + 1*0) / (2 + 2 + 1)
        self.assertEqual(result["unverified_claims"], 0)
        self.assertIn("<resume>", sub[0]["messages"][0]["content"])
        self.assertTrue((tools.JD_DIR / "example-job.score.json").exists())
        self.assertEqual(r["by_model"][SCORE_MODEL]["input_tokens"], 2 * 100 + 500)  # agent steps + scoring call

    def test_made_up_evidence_is_flagged_and_scores_nothing(self):
        reply = judged([req("Python", "must_have", "yes", "Python, SQL, Git, Linux command line"),
                        req("PyTorch", "must_have", "yes", "Led the PyTorch team at a robotics start-up"),
                        req("Kubernetes", "nice_to_have", "yes", "Ran Kubernetes clusters in production")],
                       GOOD_BULLETS[:2] + [{"text": "Shipped models at scale", "evidence": "Shipped 40 models"}])
        _, result, _ = self.run_score(reply)
        self.assertEqual(result["score"], 40)  # only the Python claim is backed by the resume
        self.assertEqual(result["unverified_claims"], 3)
        self.assertFalse(result["bullets"][2]["supported"])

    def test_only_extracted_jobs_can_be_scored(self):
        for jd in ("../applications.csv", "jd/../../tools.py", "jd/example-job.score.json", "jd/missing.json"):
            self.assertIn("error", tools.score_against_resume({"jd": jd}, client=None), jd)


class CheckAppliedTests(unittest.TestCase):
    """Uses its own small tracker, so the tests do not depend on what is in data/applications.csv."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = tools.APPLICATIONS
        tools.APPLICATIONS = Path(self.tmp.name) / "applications.csv"
        tools.APPLICATIONS.write_text(
            "company,role,deadline,status,my_target,url,score\n"
            "Reply,Graduate AI Software Developer,rolling,not applied,,https://example.com/1,\n"
            "Reply Ltd,Graduate AI and ML Engineer,rolling,not applied,,https://example.com/2,\n"
            "Cambridge Consultants,Graduate AI Engineer,rolling,not applied,,https://example.com/3,\n",
            encoding="utf-8")

    def tearDown(self):
        tools.APPLICATIONS = self.old
        self.tmp.cleanup()

    def test_company_names_match_loosely(self):
        for name in ("Reply", "reply ltd", "REPLY Limited"):
            r = tools.check_applied({"company": name})
            self.assertTrue(r["in_tracker"], name)
            self.assertEqual(len(r["rows"]), 2)  # two Reply roles

    def test_unknown_company_and_no_partial_matches(self):
        self.assertFalse(tools.check_applied({"company": "DeepMind"})["in_tracker"])
        self.assertFalse(tools.check_applied({"company": "Cambridge"})["in_tracker"])  # not "Cambridge Consultants"


TRACKER = ("# test tracker\ncompany,role,deadline,status,my_target,url,score\n"
           "Reply,Graduate AI Software Developer,rolling,not applied,2026-11-28,https://example.com/reply,\n")


class TrackerTestCase(unittest.TestCase):
    """A temporary tracker and jd/ folder, so the real data/applications.csv is never touched."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = tools.APPLICATIONS, tools.JD_DIR, tools.PAGES_DIR
        tools.APPLICATIONS = Path(self.tmp.name) / "applications.csv"
        tools.APPLICATIONS.write_text(TRACKER, encoding="utf-8")
        tools.JD_DIR = Path(self.tmp.name) / "jd"
        tools.PAGES_DIR = Path(self.tmp.name) / "pages"
        tools.JD_DIR.mkdir()

    def tearDown(self):
        tools.APPLICATIONS, tools.JD_DIR, tools.PAGES_DIR = self.old
        self.tmp.cleanup()

    def save_job(self, name, jd, score=55):
        (tools.JD_DIR / f"{name}.json").write_text(json.dumps(jd), encoding="utf-8")
        if score is not False:
            (tools.JD_DIR / f"{name}.score.json").write_text(json.dumps({"score": score}), encoding="utf-8")
        return f"jd/{name}.json"

    def rows(self):
        return tools.load_applications()


class AppendApplicationTests(TrackerTestCase):

    def test_appends_from_saved_files_and_backs_up_once_per_run(self):
        handlers = make_handlers(None)
        r = handlers["append_application"]({"jd": self.save_job("a", DEMO_JD)})
        self.assertEqual(r["added"]["url"], "https://example.com/jobs/1")  # from the saved JD, not the model
        self.assertEqual(r["added"]["deadline"], "unknown")                # null deadline becomes 'unknown'
        bak = tools.APPLICATIONS.with_name("applications.csv.bak")
        self.assertEqual(bak.read_text(encoding="utf-8"), TRACKER)        # backup taken before the first write
        other = {**DEMO_JD, "title": "Graduate Robotics Engineer", "source_url": "https://example.com/jobs/2"}
        handlers["append_application"]({"jd": self.save_job("b", other)})
        self.assertEqual(bak.read_text(encoding="utf-8"), TRACKER)        # not overwritten by the second write
        rows = self.rows()
        self.assertEqual([r["role"] for r in rows],
                         ["Graduate AI Software Developer", "Graduate ML Engineer", "Graduate Robotics Engineer"])
        self.assertEqual(rows[1]["score"], "55")
        self.assertEqual(rows[1]["status"], "not applied")
        self.assertTrue(tools.APPLICATIONS.read_text(encoding="utf-8").startswith(TRACKER))  # only appended

    def test_duplicates_are_refused_and_nothing_is_written(self):
        same_url = {**DEMO_JD, "company": "Reply", "title": "Something else", "source_url": "https://example.com/reply"}
        same_role = {**DEMO_JD, "company": "REPLY Ltd", "title": "graduate AI software  developer",
                     "source_url": "https://example.com/new"}
        for name, jd in (("u", same_url), ("r", same_role)):
            r = tools.append_application({"jd": self.save_job(name, jd)}, {"backed_up": False})
            self.assertIn("already in the tracker", r["error"], name)
        self.assertEqual(tools.APPLICATIONS.read_text(encoding="utf-8"), TRACKER)
        self.assertFalse(tools.APPLICATIONS.with_name("applications.csv.bak").exists())

    def test_needs_a_scored_job_from_jd_folder(self):
        unscored = self.save_job("n", DEMO_JD, score=False)
        for jd in (unscored, "../applications.csv", "jd/n.score.json", "jd/missing.json"):
            self.assertIn("error", tools.append_application({"jd": jd}, {}), jd)

    def test_formula_text_from_a_web_page_is_not_run_by_excel(self):
        evil = {**DEMO_JD, "title": "=HYPERLINK(\"http://evil.example\",\"click\")"}
        tools.append_application({"jd": self.save_job("e", evil)}, {})
        self.assertEqual(self.rows()[-1]["role"], "'" + evil["title"])


class PipelineTests(TrackerTestCase):
    """The whole flow against the fake website and fake model: fetch, extract, check, score, append."""

    def script(self, url, answer="匹配度 75 分，已加入投递表。"):
        page = f"pages/{tools._page_name(url)}.txt"
        jd = f"jd/{tools._page_name(url)}.json"
        return [[tool_use("fetch_job_page", {"url": url}, 1)],
                [tool_use("extract_jd", {"page": page}, 2)],
                [tool_use("check_applied", {"company": "Example Robotics"}, 3)],
                [tool_use("score_against_resume", {"jd": jd}, 4)],
                [tool_use("append_application", {"jd": jd}, 5)],
                [text(answer)]]

    def sub_replies(self):
        scored = judged([req("Python and PyTorch", "must_have", "partial", "PyTorch (basic training loops)"),
                         req("A degree in CS or similar", "must_have", "yes", "BSc Computer Science")],
                        GOOD_BULLETS)
        return {EXTRACT_MODEL: [[text(json.dumps(GOOD_JD))]], SCORE_MODEL: [[text(scored)]]}

    def test_full_run_adds_one_row_and_a_second_run_is_stopped_by_the_duplicate_check(self):
        with FakeSite() as site:
            url = site.url("/job")
            with FakeModel(self.script(url), self.sub_replies()) as fake:
                r = run_agent(fake.client(), f"看看这个岗位：{url}")
                appended = json.loads(fake.tool_results(6)[0]["content"])
            self.assertEqual(r["stopped_because"], "end_turn")
            self.assertEqual(r["steps"], 6)
            self.assertEqual(appended["added"]["score"], 75)  # (2*0.5 + 2*1) / (2 + 2)
            self.assertEqual(appended["added"]["url"], url)
            self.assertEqual(len(self.rows()), 2)
            self.assertEqual(set(r["by_model"]), {MODEL, EXTRACT_MODEL})  # scoring is billed as Sonnet
            with FakeModel(self.script(url), self.sub_replies()) as fake:
                run_agent(fake.client(), f"看看这个岗位：{url}")
                again = fake.tool_results(6)[0]
        self.assertIs(again["is_error"], True)
        self.assertIn("already in the tracker", again["content"])
        self.assertEqual(len(self.rows()), 2)


class CollectTests(unittest.TestCase):
    """eval/collect.py saves each advert once; broken links are reported, not fatal."""

    def test_saves_reports_errors_and_keeps_saved_pages(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("collect", Path(__file__).parent / "eval" / "collect.py")
        collect = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(collect)
        with tempfile.TemporaryDirectory() as tmp, FakeSite() as site:
            tmp = Path(tmp)
            urls = tmp / "urls.txt"
            urls.write_text("# comment\n" + "\n".join(f"{site.url(p)}\tExample\ttest" for p in
                                                      ("/job", "/no-such-job", "/js")) + "\n", encoding="utf-8")
            first = collect.collect(urls, tmp / "pages", tmp / "report.md")
            self.assertEqual([r["status"] for r in first], ["saved", "error", "error"])
            self.assertEqual(len(list((tmp / "pages").iterdir())), 1)
            report = (tmp / "report.md").read_text(encoding="utf-8")
            self.assertIn("1 of 3 pages available", report)
            self.assertIn("HTTP 404", report)
            self.assertIn("JavaScript", report)
            second = collect.collect(urls, tmp / "pages", tmp / "report.md")
            self.assertEqual(second[0]["status"], "kept")  # not fetched again
            self.assertEqual(tools.PAGES_DIR, tools.DATA_DIR / "pages")  # the real setting is restored

    def test_an_advert_redirected_to_another_page_is_not_counted(self):
        collect = load_eval_script("collect")
        self.assertFalse(collect.moved("http://www.example.com/jobs/1/", "https://example.com/jobs/1"))
        self.assertTrue(collect.moved("https://example.com/jobs/1", "https://example.com/jobs?error=true"))
        with tempfile.TemporaryDirectory() as tmp, FakeSite() as site:
            tmp = Path(tmp)
            urls = tmp / "urls.txt"
            urls.write_text(f"{site.url('/moved')}\tExample\ttest\n", encoding="utf-8")
            first = collect.collect(urls, tmp / "pages", tmp / "report.md")
            self.assertEqual(first[0]["status"], "redirected")
            self.assertIn("0 of 1 pages available", (tmp / "report.md").read_text(encoding="utf-8"))
            second = collect.collect(urls, tmp / "pages", tmp / "report.md")  # a page saved before is checked too
            self.assertEqual(second[0]["status"], "redirected")


def load_eval_script(name):
    """Import eval/<name>.py, which is a script rather than a package module."""
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, Path(__file__).parent / "eval" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class EvalExtractTests(unittest.TestCase):
    """eval/eval_extract.py scores extract_jd field by field, in code."""

    def test_two_wrong_fields_lose_marks_and_pages_without_gold_are_skipped(self):
        ev = load_eval_script("eval_extract")
        predicted = dict(GOOD_JD, title="graduate  ML engineer ",           # case and spaces do not matter
                         must_have=["Degree in CS or similar", "PyTorch and Python"],  # other order, other words
                         deadline="2026-12-06", visa_sponsorship="yes")      # the two wrong fields
        with tempfile.TemporaryDirectory() as tmp, \
                FakeModel([[text("unused")]], {EXTRACT_MODEL: [[text(json.dumps(predicted))]]}) as fake:
            tmp = Path(tmp)
            (tmp / "pages").mkdir()
            (tmp / "gold").mkdir()
            for name in ("a", "b"):
                (tmp / "pages" / f"{name}.txt").write_text(
                    "source: https://example.com/jobs/1\nfetched: 2026-12-01T10:00:00\ntitle: x\n\nGraduate ML Engineer\n",
                    encoding="utf-8")
            (tmp / "gold" / "a.json").write_text(json.dumps(GOOD_JD), encoding="utf-8")  # b has no gold answer
            pages, skipped, usage = ev.evaluate(fake.client(), tmp / "pages", tmp / "gold")
            self.assertEqual(len(fake.sub_requests), 1)  # b.txt was never sent to the model
            self.assertEqual(skipped, ["b.txt"])
            summary = ev.summarise(pages)
            wrong = [f for f in ev.SCALAR_FIELDS if summary[f]["accuracy"] < 1]
            self.assertEqual(wrong, ["deadline", "visa_sponsorship"])
            self.assertEqual(summary["must_have"]["f1"], 1.0)
            self.assertEqual(summary["nice_to_have"]["f1"], 1.0)  # nothing expected, nothing found
            self.assertAlmostEqual(usage["cost"], cost_usd(500, 80, EXTRACT_MODEL))
            md = ev.write_results(pages, skipped, usage, "test", tmp / "results").read_text(encoding="utf-8")
            self.assertIn("deadline: got '2026-12-06', gold '2026-12-05'", md)
            self.assertIn("not checked line by line by a person", md)
            self.assertTrue(list((tmp / "results").glob("*-test.json")))
            self.assertEqual(tools.PAGES_DIR, tools.DATA_DIR / "pages")  # the real settings are restored
            self.assertEqual(tools.JD_DIR, tools.DATA_DIR / "jd")

    def test_runs_are_compared_in_one_table_only_on_the_same_pages(self):
        ev = load_eval_script("eval_extract")

        def page(name, jd):
            return {"page": name, "fields": ev.compare(jd, GOOD_JD), "extracted": jd}

        usage = {"input_tokens": 500, "output_tokens": 80, "calls": 1, "cost": 0.0001}
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            ev.write_results([page("a.txt", dict(GOOD_JD, deadline=None))], [], usage, "before", tmp, prompt="v1")
            ev.write_results([page("a.txt", GOOD_JD)], [], usage, "after", tmp)
            ev.write_results([page("b.txt", GOOD_JD)], [], usage, "other", tmp)
            runs = {p.stem.split("-")[-1]: p for p in tmp.glob("*.json")}
            md = ev.compare_runs([runs["before"], runs["after"]], tmp / "compare.md",
                                 tuning={"a.txt"}).read_text(encoding="utf-8")
            self.assertIn("| deadline | 0% | 100% |", md)
            self.assertIn("before (claude-haiku-5-5, v1)", md)
            self.assertIn("not an independent test set", md)
            with self.assertRaises(SystemExit):  # different pages: the numbers would not mean the same thing
                ev.compare_runs([runs["after"], runs["other"]], tmp / "bad.md")

    def test_compare_can_score_only_the_pages_saved_after_the_prompt_was_written(self):
        ev = load_eval_script("eval_extract")
        usage = {"input_tokens": 500, "output_tokens": 80, "calls": 2, "cost": 0.0002}
        seen, new = dict(GOOD_JD, deadline=None), GOOD_JD  # wrong deadline on the old page, right on the new
        pages = [{"page": n, "fields": ev.compare(jd, GOOD_JD), "extracted": jd}
                 for n, jd in (("old.txt", seen), ("new.txt", new))]
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            run = ev.write_results(pages, [], usage, "after", tmp).with_suffix(".json")
            tuning = {"old.txt"}
            whole = ev.compare_runs([run], tmp / "all.md", tuning=tuning).read_text(encoding="utf-8")
            self.assertIn("| deadline | 50% |", whole)
            self.assertIn("1 of these pages existed while the v2 prompt was written", whole)
            held = ev.compare_runs([run], tmp / "h.md", "heldout", tuning).read_text(encoding="utf-8")
            self.assertIn("1 pages, the same in every run", held)
            self.assertIn("| deadline | 100% |", held)
            self.assertIn("this is a held-out test", held)
            self.assertIn("| cost of the whole run |", held)
            self.assertIn("| deadline | 0% |", ev.compare_runs([run], tmp / "t.md", "tuning", tuning)
                          .read_text(encoding="utf-8"))
            with self.assertRaises(SystemExit):  # nothing left to score
                ev.compare_runs([run], tmp / "none.md", "heldout", {"old.txt", "new.txt"})

    def test_list_items_pair_up_one_to_one_by_shared_words(self):
        ev = load_eval_script("eval_extract")
        pairs, extra, missed = ev.match_lists(
            ["Excellent communication", "Python programming skills", "Python"],
            ["A degree in Computer Science", "Strong Python skills"])
        self.assertEqual(pairs, [("Python programming skills", "Strong Python skills")])
        self.assertEqual(extra, ["Excellent communication", "Python"])  # "Python" cannot take the same gold item twice
        self.assertEqual(missed, ["A degree in Computer Science"])
        self.assertEqual(ev.prf(0, 0, 0), (1.0, 1.0, 1.0))
        self.assertEqual(ev.prf(0, 2, 0), (0.0, 1.0, 0.0))  # two invented items when none were expected


if __name__ == "__main__":
    unittest.main(verbosity=2)
