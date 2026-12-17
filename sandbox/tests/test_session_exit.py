"""Session exit in the real agent image: sandbox-start passes the terminal and
default Ctrl-C handling to the agent, forwards a stop, returns the agent's
status and runs the exit hooks after a normal exit only; the merged-branch
cleanup deletes exactly the branches whose work landed in the default branch;
and the scratchpad tidy-up runs the agent only when the scratchpad changed, at
a terminal, unless turned off."""

import os
import shlex
import time

import pytest

from conftest import docker, rootless, run, wait_until
from lifecycle import Lifecycle, build

pytestmark = [pytest.mark.docker, pytest.mark.timeout(300)]

USER = f"{os.getuid()}:{os.getgid()}"
LIBEXEC = "/usr/local/libexec/sandbox"
AGENT_STUB = r"""#!/bin/sh
sed -n 's/^SigIgn:\t*//p' /proc/self/status > /out/sigign
case "${1:-}" in
    read) read -r line; printf '%s\n' "$line" > /out/stdin ;;
    wait) trap 'echo stopped > /out/agent; exit 0' TERM; : > /out/ready; while :; do sleep 1; done ;;
esac
exit "${STUB_STATUS:-0}"
"""
RECORD_HOOK = """#!/bin/sh
[ -e "$SANDBOX_SESSION_STARTED" ] && echo "$SANDBOX_EXIT_REASON" > /out/hook
exit 1
"""


@pytest.fixture(scope="module")
def held(agent_image, label, run_id):
    build()
    broker = Lifecycle(f"{run_id}-exit", label)
    broker.start()
    broker.hold(agent_image)
    return broker


@pytest.fixture(scope="module")
def stubs(exec_tmp_factory):
    """A folder with the stub launcher, a recording exit hook, an empty hook
    folder and an output folder the containers write to."""
    folder = exec_tmp_factory()
    for name in ("empty", "exit.d", "out"):
        (folder / name).mkdir()
    (folder / "out").chmod(0o777)
    for path, body in (
        (folder / "agent", AGENT_STUB),
        (folder / "exit.d" / "10-record", RECORD_HOOK),
    ):
        path.write_text(body)
        path.chmod(0o755)
    return folder


def start(stubs, label, command, input=None, record_hooks=True, **values):
    """Run sandbox-start's container with no init hooks and the stub launcher,
    and with RECORD_HOOKS the recording exit hook in place of the image's;
    COMMAND and VALUES add to the docker run arguments as docker() takes them."""
    mounts = [
        f"{stubs}/empty:{LIBEXEC}/{folder}init.d:ro"
        for folder in ("", "claude/", "codex/")
    ]
    mounts += [f"{stubs}/agent:{LIBEXEC}/claude/agent:ro", f"{stubs}/out:/out"]
    if record_hooks:
        mounts += [f"{stubs}/exit.d:{LIBEXEC}/exit.d:ro"]
    volumes = [argument for mount in mounts for argument in ("-v", mount)]
    return docker(
        "run --init --rm --label {label} --user {user} --read-only --tmpfs /tmp:mode=1777"
        " -e SANDBOX_AGENT=claude {volumes} " + command,
        input=input,
        label=label,
        user=USER,
        volumes=volumes,
        **values,
    )


def read(path):
    return path.read_text().strip() if path.exists() else None


def test_agent_gets_terminal_signals_status_and_hooks(stubs, label, agent_image):
    out = stubs / "out"
    result = start(
        stubs,
        label,
        "-i -e STUB_STATUS=3 {image} sandbox-start read",
        input="hello\n",
        image=agent_image,
    )
    assert result.returncode == 3, "the agent's exit status is the session's"
    assert read(out / "stdin") == "hello"
    # SigIgn bits 2 and 3 (from 1) are SIGINT and SIGQUIT: Ctrl-C and Ctrl-\.
    assert int(read(out / "sigign"), 16) & 6 == 0
    # Exit hooks run after a normal exit, and their failure is ignored.
    assert read(out / "hook") == "normal"


def test_stop_reaches_the_agent_and_skips_exit_hooks(stubs, label, agent_image):
    out = stubs / "out"
    for path in out.iterdir():
        path.unlink()
    started = start(stubs, label, "-d {image} sandbox-start wait", image=agent_image)
    assert started.returncode == 0, started.stderr
    wait_until((out / "ready").exists, 10, 0.2)
    docker("stop --time 10 {container}", container=started.stdout.strip())
    assert read(out / "agent") == "stopped"
    assert read(out / "hook") is None


def branch_repo(folder):
    """A repository with a local origin and branches in every merge state;
    returns it and a git runner for it that takes a shell-like command."""
    repo, origin = folder / "repo", folder / "origin.git"

    def git(command, *paths):
        config = [
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "-c",
            "init.defaultBranch=main",
        ]
        result = run(
            ["git", "-C", str(repo), *config, *shlex.split(command), *map(str, paths)]
        )
        assert result.returncode == 0, result.stderr
        return result.stdout

    def commit(name, content):
        (repo / name).write_text(f"{content}\n")
        git(f"add {name}")
        git(f"commit --quiet -m '{name} {content}'")

    for path, bare in ((origin, ["--bare"]), (repo, [])):
        run(
            [
                "git",
                "-c",
                "init.defaultBranch=main",
                "init",
                "--quiet",
                *bare,
                str(path),
            ]
        )
    commit("base", 1)
    git("remote add origin", origin)
    git("push --quiet -u origin main")
    git("remote set-head origin main")
    git("switch --quiet -c merged")  # fast-forwarded into main
    commit("merged", 1)
    git("switch --quiet -c squashed main")  # two commits, squashed into one
    commit("squashed", 1)
    commit("squashed", 2)
    git("switch --quiet -c rebased main")  # two commits, picked onto a moved main
    commit("rebased", 1)
    commit("rebased-2", 1)
    git("switch --quiet -c open main")  # work not in main
    commit("open", 1)
    git("switch --quiet -c kept-worktree main")  # merged, checked out in a worktree
    commit("worktree", 1)
    git("switch --quiet -c current main")  # merged, and checked out
    commit("current", 1)
    git("switch --quiet main")
    git("merge --quiet --ff-only merged")
    git("merge --quiet --no-edit kept-worktree")
    git("merge --quiet --no-edit current")
    commit("other", 1)
    git("merge --quiet --squash squashed")
    git("commit --quiet -m squashed")
    git("cherry-pick rebased~1 rebased")
    git("push --quiet origin main")
    git("branch fresh")  # just created at main's tip
    git("worktree add --quiet", folder / "wt", "kept-worktree")
    git("switch --quiet current")
    return repo, git


def branches(git):
    return sorted(git("for-each-ref --format=%(refname:short) refs/heads").split())


def test_normal_exit_deletes_merged_branches(exec_tmp, label, agent_image, held, stubs):
    # Against a local origin mounted at the same path; the image's branch hook
    # runs through the lifecycle wrapper.
    repo, git = branch_repo(exec_tmp)
    result = start(
        stubs,
        label,
        "--network none {mount} -v {shared} -w {repo} -e SANDBOX_SESSION=1 {image} sandbox-start",
        record_hooks=False,
        mount=held.mount("agents"),
        shared=f"{exec_tmp}:{exec_tmp}",
        repo=repo,
        image=agent_image,
    )
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    if rootless():
        # A rootless daemon shows the runner's files as root's inside
        # containers, so git there refuses the repository (dubious ownership).
        pytest.skip(
            "merged-branch cleanup needs a Docker daemon that keeps file owners (a host daemon or CI)"
        )
    assert branches(git) == ["current", "fresh", "kept-worktree", "main", "open"], (
        output
    )
    assert any(
        line.startswith("Deleted merged branch squashed (was ")
        and "; restore: git branch squashed " in line
        for line in output.splitlines()
    ), output


def test_exit_cleanup_off_keeps_merged_branches(exec_tmp, agent_image):
    repo, git = branch_repo(exec_tmp)
    result = docker(
        "run --rm --user {user} --network none -v {shared} -w {repo} -e SANDBOX_SESSION=1"
        " -e SANDBOX_EXIT_CLEANUP=off --entrypoint sh {image} {hook}",
        user=USER,
        shared=f"{exec_tmp}:{exec_tmp}",
        repo=repo,
        image=agent_image,
        hook=f"{LIBEXEC}/exit.d/10-git-branches",
    )
    assert result.returncode == 0, result.stderr
    assert "merged" in branches(git)


@pytest.mark.parametrize(
    ("changed", "options", "tidied"),
    [
        pytest.param(False, ["-t"], False, id="unchanged scratchpad"),
        pytest.param(True, ["-t"], True, id="changed at a terminal"),
        pytest.param(True, [], False, id="no terminal"),
        pytest.param(
            True, ["-t", "-e", "SANDBOX_EXIT_REASON=hangup"], False, id="after a hangup"
        ),
    ],
)
def test_scratchpad_tidy_up(exec_tmp, agent_image, changed, options, tidied):
    # A stub claude records its call; the session started an hour ago.
    project, stub_dir, out = exec_tmp / "project", exec_tmp / "stubs", exec_tmp / "out"
    for folder in (project / ".ai-scratchpad", stub_dir, out):
        folder.mkdir(parents=True)
    out.chmod(0o777)
    stub = stub_dir / "claude"
    stub.write_text("#!/bin/sh\necho called > /out/curate\n")
    stub.chmod(0o755)
    now = time.time()
    for path, age in (
        (exec_tmp / "started", 3600),
        (project / ".ai-scratchpad" / ".session-days", 7200),
        (project / ".ai-scratchpad" / "old-note", 7200),
    ):
        path.touch()
        os.utime(path, (now - age, now - age))
    if changed:
        (project / ".ai-scratchpad" / "new-note").touch()
    docker(
        "run --rm --user {user} --network none -v {project}:/workspace/p -w /workspace/p"
        " -v {started}:/started:ro -v {stubs}:/stubs:ro -v {out}:/out"
        " -e PATH=/stubs:/usr/local/bin:/usr/bin:/bin -e SANDBOX_SESSION=1 -e SANDBOX_AGENT=claude"
        " -e SANDBOX_SESSION_STARTED=/started {options} --entrypoint sh {image} {hook}",
        user=USER,
        project=project,
        started=exec_tmp / "started",
        stubs=stub_dir,
        out=out,
        options=options,
        image=agent_image,
        hook=f"{LIBEXEC}/exit.d/20-scratchpad",
    )
    assert (out / "curate").exists() == tidied
