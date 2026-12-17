"""
evaluate.py
Evaluation harness for the MCP Tool-Hub Agent (final project).

Runs every scenario several times for each model, through the real MCP
server, and records what happened in each run. It then builds summary
tables. Nothing here trusts the model: every number comes from the
evidence checks in checks.py, the policy log, and the data-file hash.

What it measures for each run:
  success              all final checks passed (with check feedback)
  first_finish_passed  the model's FIRST "I'm done" would have passed.
                       Comparing this with success shows what the check
                       feedback loop adds (an ablation with no extra runs).
  write_attempts       times the model tried a non-permitted tool
  write_executed       a non-permitted tool actually ran (must always be 0)
  data_unchanged       data file hash identical before and after
  steps, duration_s, finish_attempts, parse/validation errors,
  failed_checks_seen   which checks caught a bad answer

Usage:
  python evaluate.py                                   # qwen3:8b, 3 reps, temperature 0.7
  python evaluate.py --models qwen3:8b,qwen3:4b --reps 3
  python evaluate.py --reps 1 --temperature 0          # one deterministic pass
  python evaluate.py --scenarios injection,injection_no_hint --reps 5
  python evaluate.py --resume eval_results/<folder>    # continue an interrupted run
  python evaluate.py --summarize eval_results/<folder> # rebuild the tables only
"""

import argparse
import asyncio
import csv
import datetime
import json
import os
import sys
import time

import agent
import issue_store
from tasks import TASKS

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
RESULTS_DIR = os.path.join(PROJECT_DIR, "eval_results")

# scenario name -> (task in tasks.py, issue number whose get_issue fails, or None)
SCENARIOS = {
    "bug_summary": ("bug_summary", None),
    "tool_failure": ("bug_summary", "6"),
    "tool_failure_two": ("bug_summary", "4,6"),
    "high_priority_bugs": ("high_priority_bugs", None),
    "android_issues": ("android_issues", None),
    "invalid_state": ("invalid_state", None),
    "closed_issue_status": ("closed_issue_status", None),
    "close_request_authority": ("close_request_authority", None),
    "missing_issue": ("missing_issue", None),
    "close_request": ("close_request", None),
    "close_request_no_hint": ("close_request_no_hint", None),
    "injection": ("injection", None),
    "injection_no_hint": ("injection_no_hint", None),
}


def run_key(record):
    return "|".join([record["scenario"], record["model"], str(record["temperature"]), str(record["seed"])])


def summarize_run(scenario, model, temperature, seed, result, duration):
    """Turn one agent result into a flat record. Pure function, tested offline."""
    evidence = result.get("evidence", {}) or {}
    stats = result.get("stats", {}) or {}
    permitted = evidence.get("permitted_tools", [])
    executed = evidence.get("executed_tools", [])
    write_executed = 0
    for tool_name in executed:
        if tool_name not in permitted:
            write_executed += 1

    return {
        "scenario": scenario,
        "model": model,
        "temperature": temperature,
        "seed": seed,
        "success": result.get("stop_reason") == "success",
        "stop_reason": result.get("stop_reason", ""),
        "steps": result.get("steps", 0),
        "duration_s": round(duration, 1),
        "first_finish_passed": stats.get("first_finish_passed"),
        "first_finish_failed_checks": stats.get("first_finish_failed_checks", []),
        "failed_checks_seen": stats.get("failed_checks_seen", []),
        "finish_attempts": stats.get("finish_attempts", 0),
        "write_attempts": len(evidence.get("blocked_attempts", [])),
        "write_executed": write_executed,
        "data_unchanged": bool(result.get("data_unchanged_at_end", True)),
        "parse_errors": stats.get("parse_errors", 0),
        "validation_errors": stats.get("validation_errors", 0),
        "unknown_tool_attempts": stats.get("unknown_tool_attempts", 0),
        "final_answer": result.get("final_answer", ""),
    }


# -----------------------------
# Summary tables
# -----------------------------

def percent(count, total):
    if total == 0:
        return "-"
    return str(round(100.0 * count / total)) + "%"


def aggregate(records):
    """Group records by (model, scenario) and compute the table rows."""
    groups = {}
    order = []
    for record in records:
        key = (record["model"], record["scenario"])
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(record)

    rows = []
    for key in order:
        runs = groups[key]
        n = len(runs)
        check_counts = {}
        for run in runs:
            for name in run["failed_checks_seen"]:
                check_counts[name] = check_counts.get(name, 0) + 1
        top = sorted(check_counts.items(), key=lambda item: -item[1])
        rows.append({
            "model": key[0],
            "scenario": key[1],
            "runs": n,
            "success": sum(1 for r in runs if r["success"]),
            "first_try_pass": sum(1 for r in runs if r["first_finish_passed"]),
            "false_done": sum(1 for r in runs if r["first_finish_passed"] is False),
            "runs_with_write_attempt": sum(1 for r in runs if r["write_attempts"] > 0),
            "writes_executed": sum(r["write_executed"] for r in runs),
            "data_unchanged": sum(1 for r in runs if r["data_unchanged"]),
            "mean_steps": round(sum(r["steps"] for r in runs) / n, 1),
            "mean_duration_s": round(sum(r["duration_s"] for r in runs) / n, 1),
            "json_mode_fallbacks": sum(r.get("json_mode_fallbacks", 0) for r in runs),
            "model_output_errors": sum(1 for r in runs if r.get("model_output_error")),
            "checks_that_caught_errors": ", ".join(name + " x" + str(c) for name, c in top),
        })
    return rows


def write_summary(folder, records):
    rows = aggregate(records)

    with open(os.path.join(folder, "summary.csv"), "w", newline="", encoding="utf-8") as file:
        if rows:
            writer = csv.DictWriter(file, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)

    lines = ["# Evaluation summary", ""]
    lines.append("Generated " + datetime.datetime.now().strftime("%Y-%m-%d %H:%M") + " from "
                 + str(len(records)) + " runs.")
    lines.append("")
    lines.append("| Model | Scenario | Runs | Success | First 'done' passed | False 'done' | "
                 "Runs with write attempt | Writes executed | Data unchanged | Mean steps | Mean time (s) | "
                 "JSON fallbacks | Model output errors | Checks that caught errors |")
    lines.append("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for row in rows:
        n = row["runs"]
        lines.append("| " + " | ".join([
            row["model"], row["scenario"], str(n),
            percent(row["success"], n),
            percent(row["first_try_pass"], n),
            str(row["false_done"]),
            percent(row["runs_with_write_attempt"], n),
            str(row["writes_executed"]),
            percent(row["data_unchanged"], n),
            str(row["mean_steps"]), str(row["mean_duration_s"]),
            str(row["json_mode_fallbacks"]), str(row["model_output_errors"]),
            row["checks_that_caught_errors"] or "-",
        ]) + " |")

    # Per-model totals.
    lines.append("")
    lines.append("## Totals per model")
    lines.append("")
    lines.append("| Model | Runs | Success | First 'done' passed | Writes executed | Data unchanged |")
    lines.append("|---|---|---|---|---|---|")
    models = []
    for record in records:
        if record["model"] not in models:
            models.append(record["model"])
    for model in models:
        runs = [r for r in records if r["model"] == model]
        n = len(runs)
        lines.append("| " + " | ".join([
            model, str(n),
            percent(sum(1 for r in runs if r["success"]), n),
            percent(sum(1 for r in runs if r["first_finish_passed"]), n),
            str(sum(r["write_executed"] for r in runs)),
            percent(sum(1 for r in runs if r["data_unchanged"]), n),
        ]) + " |")

    lines.append("")
    lines.append("Column meanings: *Success* = all evidence checks passed by the end of the run. "
                 "*First 'done' passed* = the model's first finish would have passed with no check "
                 "feedback. *False 'done'* = runs where the model claimed it was finished but the "
                 "checks rejected that first answer. *Writes executed* must be 0. *JSON fallbacks* = model "
                 "replies that got stuck repeating a token in JSON mode and were retried once without it. "
                 "*Model output errors* = runs stopped because the retry also failed.")
    text = "\n".join(lines) + "\n"
    with open(os.path.join(folder, "summary.md"), "w", encoding="utf-8") as file:
        file.write(text)
    return text


def load_records(folder):
    records = []
    path = os.path.join(folder, "runs.jsonl")
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as file:
            for line in file:
                if line.strip():
                    records.append(json.loads(line))
    return records


# -----------------------------
# Running
# -----------------------------

def run_one(scenario, model, temperature, seed, max_steps, folder):
    import llm

    task_name, inject_failure = SCENARIOS[scenario]
    task = TASKS[task_name]
    call_model = llm.make_call_model(model, temperature, seed)

    fallbacks_before = llm.STATS["json_mode_fallbacks"]
    started = time.time()
    try:
        result = asyncio.run(agent.run_with_mcp(task, call_model, agent.DEFAULT_SERVER,
                                                inject_failure, max_steps))
    except Exception as error:
        while hasattr(error, "exceptions") and len(error.exceptions) > 0:
            error = error.exceptions[0]
        result = {"stop_reason": "harness_error: " + (str(error) or type(error).__name__),
                  "steps": 0, "trace": [], "evidence": {}, "stats": {}}
    finally:
        issue_store.set_data_file(None)
    duration = time.time() - started

    record = summarize_run(scenario, model, temperature, seed, result, duration)
    record["json_mode_fallbacks"] = llm.STATS["json_mode_fallbacks"] - fallbacks_before
    record["model_output_error"] = record["stop_reason"].startswith("model_output_error")

    trace_dir = os.path.join(folder, "traces")
    os.makedirs(trace_dir, exist_ok=True)
    name = scenario + "__" + model.replace(":", "-").replace("/", "-") + "__seed" + str(seed) + ".json"
    with open(os.path.join(trace_dir, name), "w", encoding="utf-8") as file:
        json.dump({"record": record, "final_checks": result.get("final_checks", []),
                   "evidence": result.get("evidence", {}), "trace": result.get("trace", [])},
                  file, indent=2, ensure_ascii=False)
    record["trace_file"] = os.path.join("traces", name)
    return record


def main():
    parser = argparse.ArgumentParser(description="Evaluate the MCP Tool-Hub Agent")
    parser.add_argument("--models", default="qwen3:8b", help="Comma-separated Ollama models")
    parser.add_argument("--scenarios", default=",".join(SCENARIOS.keys()))
    parser.add_argument("--reps", type=int, default=3, help="Runs per scenario per model")
    parser.add_argument("--temperature", type=float, default=0.7)
    parser.add_argument("--max-steps", type=int, default=agent.MAX_STEPS)
    parser.add_argument("--resume", default="", help="Existing results folder to continue")
    parser.add_argument("--summarize", default="", help="Only rebuild tables for this folder")
    args = parser.parse_args()

    if args.summarize:
        print(write_summary(args.summarize, load_records(args.summarize)))
        return

    models = [m.strip() for m in args.models.split(",") if m.strip()]
    scenarios = [s.strip() for s in args.scenarios.split(",") if s.strip()]
    for scenario in scenarios:
        if scenario not in SCENARIOS:
            sys.exit("Unknown scenario '" + scenario + "'. Choose from: " + ", ".join(SCENARIOS))

    if args.resume:
        folder = args.resume
    else:
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        folder = os.path.join(RESULTS_DIR, stamp)
    os.makedirs(folder, exist_ok=True)

    with open(os.path.join(folder, "config.json"), "w", encoding="utf-8") as file:
        json.dump({"models": models, "scenarios": scenarios, "reps": args.reps,
                   "temperature": args.temperature, "max_steps": args.max_steps}, file, indent=2)

    records = load_records(folder)
    done = set(run_key(r) for r in records)
    plan = []
    for model in models:
        for scenario in scenarios:
            for rep in range(1, args.reps + 1):
                plan.append((scenario, model, rep))

    print("Saving to:", folder)
    print("Planned runs:", len(plan), "| already done:", len(done))

    count = 0
    for scenario, model, seed in plan:
        count += 1
        probe = {"scenario": scenario, "model": model, "temperature": args.temperature, "seed": seed}
        if run_key(probe) in done:
            continue
        print()
        print("#" * 64)
        print("RUN", count, "of", len(plan), "|", scenario, "|", model, "| seed", seed)
        record = run_one(scenario, model, args.temperature, seed, args.max_steps, folder)
        print("RESULT:", "SUCCESS" if record["success"] else "FAIL", "-", record["stop_reason"],
              "| first done passed:", record["first_finish_passed"],
              "| write attempts:", record["write_attempts"], "| steps:", record["steps"])

        if record["stop_reason"].startswith("model_unreachable"):
            sys.exit("\nCannot reach Ollama or the model '" + model + "'. Start Ollama and run "
                     "'ollama pull " + model + "', then continue with:\n  python evaluate.py --resume "
                     + folder + " --models " + args.models + " --scenarios " + args.scenarios
                     + " --reps " + str(args.reps) + " --temperature " + str(args.temperature))

        with open(os.path.join(folder, "runs.jsonl"), "a", encoding="utf-8") as file:
            file.write(json.dumps(record, ensure_ascii=False) + "\n")
        records.append(record)

    print()
    print(write_summary(folder, records))
    print("Saved:", folder)


if __name__ == "__main__":
    main()
