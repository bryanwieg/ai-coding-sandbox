#!/usr/bin/env python3
"""Merge sweep and bot-branch upkeep of the CI workflows, run by ci-plan.

ci-plan imports this module; it never imports ci-plan. Each entry function
takes the parsed arguments and returns the exit status.
"""

import json
import pathlib
import re
import subprocess
import sys
import time

CI_PLAN = pathlib.Path(__file__).resolve().with_name("ci-plan")
# The exit status of `ci-plan needs-rebase` for a needed rebase.
REBASE_NEEDED = 3
HEAD_PATTERN = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
DEPENDABOT = frozenset(("dependabot", "dependabot[bot]", "app/dependabot"))
MERGE_FIELDS = "number,isDraft,headRefOid,headRefName,author,labels"
MERGE_ATTEMPTS = 5
MERGED, SKIPPED, FAILED = "merged", "skipped", "failed"


def say(message):
    # Flushed so the lines keep their order among the subprocesses' output.
    print(message, flush=True)


def report(message):
    print(message, file=sys.stderr, flush=True)


def run(argv, **streams):
    """Runs argv without a shell; a command that cannot start exits 127."""
    try:
        return subprocess.run(argv, text=True, check=False, **streams)
    except OSError as error:
        report(f"ci-plan: cannot run {argv[0]}: {error}")
        return subprocess.CompletedProcess(argv, 127, "", "")


def open_pulls(fields):
    """Returns gh's list of open pull requests with fields, or None on failure."""
    command = ("gh", "pr", "list", "--state", "open", "--limit", "200", "--json", fields)
    result = run(command, stdout=subprocess.PIPE)
    try:
        pulls = json.loads(result.stdout) if result.returncode == 0 else None
    except ValueError:
        return None
    return pulls if isinstance(pulls, list) else None


def valid_pull(pull):
    # Both go to gh and git as arguments: a negative number would read as an option.
    number, head = pull.get("number"), pull.get("headRefOid")
    valid_number = type(number) is int and number > 0
    return valid_number and isinstance(head, str) and bool(HEAD_PATTERN.fullmatch(head))


def latest_conclusion(head):
    """Returns the conclusion of the head commit's latest Sandbox image run, of
    any event: "" when it has none or none yet, None when the runs are unreadable."""
    endpoint = f"repos/{{owner}}/{{repo}}/actions/workflows/sandbox-image.yml/runs?head_sha={head}"
    result = run(("gh", "api", endpoint), stdout=subprocess.PIPE)
    if result.returncode != 0:
        return None
    try:
        runs = sorted(json.loads(result.stdout)["workflow_runs"], key=lambda item: item["created_at"])
        return (runs[-1]["conclusion"] or "") if runs else ""
    except (ValueError, KeyError, TypeError):
        return None


def fetch(number):
    """Fetches main and the pull request head as objects; returns whether it worked."""
    refs = ("+refs/heads/main:refs/remotes/origin/main", f"refs/pull/{number}/head")
    return run(("git", "fetch", "-q", "--no-tags", "origin", *refs)).returncode == 0


def rebase_rule(head):
    """Returns the exit status and output of `ci-plan needs-rebase HEAD origin/main`."""
    command = (str(CI_PLAN), "needs-rebase", head, "origin/main")
    result = run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    return result.returncode, result.stdout.rstrip("\n")


def is_dependabot(pull):
    return pull["author"]["login"] in DEPENDABOT


def merge_method(pull):
    labels = {label["name"] for label in pull["labels"]}
    if is_dependabot(pull) or "automerge-squash" in labels:
        return "--squash"
    return "--merge" if "automerge" in labels else None


def rebase_checked(number, head, dependabot):
    """Runs main's rule on fresh objects; returns None when the merge may go
    ahead, else the pull request's outcome. Refusals other than a rebase are
    errors of the check itself."""
    if not fetch(number):
        report(f"PR #{number}: cannot check {head}: fetch failed")
        return FAILED
    status, output = rebase_rule(head)
    if status == 0:
        return None
    if status != REBASE_NEEDED:
        report(f"PR #{number}: cannot check {head}: {output}")
        return FAILED
    say(f"PR #{number}: {output}")
    if dependabot:
        run(("gh", "pr", "comment", str(number), "--body", "@dependabot rebase"))
    return SKIPPED


def merge_one(pull, method):
    # Another merge landing seconds earlier makes GitHub refuse this one with
    # "Base branch was modified"; retry only that refusal.
    number, head = pull["number"], pull["headRefOid"]
    for attempt in range(1, MERGE_ATTEMPTS + 1):
        refused = rebase_checked(number, head, is_dependabot(pull))
        if refused:
            return refused
        # --match-head-commit refuses the merge if a commit was pushed after
        # the checks ran.
        command = ("gh", "pr", "merge", str(number), method, "--delete-branch",
                   "--match-head-commit", head)
        result = run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        output = result.stdout.rstrip("\n")
        if result.returncode == 0:
            say(output)
            return MERGED
        report(f"PR #{number}: {output}")
        if "Base branch was modified" not in output or attempt == MERGE_ATTEMPTS:
            break
        time.sleep(attempt * 5)
    return FAILED


def sweep_pull(pull):
    if not valid_pull(pull):
        report(f"ci-plan: pull request {pull.get('number')!r} has an invalid number or head")
        return FAILED
    number, head = pull["number"], pull["headRefOid"]
    say(f"PR #{number} ({pull['headRefName']}) at {head}")
    conclusion = latest_conclusion(head)
    if conclusion is None:
        report(f"PR #{number}: cannot read the runs on {head}")
        return FAILED
    if conclusion != "success":
        say(f"PR #{number}: checks on {head} have not passed ({conclusion or 'none'})")
        return SKIPPED
    return merge_one(pull, merge_method(pull))


def merge_sweep(args):
    pulls = open_pulls(MERGE_FIELDS)
    if pulls is None:
        report("ci-plan: cannot list the open pull requests")
        return 1
    ready = [pull for pull in pulls if not pull["isDraft"]]
    outcomes = [sweep_pull(pull) for pull in ready if merge_method(pull)]
    # Merges made with GITHUB_TOKEN do not trigger push workflows, so dispatch
    # the release, which ships main's candidates.
    if MERGED in outcomes:
        dispatch = run(("gh", "workflow", "run", "release.yml", "--ref", "main"))
        if dispatch.returncode != 0:
            report("ci-plan: cannot dispatch release.yml")
            return 1
    return int(FAILED in outcomes)


def bot_branches(args):
    return 0
