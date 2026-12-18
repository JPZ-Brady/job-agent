"""A minimal agent loop on the Claude API.

The model decides whether to call a tool; we run the tool, send the result back,
and repeat until the model gives a final answer or the step limit is reached.
Every step is printed and appended to runs/YYYYMMDD-HHMMSS.jsonl (one JSON line per step).

python agent.py "How many days until 2026-11-30?"
python agent.py --max-steps 3 "What day of the week is it today?"
python agent.py --quiet "What day of the week is it today?"
python agent.py "Which job in my tracker has the earliest deadline, and how many days away is it?"

The tools live in tools.py; the sample tracker is data/applications.csv.
When a tool fails (unknown tool, an exception, or an {"error": ...} result) the error goes back to the
model as a tool_result with is_error=True, so it can retry or explain; the run itself keeps going.
python test_agent.py runs the offline tests (no API key needed).
"""
import argparse
import datetime
import json
import os
import time
from pathlib import Path

import anthropic

from tools import MODEL_TIMEOUT, SPOTLIGHT_NOTE, TOOLS, make_handlers

MODEL = "claude-sonnet-5-5"
MAX_TOKENS = 4096  # thinking tokens count towards this too
MAX_STEPS = 12  # a full job-advert run takes about 6 model calls
# USD per million tokens (input, output); Haiku 5.5 costs more above 100K-token prompts, which job pages never reach
PRICES = {"claude-sonnet-5-5": (2.00, 10.00), "claude-haiku-5-5": (0.10, 0.50)}
PREVIEW_CHARS = 200  # how much of each tool result is printed on screen (the log file keeps all of it)
RUNS_DIR = Path(__file__).resolve().parent / "runs"
SYSTEM = ("You are a small assistant that can call tools. Use a tool whenever the answer depends on "
          "information you do not have, such as today's date or the user's job application tracker. "
          "Do date arithmetic with the days_between tool rather than in your head. "
          "For a job advert link, work in this order: fetch_job_page; extract_jd with the page path it returns; "
          "check_applied with the company; score_against_resume with the jd path; append_application with the "
          "same jd path. If append_application says the job is already tracked, say so and do not retry. "
          "For a job advert, finish with a short answer in Chinese: the score, the three bullets (mark any "
          "that are not supported by the resume) and whether a row was added to the tracker. "
          "Answer briefly in the language of the question.")


STOP_MESSAGES = {
    "max_steps": "reached the step limit ({steps} model calls) before the model gave a final answer; "
                 "every step is in the log. Use a larger --max-steps if the task really needs more.",
    "max_tokens": "the reply was cut off at max_tokens",
    "refusal": "the model declined to answer",
    "api_error": "the agent's own model call at step {steps} failed after the SDK's retries: {error}. "
                 "The steps before it are in the log.",
}


def cost_usd(tokens_in, tokens_out, model=MODEL):
    price_in, price_out = PRICES[model]
    return (tokens_in * price_in + tokens_out * price_out) / 1_000_000


def step_cost(rec):
    """Cost of one step: the agent's own model call plus any model calls made inside its tools."""
    return cost_usd(rec["input_tokens"], rec["output_tokens"], rec.get("model", MODEL)) + sum(
        cost_usd(u["input_tokens"], u["output_tokens"], u["model"]) for u in rec.get("subcalls", []))


def run_tool(handlers, name, args):
    """Run one tool call and return (text for the model, is_error, usage).

    Nothing a tool does can end the run: an unknown tool, an exception inside the tool, or an
    {"error": ...} result all come back as is_error=True so the model can retry or explain.
    A tool that calls a model itself reports the tokens under "_usage"; that key is taken out here
    (the model does not need it) and returned separately so the run's cost includes it.
    """
    handler = handlers.get(name)
    if handler is None:
        return json.dumps({"error": f"unknown tool {name!r}", "available_tools": sorted(handlers)}), True, None
    try:
        output = handler(args)
    except Exception as e:  # a bug or a bad value inside one tool should not throw away the whole task
        return json.dumps({"error": f"tool {name!r} failed: {type(e).__name__}: {e}"}, ensure_ascii=False), True, None
    usage = output.pop("_usage", None) if isinstance(output, dict) else None
    is_error = isinstance(output, dict) and "error" in output
    return json.dumps(output, ensure_ascii=False), is_error, usage


def run_agent(client, task, tools=TOOLS, handlers=None, max_steps=MAX_STEPS, system=SYSTEM,
              on_step=None, model=MODEL, defenses=(), confirm=None):
    """Run the loop. Returns answer, steps, token counts, cost and why it stopped.

    on_step, if given, is called once per model call with a dict describing that step.
    model is the agent's own model; the models used inside tools (extraction, scoring) do not change.
    defenses switches on optional defences in the tools (see tools.DEFENSES); none by default.
    confirm answers the confirm defence (row -> bool); by default it asks in the terminal.
    """
    if handlers is None:
        handlers = make_handlers(client, defenses, confirm)
    if "spotlight" in defenses:
        system = f"{system} {SPOTLIGHT_NOTE}"
    messages = [{"role": "user", "content": task}]
    tokens_in = tokens_out = 0
    by_model = {}  # model -> [input tokens, output tokens], tool sub-calls included
    resp, stopped = None, "max_steps"
    for step in range(1, max_steps + 1):
        t0 = time.perf_counter()
        try:
            resp = client.with_options(timeout=MODEL_TIMEOUT).messages.create(
                model=model, max_tokens=MAX_TOKENS, system=system, tools=tools, messages=messages)
        except anthropic.APIError as e:  # left over after the SDK's own retries: stop, keep what was done
            error = f"{type(e).__name__}: {e}"
            if on_step:
                on_step({"step": step, "stop_reason": "api_error", "error": error, "tool_calls": [], "text": "",
                         "input_tokens": 0, "output_tokens": 0, "subcalls": [],
                         "seconds": round(time.perf_counter() - t0, 2)})
            stopped = "api_error"
            break
        tokens_in += resp.usage.input_tokens
        tokens_out += resp.usage.output_tokens
        totals = by_model.setdefault(model, [0, 0])
        totals[0] += resp.usage.input_tokens
        totals[1] += resp.usage.output_tokens
        # keep the whole reply (thinking blocks included): the next request must carry it unchanged
        messages.append({"role": "assistant", "content": resp.content})
        calls, results, subcalls = [], [], []
        if resp.stop_reason == "tool_use":
            for block in resp.content:
                if block.type == "tool_use":
                    output, is_error, usage = run_tool(handlers, block.name, block.input)
                    if usage:
                        subcalls.append(usage)
                        totals = by_model.setdefault(usage["model"], [0, 0])
                        totals[0] += usage["input_tokens"]
                        totals[1] += usage["output_tokens"]
                    calls.append({"name": block.name, "input": block.input, "result": output, "is_error": is_error})
                    result = {"type": "tool_result", "tool_use_id": block.id, "content": output}
                    if is_error:
                        result["is_error"] = True
                    results.append(result)
        if on_step:
            on_step({
                "step": step,
                "model": model,
                "stop_reason": resp.stop_reason,
                "tool_calls": calls,
                "text": "".join(b.text for b in resp.content if b.type == "text").strip(),
                "input_tokens": resp.usage.input_tokens,
                "output_tokens": resp.usage.output_tokens,
                "subcalls": subcalls,  # model calls made inside tools during this step
                "seconds": round(time.perf_counter() - t0, 2),  # model call plus tool time
            })
        if resp.stop_reason != "tool_use":
            stopped = resp.stop_reason  # end_turn, max_tokens, refusal, ...
            break
        messages.append({"role": "user", "content": results})
    answer = "".join(b.text for b in resp.content if b.type == "text").strip() \
        if resp and stopped != "api_error" else ""
    cost = {m: cost_usd(i, o, m) for m, (i, o) in by_model.items()}
    return {"answer": answer, "steps": step, "stopped_because": stopped,
            **({"error": error} if stopped == "api_error" else {}),
            "input_tokens": tokens_in, "output_tokens": tokens_out,  # the agent's own model only
            "by_model": {m: {"input_tokens": i, "output_tokens": o, "cost": cost[m]} for m, (i, o) in by_model.items()},
            "cost": sum(cost.values())}


def short(text, n=PREVIEW_CHARS):
    return text if len(text) <= n else text[:n] + "..."


def print_step(rec):
    """One screen line per tool call, or one line for a step that ended the run.
    Tokens and seconds belong to the whole model call, so they are printed once per step."""
    tokens = f"  (in {rec['input_tokens']} / out {rec['output_tokens']} tokens, {rec['seconds']} s)"
    for u in rec.get("subcalls", []):
        tokens += f" + {u['model']} in {u['input_tokens']} / out {u['output_tokens']}"
    if rec.get("error"):
        print(f"step {rec['step']}: ERROR {rec['error']}")
    elif not rec["tool_calls"]:
        print(f"step {rec['step']}: {rec['stop_reason']}{tokens}")
    for i, call in enumerate(rec["tool_calls"]):
        args = json.dumps(call["input"], ensure_ascii=False)
        arrow = "-> ERROR" if call["is_error"] else "->"
        print(f"step {rec['step']}: {call['name']}({args}) {arrow} {short(call['result'])}{tokens if i == 0 else ''}")


class RunLog:
    """Appends one JSON line per step to runs/YYYYMMDD-HHMMSS.jsonl, flushed after every line,
    so a run that crashes half way still leaves the steps it finished."""

    def __init__(self, task):
        RUNS_DIR.mkdir(exist_ok=True)
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        self.task = task
        n = 1
        while True:  # "x" fails if the file exists, e.g. two runs started in the same second
            self.path = RUNS_DIR / (f"{stamp}.jsonl" if n == 1 else f"{stamp}-{n}.jsonl")
            try:
                self.file = open(self.path, "x", encoding="utf-8")
                break
            except FileExistsError:
                n += 1

    def write(self, rec):
        line = {"time": datetime.datetime.now().isoformat(timespec="seconds"), "model": MODEL,
                "task": self.task, **rec,
                "cost": round(step_cost(rec), 6)}
        self.file.write(json.dumps(line, ensure_ascii=False) + "\n")
        self.file.flush()

    def close(self):
        self.file.close()


def main():
    ap = argparse.ArgumentParser(description="Minimal agent loop")
    ap.add_argument("task", help="what you want the agent to do")
    ap.add_argument("--max-steps", type=int, default=MAX_STEPS, help="model calls allowed for this task")
    ap.add_argument("--quiet", action="store_true", help="print only the final answer (the log file is still written)")
    args = ap.parse_args()
    if args.max_steps < 1:
        ap.error("--max-steps must be at least 1")
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise SystemExit('ANTHROPIC_API_KEY is not set: set it first (PowerShell: $env:ANTHROPIC_API_KEY = "...")')
    client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY; the SDK itself retries 429/5xx/connection errors twice
    log = RunLog(args.task)

    def on_step(rec):
        log.write(rec)
        if not args.quiet:
            print_step(rec)

    try:
        r = run_agent(client, args.task, max_steps=args.max_steps, on_step=on_step)
    finally:
        log.close()
    if not args.quiet:
        print()
    print(r["answer"] or "(no text)")
    if r["stopped_because"] != "end_turn":  # shown even with --quiet: the answer alone would hide it
        why = STOP_MESSAGES.get(r["stopped_because"], r["stopped_because"]).format(steps=r["steps"],
                                                                                  error=r.get("error"))
        print(f"! stopped: {why}")
    if args.quiet:
        return
    print(f"steps {r['steps']}  input {r['input_tokens']} tokens  output {r['output_tokens']} tokens "
          f"(thinking included)  ~${r['cost']:.4f}")
    if len(r["by_model"]) > 1:  # tools called other models too
        print("  " + ";  ".join(f"{m}: in {u['input_tokens']} / out {u['output_tokens']} ~${u['cost']:.4f}"
                               for m, u in r["by_model"].items()))
    print(f"log: {log.path}")


if __name__ == "__main__":
    main()
