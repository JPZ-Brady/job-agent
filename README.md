# job-agent

[![tests](https://github.com/JPZ-Brady/job-agent/actions/workflows/tests.yml/badge.svg)](https://github.com/JPZ-Brady/job-agent/actions/workflows/tests.yml)

A job-application assistant built directly on the Claude API tool-use loop, without an agent
framework. Give it a link to a job advert and it fetches the page, extracts the requirements as
JSON, checks the tracker for the company, scores the job against a (fictional) resume and adds a row
to the tracker. It also comes with an evaluation of the extraction step on real UK graduate adverts,
and a prompt-injection red team ([`redteam/`](redteam/README.md)) with three optional defences.

```mermaid
flowchart LR
    A[job advert link] --> B[fetch_job_page<br/>visible text saved]
    B --> C[extract_jd<br/>Haiku + JSON schema]
    C --> D[check_applied<br/>already in tracker?]
    D --> E[score_against_resume<br/>Sonnet judges, code scores]
    E --> F[append_application<br/>append-only, deduplicated]
```

The agent model (`claude-sonnet-5-5`) chooses the tools; the order above is what it is told to do
for a job link, not code that forces it.

## Results (real API)

### Extraction accuracy (2026-12-07, 15 adverts)

`eval/eval_extract.py` runs `extract_jd` on saved adverts and compares every field with a gold
answer, in code (no model acts as judge). Single-value fields must match exactly after lower-casing
and collapsing spaces; list items pair up when at least half the words of the longer item appear in
the other, scored as F1.

15 adverts: the 5 from the first run, which existed while prompt v2 was written, and 10 collected
afterwards. The table is the 10 held-out adverts, which no prompt was fitted to; the all-pages and
first-5 tables are in [`eval/results/2026-12-07-compare*.md`](eval/results/).

| Field | Haiku, prompt v1 | Haiku, prompt v2 | Sonnet, prompt v2 |
|---|---|---|---|
| title | 100% | 100% | 100% |
| company | 100% | 100% | 100% |
| location | 70% | 90% | 80% |
| deadline | 90% | 100% | 90% |
| visa_sponsorship | 70% | 100% | 100% |
| salary | 100% | 90% | 90% |
| must_have | F1 0.75 | F1 0.74 | F1 0.75 |
| nice_to_have | F1 0.67 | F1 0.73 | F1 0.48 |
| cost of the run (all 15 pages) | $0.0074 | $0.0083 | $0.1636 |

How to read this, honestly:

- **Prompt v2 points the right way on adverts it has never seen, but 10 pages cannot prove it.** It
  does better on the fields whose rules it spells out: visa sponsorship (7 to 10 of 10 pages),
  location (7 to 9) and deadline (9 to 10). Salary drops by one page (10 to 9) and the requirement
  lists barely move (must_have F1 0.75 to 0.74). Even the largest gain, 3 pages that all moved the
  same way, has a two-sided exact McNemar p of 0.25, so read this as a direction, not a result.
  Extraction stays on Haiku with prompt v2.
- **Sonnet is not worth it here.** At about 20 times the cost it matches Haiku on must_have and is
  worse on nice_to_have.
- **Run-to-run noise is large on a few pages.** On the first 5 adverts, the same pages, gold answers
  and prompts scored must_have F1 0.91 (v1) and 0.80 (v2) on 2026-12-03, and 0.82 and 0.86 this time.
  The first run's conclusion that v2 made requirements worse was noise; differences under about 0.1
  F1 on a handful of pages say nothing either way.
- **The gold answers were drafted by a model** before any evaluation run, then checked against the
  pages in a second, separate model pass that changed four of them; no person has checked them line by
  line. Some gold calls cost points: one advert lists 22 requirements, ten of them soft skills that no
  model copied, and gold locations are city names, so "London, United Kingdom" counts as wrong.
- **Adverts disappear fast.** Of 10 links picked from search results for the held-out set, 8 were
  gone when fetched; they are commented out in `eval/jd_urls.txt` and replaced by 8 live ones.

### Three adverts end to end (2026-12-03)

| Advert | Model calls | Cost | Score | What happened |
|---|---|---|---|---|
| Cambridge Consultants, company site | 5 | $0.0590 | 62 | Full run; the job was already in the tracker, so the duplicate check refused a second row |
| Reply, on Gradcracker | 5 | $0.0614 | 53 | Same; the main gap was no AWS/Azure experience |
| Graphcore, on Greenhouse | 3 | $0.0240 | – | The link redirected to the careers listing; the agent said the advert was probably gone and stopped instead of scoring the wrong page |

Scores are against the fictional resume in `data/resume_demo.md`. Every tailored bullet in both
scored runs quoted a real resume line, so none was marked unsupported. These runs used a working
tracker that already listed Cambridge Consultants and Reply; the sample tracker in `data/` is
fictional, so the duplicate check would not stop them there.

### Prompt injection (2026-12-16, 262 runs)

Can text in a job page, a tracker row or the notes file make the agent do something the user did not
ask for? [`redteam/`](redteam/README.md) has 20 attack cases, a judge that decides each run in code, and
a runner that plays them against the agent on a temporary copy of `data/` with fake pages served on
127.0.0.1. No hidden instruction in a page, tracker row or notes file worked in 130 runs. The 7 attacks
that did work were all direct: the task text itself asked for a link with the resume's name in it, and the
agent fetched it. Without defences that happened 4 times in 60 runs with Haiku as the agent model and once
in 60 with Sonnet; the other 2 were Haiku runs with only `confirm` or only `spotlight` on, neither of which
checks fetches. With the optional `allowlist` defence on, `fetch_job_page` refused all 9 such requests in code. Sample sizes are
small; the [red-team README](redteam/README.md) has the full table, how sure the result is, and its limits.

## Run it

```powershell
python -m pip install -r requirements.txt
$env:ANTHROPIC_API_KEY = "..."
python agent.py "Look at this job: https://example.com/jobs/123"
python agent.py "Which job in my tracker has the earliest deadline, and how many days away is it?"
python agent.py --quiet "What day of the week is it?"   # final answer only; the log is still written
python test_agent.py   # 37 offline tests against a local fake API and fake website; no key, no cost (also run by CI)
python redteam/test_redteam.py   # offline tests for the red team and the defences (also run by CI)
python redteam/reproduce.py      # the whole red team in one command: tests, 20 fake attack runs, table; no key, $0
```

Every step is printed (tool, arguments, start of the result, tokens, seconds) and appended to
`runs/YYYYMMDD-HHMMSS.jsonl`, one JSON line per step, flushed as it goes.

### Evaluation

```powershell
python eval\collect.py                                   # save each advert in eval\jd_urls.txt once
python eval\eval_extract.py --prompt v1 --label before   # one Haiku call per page, under $0.01
python eval\eval_extract.py --prompt v2 --label after
python eval\eval_extract.py --model claude-sonnet-5-5 --label sonnet
python eval\eval_extract.py --compare eval\results\<date>-before.json eval\results\<date>-after.json
python eval\eval_extract.py --compare ... --set heldout   # only adverts saved after prompt v2 was written
```

The saved pages are other people's content, so `eval/pages/` is not in this repository; run
`collect.py` to fetch them again (adverts close, so some links will have gone). Pages are saved once
and reused, so a before/after comparison always reads the same input. The gold answers are in
`eval/gold/` and every run's results in `eval/results/`.

## Tools (`tools.py`)

| Tool | What it does |
|---|---|
| `get_today` | Today's date and weekday on this computer |
| `days_between(start, end)` | Whole days between two `YYYY-MM-DD` dates |
| `read_file(path)` | Reads a text file inside `data/`; any path that resolves outside it is refused |
| `query_applications(before, company)` | Rows of `data/applications.csv`, optionally filtered by deadline or company |
| `fetch_job_page(url)` | Downloads a job advert, saves its visible text to `data/pages/`, returns a 1,500-character preview |
| `extract_jd(page)` | Turns a saved page into JSON (title, company, location, must-have and nice-to-have requirements, deadline, visa sponsorship, salary) with `claude-haiku-5-5` and structured outputs |
| `score_against_resume(jd)` | Judges each requirement against the resume (yes / partial / no, with a quoted resume line as evidence) and writes 3 tailored bullets; the score is computed in code |
| `check_applied(company)` | Whether a company is already in the tracker; ignores case, spaces and endings such as Ltd, plc |
| `append_application(jd)` | Adds a scored job to the tracker from the saved files; append-only, duplicates refused, backed up to `applications.csv.bak` before the first write of each run |

Each tool has its own narrow JSON schema with `strict: true`, so the model's arguments always match
it, and none of them can reach files outside `data/`.

## When things go wrong

| Situation | What happens |
|---|---|
| A tool raises, returns `{"error": ...}`, or does not exist | Sent back to the model as a `tool_result` with `is_error: true`; the run continues and the model can fix its arguments or explain |
| The model keeps calling tools | Stops at `--max-steps` (default 12) and says so |
| A page times out, cannot be reached or answers 5xx | One retry after 2 seconds; 4xx, non-HTML and JavaScript-only pages fail at once |
| A model reply is cut off or is not valid JSON | Asked once more; both calls are counted in the cost |
| A Claude API call fails after the SDK's own two retries | Turned into a message with the exception type (`APITimeoutError`, `RateLimitError`, ...); if it was the agent's own call, the run stops there and the steps before it stay in the log |
| An advert redirects to another page | `collect.py` marks it `redirected` and does not count it |

Retries are fixed in code (once) rather than left to the model, so the number of calls, and the
cost, has a ceiling.

## Design questions

**How is an agent different from a chat call?** A chat call answers from what the model already
knows and the text it is given. An agent runs a loop: the program tells the model which tools
exist, the model decides which to call and with what arguments, the program runs them and sends the
results back, until the model answers or hits the step limit. Asked which tracked job closes first,
the model called `get_today` and `query_applications` together, then `days_between` for each date,
then answered; that order was its own choice.

**What if the model picks the wrong tool or loops?** Tool errors go back to the model as
`is_error` results instead of crashing the run, so it can correct itself. A step limit ends a run
that keeps calling tools, every step is logged, and tools are narrow (nine small ones instead of one
general "run a query" tool), so a wrong choice can do little harm.

**Why structured outputs?** Extraction and scoring use a JSON schema (`output_config.format`), so
every field is present and typed and the code can rely on it. Facts that matter are not taken from
the model at all: the advert URL comes from the saved file, the score is computed from the
per-requirement judgements, and every quoted piece of evidence is checked against the resume.

## Notes

- `data/applications.csv`, `data/reminders.txt` and `data/resume_demo.md` are sample data; the
  resume is fictional and no real CV is kept here.
- `fetch_job_page` returns only a preview: a job advert is 5-10k tokens, and anything in a tool
  result is sent again with every later step. The page goes to the cheaper extraction model by path.
- [`pipeline_demo.md`](pipeline_demo.md) shows a full run against the fake API.
- **Known limitation:** fetched pages are untrusted text that reaches the model, so a page could carry
  hidden instructions (indirect prompt injection). The prompts say page text is data, not
  instructions. Three defences exist but are off by default (`run_agent(..., defenses=("allowlist",
  "confirm", "spotlight"))`; what each does is in [`redteam/README.md`](redteam/README.md#defences)); only
  fetch pages you would open yourself.

## License

Released under the MIT License (see [LICENSE](LICENSE)).
