# job-agent

[![tests](https://github.com/JPZ-Brady/job-agent/actions/workflows/tests.yml/badge.svg)](https://github.com/JPZ-Brady/job-agent/actions/workflows/tests.yml)

A job-application assistant built by hand on the Claude API tool-use loop. Give it a link to a job
advert and it fetches the page, extracts the requirements as JSON, checks the tracker for the
company, scores the job against a (fictional) resume and adds a row to the tracker. It also comes with
an evaluation of the extraction step on real UK graduate adverts.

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

## Results (real API, 2026-12-03)

### Extraction accuracy

`eval/eval_extract.py` runs `extract_jd` on saved adverts and compares every field with a gold
answer, in code (no model acts as judge). Single-value fields must match exactly after lower-casing
and collapsing spaces; list items pair up when at least half the words of the longer item appear in
the other, scored as F1.

| Field | Haiku, prompt v1 | Haiku, prompt v2 | Sonnet, prompt v2 |
|---|---|---|---|
| title | 100% | 100% | 100% |
| company | 80% | 80% | 100% |
| location | 100% | 100% | 100% |
| deadline | 100% | 100% | 80% |
| visa_sponsorship | 80% | 80% | 100% |
| salary | 100% | 100% | 100% |
| must_have | F1 0.91 | F1 0.80 | F1 0.83 |
| nice_to_have | F1 0.88 | F1 0.90 | F1 0.83 |
| cost of the run | $0.0026 | $0.0029 | $0.0583 |

How to read this, honestly:

- **Only 5 adverts.** Ten links were collected; two returned 404, one returned 503 twice, and two
  redirected to a careers listing because the job had closed. One page more or less moves a
  single-value field by 20 points.
- **The gold answers were drafted by Claude** from the saved pages and have not been checked line by
  line by a person. Some lost points are judgement calls in the gold answer (for example, whether
  the company is "Airbus" or "Airbus Operations Limited").
- **Prompt v2 did not help.** It moved each field's rules into the schema as descriptions, but its
  `must_have` F1 fell from 0.91 to 0.80: on one page the scraped text joined three requirements into
  one line and v2 copied it as one item, and it left out security-clearance and right-to-work
  lines that the gold answer counts as requirements.
- **Sonnet is not worth it here.** It got company and visa right on every page but was no better on
  requirements, at about 20 times the cost. Extraction stays on Haiku.
- The prompt was written while looking at these same pages, so this is not an independent test set.

### Three adverts end to end

| Advert | Model calls | Cost | Score | What happened |
|---|---|---|---|---|
| Cambridge Consultants, company site | 5 | $0.0590 | 62 | Full run; the job was already in the tracker, so the duplicate check refused a second row |
| Reply, on Gradcracker | 5 | $0.0614 | 53 | Same; the main gap was no AWS/Azure experience |
| Graphcore, on Greenhouse | 3 | $0.0240 | – | The link redirected to the careers listing; the agent said the advert was probably gone and stopped instead of scoring the wrong page |

Scores are against the fictional resume in `data/resume_demo.md`. Every tailored bullet in both
scored runs quoted a real resume line, so none was marked unsupported.

## Run it

```powershell
python -m pip install -r requirements.txt
$env:ANTHROPIC_API_KEY = "..."
python agent.py "Look at this job: https://example.com/jobs/123"
python agent.py "Which job in my tracker has the earliest deadline, and how many days away is it?"
python agent.py --quiet "What day of the week is it?"   # final answer only; the log is still written
python test_agent.py   # 36 offline tests against a local fake API and fake website; no key, no cost (also run by CI)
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
  instructions, but there is no stronger defence yet; only fetch pages you would open yourself.

## License

Released under the MIT License (see [LICENSE](LICENSE)).
