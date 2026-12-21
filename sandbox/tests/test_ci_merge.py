"""ci-plan merge-sweep and bot-branches, run against a stub gh and a temporary
git repository that is its own origin."""

import json
import os
import subprocess
import textwrap

import pytest

from conftest import SANDBOX

PLAN = str(SANDBOX / "bin" / "ci-plan")

GH_STUB = textwrap.dedent("""\
    #!/usr/bin/env python3
    import json, pathlib, subprocess, sys
    here = pathlib.Path(__file__).parent
    args = sys.argv[1:]
    with (here / "calls.jsonl").open("a") as log:
        log.write(json.dumps(args) + "\\n")
    state = json.loads((here / "state.json").read_text())
    if args[:2] == ["pr", "list"]:
        pulls = state["pulls"]
        if "--head" in args:
            head = args[args.index("--head") + 1]
            pulls = [pull for pull in pulls if pull["headRefName"] == head]
        print(json.dumps(pulls))
    elif args[0] == "api":
        sha = args[1].rsplit("head_sha=", 1)[1]
        print(json.dumps({"workflow_runs": state["runs"].get(sha, [])}))
    elif args[:2] == ["pr", "merge"]:
        flaky = here / f"flaky-{args[2]}"
        if flaky.exists():
            flaky.unlink()
            print("Base branch was modified")
            sys.exit(1)
        print("merged")
    elif args[:2] == ["workflow", "run"]:
        (here / "dispatched").write_text("")
    elif args[:2] == ["run", "list"]:
        branch = args[args.index("--branch") + 1]
        sha = subprocess.run(["git", "rev-parse", f"refs/heads/{branch}"],
                             capture_output=True, text=True).stdout.strip()
        runs = [{"databaseId": 3, "headSha": sha}]
        if (here / "dispatched").exists():
            runs += [{"databaseId": 8, "headSha": "1" * 40}, {"databaseId": 7, "headSha": sha}]
        print(json.dumps(runs))
""")


def git(repo, *args):
    result = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=repo, check=True, capture_output=True, text=True,
    )
    return result.stdout.strip()


def commit_files(repo, files):
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "c")
    return git(repo, "rev-parse", "HEAD")


class Forge:
    """A repository that is its own origin, with a stub gh first on PATH."""

    def __init__(self, root):
        self.repo = root / "repo"
        self.bin = root / "bin"
        self.repo.mkdir()
        self.bin.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        commit_files(self.repo, {"sandbox/Dockerfile": "FROM a\n", "sandbox/docker-bake.json": "{}\n"})
        git(self.repo, "remote", "add", "origin", str(self.repo))
        self.base = git(self.repo, "rev-parse", "HEAD")
        self.pulls, self.runs = [], {}
        gh = self.bin / "gh"
        gh.write_text(GH_STUB)
        gh.chmod(0o755)

    def pull(self, number, files, branch=None, conclusion=None, author="alice", labels=(), **fields):
        """Opens a pull request whose head adds files to the base commit."""
        git(self.repo, "switch", "-q", "--detach", self.base)
        head = commit_files(self.repo, files)
        git(self.repo, "update-ref", f"refs/pull/{number}/head", head)
        if branch:
            git(self.repo, "update-ref", f"refs/heads/{branch}", head)
        git(self.repo, "switch", "-q", "main")
        if conclusion:
            self.runs[head] = [{"created_at": "2026-01-01T00:00:00Z", "conclusion": conclusion}]
        self.pulls.append({
            "number": number, "isDraft": False, "headRefOid": head, "headRefName": branch or f"b{number}",
            "author": {"login": author}, "labels": [{"name": name} for name in labels],
            "isCrossRepository": False, **fields,
        })
        return head

    def calls(self, *heads):
        lines = (self.bin / "calls.jsonl").read_text().splitlines()
        return [call for call in map(json.loads, lines) if call[:2] in [list(head) for head in heads]]

    def plan(self, *args):
        (self.bin / "state.json").write_text(json.dumps({"pulls": self.pulls, "runs": self.runs}))
        # The rebase commits; CI runners have no git identity of their own.
        identity = {f"GIT_{role}_{key}": value for role in ("AUTHOR", "COMMITTER")
                    for key, value in (("NAME", "t"), ("EMAIL", "t@t"))}
        env = {**os.environ, **identity, "PATH": f"{self.bin}:{os.environ['PATH']}"}
        return subprocess.run([PLAN, *args], cwd=self.repo, env=env, capture_output=True, text=True, check=False)


@pytest.fixture
def forge(exec_tmp):
    return Forge(exec_tmp)


def test_merge_sweep_merges_ready_passed_pulls_and_asks_dependabot_to_rebase(forge):
    squash = forge.pull(1, {"docs/1": "x"}, conclusion="success", labels=["automerge-squash"])
    flaky = forge.pull(2, {"docs/2": "x"}, conclusion="success", labels=["automerge"])
    forge.pull(3, {"sandbox/Dockerfile": "FROM b\n"}, conclusion="success", author="dependabot[bot]")
    forge.pull(4, {"docs/4": "x"}, conclusion="failure", labels=["automerge"])
    forge.pull(5, {"docs/5": "x"}, conclusion="success", labels=["automerge"], isDraft=True)
    commit_files(forge.repo, {"sandbox/docker-bake.json": '{"a": 1}\n'})
    (forge.bin / "flaky-2").write_text("")
    result = forge.plan("merge-sweep")
    assert result.returncode == 0, result.stderr
    tail = ("--delete-branch", "--match-head-commit")
    assert forge.calls(("pr", "merge"), ("pr", "comment"), ("workflow", "run")) == [
        ["pr", "merge", "1", "--squash", *tail, squash],
        ["pr", "merge", "2", "--merge", *tail, flaky],
        ["pr", "merge", "2", "--merge", *tail, flaky],
        ["pr", "comment", "3", "--body", "@dependabot rebase"],
        ["workflow", "run", "release.yml", "--ref", "main"],
    ]


@pytest.mark.timeout(120)
def test_bot_branches_rebases_refused_branch_and_dispatches_its_check(forge):
    old = forge.pull(10, {"sandbox/Dockerfile": "FROM b\n"}, branch="claude-stable/a")
    forge.pull(11, {"docs/11": "x"}, branch="distro-refresh/b")
    forge.pull(12, {"docs/12": "x"}, branch="claude-stable/c", isCrossRepository=True)
    main = commit_files(forge.repo, {"sandbox/docker-bake.json": '{"a": 1}\n'})
    for number in (11, 12):
        git(forge.repo, "update-ref", "-d", f"refs/pull/{number}/head")
    result = forge.plan("bot-branches", "claude-stable/")
    assert result.returncode == 0, result.stderr
    new = git(forge.repo, "rev-parse", "refs/heads/claude-stable/a")
    assert git(forge.repo, "rev-parse", f"{new}^") == main
    assert new != old
    assert forge.calls(("workflow", "run"), ("run", "watch")) == [
        ["workflow", "run", "sandbox-image.yml", "--ref", "claude-stable/a"],
        ["run", "watch", "7", "--exit-status", "--interval", "60"],
    ]


def test_bot_branches_opens_the_pull_request_its_workflow_pushed_without_one(forge):
    forge.pull(20, {"docs/20": "x"}, branch="claude-stable/a", conclusion="success")
    git(forge.repo, "switch", "-q", "-c", "claude-stable/b", forge.base)
    commit_files(forge.repo, {"sandbox/claude/package.json": "{}\n"})
    git(forge.repo, "commit", "-q", "--amend", "-m", "Pin Claude Code b, npm's stable release")
    git(forge.repo, "switch", "-q", "-c", "distro-refresh/c", forge.base)
    git(forge.repo, "switch", "-q", "main")
    result = forge.plan("bot-branches", "claude-stable/")
    assert result.returncode == 0, result.stderr
    [create] = forge.calls(("pr", "create"))
    assert create[:-1] == [
        "pr", "create", "--base", "main", "--head", "claude-stable/b", "--label", "automerge-squash",
        "--title", "Pin Claude Code b, npm's stable release", "--body",
    ]
