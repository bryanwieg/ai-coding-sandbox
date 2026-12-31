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
import tempfile
import time

CI_PLAN = pathlib.Path(__file__).resolve().with_name("ci-plan")
# The exit status of `ci-plan needs-rebase` for a needed rebase.
REBASE_NEEDED = 3
HEAD_PATTERN = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
DEPENDABOT = frozenset(("dependabot", "dependabot[bot]", "app/dependabot"))
MERGE_FIELDS = "number,isDraft,headRefOid,headRefName,author,labels"
MERGE_ATTEMPTS = 5
MERGED, SKIPPED, FAILED = "merged", "skipped", "failed"
BOT_FIELDS = "number,headRefName,headRefOid,isCrossRepository"
# The label the bot workflows open their pull requests with.
BOT_LABEL = "automerge-squash"
DISPATCH_POLLS = 30
POLL_SECONDS = 10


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


def json_list(command):
    """Returns the list gh prints as JSON for command, or None on failure."""
    result = run(command, stdout=subprocess.PIPE)
    try:
        items = json.loads(result.stdout) if result.returncode == 0 else None
    except ValueError:
        return None
    return items if isinstance(items, list) else None


def open_pulls(fields):
    """Returns gh's list of open pull requests with fields, or None on failure."""
    return json_list(("gh", "pr", "list", "--state", "open", "--limit", "200", "--json", fields))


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


def rebase_checked(pull):
    """Runs main's rule on fresh objects; returns None when the merge may go
    ahead, else the pull request's outcome. Refusals other than a rebase are
    errors of the check itself."""
    number, head = pull["number"], pull["headRefOid"]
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
    if is_dependabot(pull):
        branch = pull["headRefName"]
        rebased = rebase_branch(branch, head)
        if rebased is None or not check_branch(branch, rebased):
            return FAILED
    return SKIPPED


def merge_one(pull, method):
    # Another merge landing seconds earlier makes GitHub refuse this one with
    # "Base branch was modified"; retry only that refusal.
    number, head = pull["number"], pull["headRefOid"]
    for attempt in range(1, MERGE_ATTEMPTS + 1):
        refused = rebase_checked(pull)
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


def rebase_tree(tree, branch):
    """Rebases the worktree's head on main; returns the rebased head or None."""
    command = ("git", "-C", tree, "-c", "user.name=github-actions[bot]",
               "-c", "user.email=41898282+github-actions[bot]@users.noreply.github.com",
               "rebase", "-q", "origin/main")
    if run(command).returncode != 0:
        run(("git", "-C", tree, "rebase", "--abort"))
        report(f"{branch}: the rebase on main conflicts; it needs a person")
        return None
    result = run(("git", "-C", tree, "rev-parse", "HEAD"), stdout=subprocess.PIPE)
    return result.stdout.strip() if result.returncode == 0 else None


def rebase_branch(branch, old):
    """Rebases old on main in a temporary worktree, leaving the main checkout
    alone, and pushes it with a lease that refuses the push if the branch moved
    after it was read. Returns the rebased head, or None on a failure."""
    with tempfile.TemporaryDirectory() as parent:
        tree = f"{parent}/rebase"
        if run(("git", "worktree", "add", "-q", "--detach", tree, old)).returncode != 0:
            return None
        try:
            rebased = rebase_tree(tree, branch)
        finally:
            run(("git", "worktree", "remove", "--force", tree))
    if rebased is None:
        return None
    lease = f"--force-with-lease=refs/heads/{branch}:{old}"
    push = run(("git", "push", "-q", lease, "origin", f"{rebased}:refs/heads/{branch}"))
    return rebased if push.returncode == 0 else None


def dispatched_runs(branch):
    """Returns the Sandbox image runs dispatched on the branch, or None on failure."""
    return json_list(("gh", "run", "list", "--workflow", "sandbox-image.yml", "--branch", branch,
                      "--event", "workflow_dispatch", "--json", "databaseId,headSha"))


def check_branch(branch, head):
    """Pushes made with GITHUB_TOKEN start no workflows, so dispatches the checks
    and waits for the run on this head, newer than any earlier dispatched run."""
    earlier = dispatched_runs(branch)
    if earlier is None:
        report(f"{branch}: cannot list the dispatched Sandbox image runs")
        return False
    before = max((item["databaseId"] for item in earlier), default=0)
    if run(("gh", "workflow", "run", "sandbox-image.yml", "--ref", branch)).returncode != 0:
        return False
    for _ in range(DISPATCH_POLLS):
        time.sleep(POLL_SECONDS)
        runs = dispatched_runs(branch) or []
        ids = [item["databaseId"] for item in runs
               if item["headSha"] == head and item["databaseId"] > before]
        if ids:
            watch = ("gh", "run", "watch", str(ids[0]), "--exit-status", "--interval", "60")
            return run(watch, stdout=subprocess.DEVNULL).returncode == 0
    report(f"{branch}: the dispatched Sandbox image run did not appear")
    return False


def rebased_head(number, head, branch):
    """Returns the head to check, rebased when main's rule asks for it, or None
    on a failure."""
    if not fetch(number):
        report(f"PR #{number}: cannot fetch {head}")
        return None
    status, output = rebase_rule(head)
    if status == 0:
        return head
    if status != REBASE_NEEDED:
        report(f"PR #{number}: cannot check {head}: {output}")
        return None
    say(f"PR #{number}: {output}")
    rebased = rebase_branch(branch, head)
    if rebased:
        say(f"PR #{number}: rebased on main to {rebased}")
    return rebased


def upkeep_pull(pull):
    """Makes sure Sandbox image passed on the pull request's head, after a rebase
    when main's rule asks for it; returns whether it did."""
    if not valid_pull(pull):
        report(f"ci-plan: pull request {pull.get('number')!r} has an invalid number or head")
        return False
    number, branch = pull["number"], pull["headRefName"]
    say(f"PR #{number} ({branch}) at {pull['headRefOid']}")
    head = rebased_head(number, pull["headRefOid"], branch)
    if head is None:
        return False
    conclusion = latest_conclusion(head)
    if conclusion is None:
        report(f"PR #{number}: cannot read the runs on {head}")
        return False
    if conclusion == "success":
        say(f"PR #{number}: checks on {head} passed")
        return True
    if check_branch(branch, head):
        return True
    report(f"PR #{number}: Sandbox image on {head} did not pass; it needs a person")
    return False


def bot_heads(prefix):
    """Returns origin's branches starting with prefix, or None on failure."""
    pattern = f"refs/heads/{prefix}"
    result = run(("git", "ls-remote", "--heads", "origin", f"{pattern}*"), stdout=subprocess.PIPE)
    if result.returncode != 0:
        return None
    refs = (line.partition("\t")[2] for line in result.stdout.splitlines())
    return [ref.removeprefix("refs/heads/") for ref in refs if ref.startswith(pattern)]


def open_missing_pull(branch):
    """Opens the pull request of a branch its workflow pushed without one, as
    when gh pr create failed after the push, titled with its head commit's
    subject; returns whether the branch has a pull request. A branch whose
    pull request was closed keeps it: reopening it is a person's choice."""
    pulls = json_list(("gh", "pr", "list", "--state", "all", "--head", branch, "--json", "number"))
    if pulls is None:
        report(f"{branch}: cannot list its pull requests")
        return False
    if pulls:
        return True
    if run(("git", "fetch", "-q", "--no-tags", "origin", f"refs/heads/{branch}")).returncode != 0:
        report(f"{branch}: cannot fetch it")
        return False
    subject = run(("git", "log", "-1", "--format=%s", "FETCH_HEAD"), stdout=subprocess.PIPE)
    if subject.returncode != 0:
        report(f"{branch}: cannot read its head commit")
        return False
    body = (f"Opened by `ci-plan bot-branches`: the workflow that pushed `{branch}` "
            "did not open its pull request.")
    create = ("gh", "pr", "create", "--base", "main", "--head", branch, "--label", BOT_LABEL,
              "--title", subject.stdout.strip(), "--body", body)
    if run(create).returncode != 0:
        report(f"{branch}: cannot open its pull request")
        return False
    say(f"{branch}: opened its missing pull request")
    return True


def bot_branches(args):
    heads = bot_heads(args.prefix)
    if heads is None:
        report(f"ci-plan: cannot list the branches starting with {args.prefix}")
        return 1
    opened = all([open_missing_pull(branch) for branch in heads])
    pulls = open_pulls(BOT_FIELDS)
    if pulls is None:
        report("ci-plan: cannot list the open pull requests")
        return 1
    ours = [pull for pull in pulls if not pull.get("isCrossRepository")
            and (pull.get("headRefName") or "").startswith(args.prefix)]
    return int(not (all([upkeep_pull(pull) for pull in ours]) and opened))
