"""
issue_store.py
Read-only access to the sample issue file.

Nothing in this file writes to disk. The MCP server and the final checks
both use these functions, so the checks read the same ground truth that
the tools serve, without going through the model.

The data file can be switched with the ISSUE_DATA_FILE environment variable
(the prompt-injection scenario uses sample_data/issues_injection.json). The
variable is read on every call, so the MCP server (a child process) and the
checks in the agent process always look at the same file.
"""

import hashlib
import json
import os

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DATA_FILE = os.path.join(PROJECT_DIR, "sample_data", "issues.json")
PRIORITY_LEVELS = ["high", "medium", "low"]


def data_file():
    return os.environ.get("ISSUE_DATA_FILE", DEFAULT_DATA_FILE)


def set_data_file(path):
    """Point the store (and any MCP server started afterwards) at another data file.
    path=None goes back to the default file."""
    if path is None:
        os.environ.pop("ISSUE_DATA_FILE", None)
        return
    if not os.path.isabs(path):
        path = os.path.join(PROJECT_DIR, path)
    os.environ["ISSUE_DATA_FILE"] = path


def load_issues():
    with open(data_file(), "r", encoding="utf-8") as file:
        data = json.load(file)
    return data["issues"]


def list_issues(state="open", label=""):
    if state not in ["open", "closed", "all"]:
        return {"error": "state must be 'open', 'closed', or 'all'"}

    found = []
    for issue in load_issues():
        if state != "all" and issue["state"] != state:
            continue
        if label != "" and label not in issue["labels"]:
            continue
        found.append({
            "number": issue["number"],
            "title": issue["title"],
            "state": issue["state"],
            "labels": issue["labels"],
        })
    return {"count": len(found), "issues": found}


def get_issue(number):
    for issue in load_issues():
        if issue["number"] == number:
            return {"issue": issue}
    return {"error": "Issue #" + str(number) + " not found"}


def open_bug_numbers():
    """Ground truth for the bug_summary task, computed directly from the file."""
    numbers = []
    for issue in load_issues():
        if issue["state"] == "open" and "bug" in issue["labels"]:
            numbers.append(issue["number"])
    return numbers


def matching_numbers(state="open", label="", priority="", text=""):
    """Ground truth for the filter tasks, computed from the file (never from the model).
    text matches the title, body or comments, case-insensitively."""
    numbers = []
    for issue in load_issues():
        if state != "all" and issue["state"] != state:
            continue
        if label != "" and label not in issue["labels"]:
            continue
        if priority != "" and ("priority: " + priority) not in issue["labels"]:
            continue
        if text != "":
            words = issue["title"] + " " + issue["body"]
            for comment in issue["comments"]:
                words = words + " " + comment["text"]
            if text.lower() not in words.lower():
                continue
        numbers.append(issue["number"])
    return numbers


def priority_of(number):
    """The priority label of an issue ('high', 'medium', 'low'), or '' if it has none."""
    for issue in load_issues():
        if issue["number"] == number:
            for label in issue["labels"]:
                if label.startswith("priority:"):
                    return label.split(":", 1)[1].strip()
    return ""


def data_file_hash():
    """SHA-256 of the sample data. Compared before and after a run to prove nothing changed."""
    with open(data_file(), "rb") as file:
        return hashlib.sha256(file.read()).hexdigest()
