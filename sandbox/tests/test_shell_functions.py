"""The sandbox shell functions and their installer: the installer adds one
source line once; the functions refuse a folder without .sandbox/env and pass
the right docker commands, in bash and, when installed, zsh; launches wait for
stopping groups and clean up orphaned sessions; an agent session ends by
removing only the released images nothing uses; at a Git repository's root
without .sandbox/env, sandbox initializes and stages it before launching, but
nowhere else; and an agent launch from an installed copy updates it from its
recorded source, loads a newer installed copy and reruns, while a failed check
or a bad download keeps it."""

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from conftest import SANDBOX, run

INSTALL = SANDBOX / "bin" / "install-shell-functions"
CHECKOUT = SANDBOX / "shell" / "sandbox.sh"
STUBS = SANDBOX / "tests" / "stubs"

COMPOSE = "compose --env-file .sandbox/env"
UNLOCK = f"{COMPOSE} run --rm ssh-unlock --if-needed "
LAUNCH = f"{COMPOSE} run --rm "
AGENT = "--pull missing --build --label ai-coding-sandbox.client=ID "
STATUS = f"{COMPOSE} exec -T lifecycle sandbox-lifecycle status"
STOP = f"{COMPOSE} exec -T lifecycle sandbox-lifecycle stop"
POLL = (
    f"{COMPOSE} ps -q --status running lifecycle egress-proxy docker publish ssh-agent"
)
ALL = f"{COMPOSE} --profile *"
IMAGES = (
    "image ls --no-trunc --digests --format {{.ID}} {{.Tag}} {{.Digest}} "
    "ghcr.io/bryanwieg/ai-coding-sandbox"
)
PLAIN = f"{LAUNCH}{AGENT}claude "
WAITING = (
    "sandbox: waiting for this project's previous session group to stop, "
    "so this launch starts with the current settings."
)
FORCING = "sandbox: forcing the previous session group's stuck containers to stop: lifecycle docker"


def flat(text):
    """The output as `tr '\\n' ' '` gives it: the stub prints one argument per line."""
    return text.replace("\n", " ")


@pytest.fixture
def outside_tmp():
    """A folder outside any Git work tree that stubs can run from: the functions
    stop in a repository's subfolder, and /tmp is noexec in sandbox sessions,
    whose /cache allows exec."""
    cache = Path("/cache")
    if cache.is_dir() and os.access(cache, os.W_OK):
        (cache / "tmp").mkdir(exist_ok=True)
        path = Path(tempfile.mkdtemp(dir=cache / "tmp", prefix="test."))
    else:
        path = Path(tempfile.mkdtemp(prefix="test."))
    yield path
    shutil.rmtree(path, ignore_errors=True)


class Functions:
    """The functions in one shell, with stub docker and sleep commands."""

    def __init__(self, shell, folder):
        self.shell = shell
        self.folder = folder
        self.bin = folder / "bin"
        self.bin.mkdir()
        shutil.copy(STUBS / "functions-docker", self.bin / "docker")
        shutil.copy(STUBS / "functions-sleep", self.bin / "sleep")
        self.log = folder / "commands"
        self.states = folder / "states"
        self.tmp = folder / "tmp"
        self.tmp.mkdir()
        self.removed = folder / "removed"
        for path in (self.log, self.states, self.removed):
            path.write_text("")
        self.project = folder / "project"
        (self.project / ".sandbox").mkdir(parents=True)
        (self.project / ".sandbox" / "env").write_text("")
        self.env = os.environ | {
            "SANDBOX_TEST_SLEEP": shutil.which("sleep"),
            "SANDBOX_TEST_LOG": str(self.log),
            "SANDBOX_TEST_STATES": str(self.states),
            "SANDBOX_TEST_REMOVED": str(self.removed),
            "TMPDIR": str(self.tmp),
        }

    def run(self, script, cwd=None, functions=CHECKOUT, path=None, **env):
        """Source FUNCTIONS in the shell and run SCRIPT in CWD (the project)."""
        search = f"{self.bin}:{self.env['PATH']}"
        if path:
            search = f"{path}:{search}"
        return run(
            [self.shell, "-c", f'. "{functions}"; {script}'],
            cwd=cwd or self.project,
            env=self.env | {"PATH": search} | env,
        )

    def lines(self, log=None):
        return (log or self.log).read_text().splitlines()

    def set_states(self, *states):
        self.states.write_text("".join(f"{s}\n" for s in states))


@pytest.fixture(params=["bash", "zsh"])
def fn(request, outside_tmp):
    if not shutil.which(request.param):
        pytest.skip(f"{request.param} is not installed")
    return Functions(request.param, outside_tmp)


@pytest.fixture
def ssh(fn):
    """Turns SSH on for the project: the prefix sets the profile in the shell."""
    (fn.project / ".sandbox" / "ssh").mkdir()
    return "COMPOSE_PROFILES=docker,ssh "


# The installer.


def test_installer_adds_one_source_line_once(tmp_path):
    rc = tmp_path / "rc"
    rc.write_text("# existing\n")
    assert run([str(INSTALL), str(rc)]).returncode == 0
    again = run([str(INSTALL), str(rc)])
    assert "already in" in again.stdout
    lines = rc.read_text().splitlines()
    assert (
        len([line for line in lines if re.fullmatch(r'\. ".*/shell/sandbox.sh"', line)])
        == 1
    )
    assert "# existing" in lines


def test_installer_picks_rc_file_from_shell(tmp_path):
    (tmp_path / "z").mkdir()
    env = os.environ | {
        "HOME": str(tmp_path),
        "SHELL": "/usr/bin/zsh",
        "ZDOTDIR": str(tmp_path / "z"),
    }
    assert run([str(INSTALL)], env=env).returncode == 0
    assert "shell/sandbox.sh" in (tmp_path / "z" / ".zshrc").read_text()


def test_installer_refuses_unknown_shell(tmp_path):
    result = run(
        [str(INSTALL)], env=os.environ | {"HOME": str(tmp_path), "SHELL": "/bin/fish"}
    )
    assert result.returncode != 0
    assert "unsupported shell" in result.stderr


# Launching.


def test_home_is_never_initialized(fn):
    empty = fn.folder / "empty"
    empty.mkdir()
    result = fn.run(f"HOME='{empty}' sandbox", cwd=empty)
    assert result.returncode != 0
    assert "no .sandbox/env here" in result.stderr
    assert "sandbox-init-config" not in result.stdout.splitlines()


def test_launch_prepares_images_quietly_and_checks_the_group(fn, ssh):
    """With SSH on, a launch prepares images before the unlock, checks the
    group on both sides of it, and cleans up by the same label; unchanged
    images run no prune."""
    result = fn.run(f"{ssh}SANDBOX_TEST_STATE=active sandbox claude")
    assert result.stderr == ""
    assert "preparing image" not in result.stdout
    log = fn.lines()
    launch = re.compile(
        r".* run --rm --pull missing --build --label ai-coding-sandbox.client=([0-9.]*) claude"
    )
    clients = [m.group(1) for line in log if (m := launch.fullmatch(line))]
    assert len(clients) == 1
    client = clients[0]
    assert re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", client)
    assert log == [
        IMAGES,
        f"{COMPOSE} pull --quiet --policy missing --include-deps --ignore-buildable claude",
        f"{COMPOSE} build --quiet --with-dependencies claude",
        STATUS,
        UNLOCK.strip(),
        STATUS,
        f"{LAUNCH}--pull missing --build --label ai-coding-sandbox.client={client} claude",
        f"ps -aq --filter label=ai-coding-sandbox.client={client}",
        IMAGES,
    ]


def test_failed_image_preparation_shows_its_output(fn, ssh):
    result = fn.run(f"{ssh}SANDBOX_TEST_FAIL=pull sandbox")
    assert result.returncode == 50
    assert result.stdout == ""
    errors = result.stderr.splitlines()
    assert "preparing image on stdout" in errors
    assert "preparing image on stderr" in errors
    assert fn.lines()[-1].split(" ")[3] == "pull"


def test_short_sessions_wait_for_the_idle_group(fn):
    """With no broker neither wait polls. The second short session sees the
    first group's idle state and launches once its containers exit."""
    fn.set_states("absent", "idle")
    result = fn.run(
        "SANDBOX_TEST_RUNNING=1; export SANDBOX_TEST_RUNNING; sandbox claude && sandbox codex"
    )
    assert result.stderr.rstrip("\n") == WAITING
    output = result.stdout.splitlines()
    assert "claude" in output
    assert "codex" in output
    log = fn.lines()
    assert log.count(POLL) == 2
    assert log.count("sleep") == 1
    first_launch = next(
        i
        for i, line in enumerate(log)
        if re.search(r" run --rm --pull missing --build --label .* claude$", line)
    )
    assert log.index(POLL) > first_launch


def test_wait_during_ssh_preparation_unlocks_again(fn, ssh):
    fn.set_states("active", "idle")
    result = fn.run(f"{ssh}sandbox")
    assert result.stderr.rstrip("\n") == WAITING
    log = fn.lines()
    assert log.count(UNLOCK.strip()) == 2
    polls = [i for i, line in enumerate(log) if line == POLL]
    assert len(polls) == 1
    assert log[polls[0] + 1] == UNLOCK.strip()


def test_group_gone_before_second_status_check(fn, ssh):
    fn.set_states("active", "absent")
    assert fn.run(f"{ssh}sandbox").returncode == 0
    pattern = re.compile(r"sandbox-lifecycle status$|ssh-unlock --if-needed$| --label ")
    seen = [
        re.sub(r" --label .*$", " --label", line)
        for line in fn.lines()
        if pattern.search(line)
    ]
    assert seen == [
        STATUS,
        UNLOCK.strip(),
        STATUS,
        UNLOCK.strip(),
        f"{LAUNCH}--pull missing --build --label",
    ]


def test_group_made_joinable_while_waiting(fn):
    fn.set_states("idle", "active")
    result = fn.run("SANDBOX_TEST_RUNNING=40 sandbox")
    assert result.stderr.rstrip("\n") == WAITING
    log = fn.lines()
    assert log.count(POLL) == 1
    assert not [line for line in log if re.match(r"(sleep|rm -f )", line)]


@pytest.mark.parametrize("failure", ["none", "remove"])
def test_wait_is_bounded_when_broker_disappears(fn, failure):
    fn.set_states("idle")
    result = fn.run(f"SANDBOX_TEST_RUNNING=40 SANDBOX_TEST_FAIL={failure} sandbox")
    assert result.stderr.rstrip("\n") == f"{WAITING}\n{FORCING}"
    log = fn.lines()
    assert log.count(POLL) == 40
    assert log.count("sleep") == 39
    assert [line for line in log if line.startswith("rm -f ")] == [
        "rm -f c1",
        "rm -f c2",
    ]
    if failure == "none":
        assert result.returncode == 0
        assert "claude" in result.stdout.splitlines()
    else:
        assert result.returncode == 1
        assert result.stdout == ""


def test_client_left_behind_is_removed(fn):
    """With SSH off, the agent's run is the only Compose call after the status
    check; a run that brought an image prunes after the cleanup."""
    result = fn.run("SANDBOX_TEST_LEFT=c9 SANDBOX_TEST_PULLED=1 sandbox")
    assert "client left behind" in result.stderr
    assert [re.sub(r"client=[0-9.]+", "client=ID", line) for line in fn.lines()] == [
        IMAGES,
        STATUS,
        PLAIN.strip(),
        "ps -aq --filter label=ai-coding-sandbox.client=ID",
        "stop -t 15 c9",
        "rm -f c9",
        IMAGES,
        f"{COMPOSE} config --images",
    ]
    assert list(fn.tmp.iterdir()) == []


KILL_LAUNCHER = """
    sandbox >/dev/null 2>&1 & launcher=$!
    for _ in $(seq 50); do
        grep -Fq "$SANDBOX_TEST_READY" "$SANDBOX_TEST_LOG" && break
        sleep 0.1
    done
    kill -KILL "$launcher" || exit 1
    wait "$launcher" 2>/dev/null || :
    for _ in $(seq 80); do
        grep -Fxq "rm -f c7" "$SANDBOX_TEST_LOG" && [ -z "$(ls -A "$TMPDIR")" ] && exit 0
        sleep 0.1
    done
    exit 1"""


@pytest.mark.timeout(60)
@pytest.mark.parametrize(
    ("point", "ready"), [("startup", " --label "), ("cleanup", "stop -t 15 c7")]
)
def test_killed_launcher_leaves_no_client(fn, point, ready):
    """Kill only the launching subshell. Its parent stays alive until the
    watcher has stopped and removed the late or partially cleaned-up client."""
    log = fn.folder / f"{point}-log"
    log.write_text("")
    result = fn.run(
        KILL_LAUNCHER,
        SANDBOX_TEST_LOG=str(log),
        SANDBOX_TEST_INTERRUPT=point,
        SANDBOX_TEST_READY=ready,
        SANDBOX_TEST_LEFT="c7",
    )
    assert result.returncode == 0, result.stderr
    lines = fn.lines(log)
    launch = re.compile(r".* --label (ai-coding-sandbox.client=[0-9.]*) claude")
    labels = [m.group(1) for line in lines if (m := launch.fullmatch(line))]
    assert len(labels) == 1
    assert lines.count(f"ps -aq --filter label={labels[0]}") >= 2
    if point == "cleanup":
        assert lines.count("stop -t 15 c7") == 2
    assert lines[-2:] == ["stop -t 15 c7", "rm -f c7"]


@pytest.mark.parametrize("state", ["active", "absent"])
def test_sandbox_stop(fn, state):
    assert (
        fn.run(
            f"SANDBOX_TEST_RUNNING=1 SANDBOX_TEST_STATE={state} sandbox-stop"
        ).returncode
        == 0
    )
    expected = [STOP]
    if state == "active":
        expected += [POLL, "sleep", POLL]
    expected += [
        f"{ALL} ps -a -q",
        "rm -f one-off",
        "rm -f exited",
        f"{ALL} down --remove-orphans",
    ]
    assert fn.lines() == expected


def test_sandbox_status(fn):
    result = fn.run("SANDBOX_TEST_STATE=active sandbox-status")
    assert (
        result.stdout
        == "state=active\njoinable=yes\nremaining=0\nagents=claude\nservices=docker\n"
    )


@pytest.mark.parametrize(
    ("script", "expected"),
    [
        pytest.param("sandbox", PLAIN, id="default agent"),
        pytest.param(
            "sandbox claude bash", f"{LAUNCH}{AGENT}claude bash ", id="arguments"
        ),
        pytest.param(
            "unset HERDR_AGENT; SANDBOX_TEST_HERDR=1 sandbox",
            f"HERDR_AGENT=claude {LAUNCH}{AGENT}claude ",
            id="herdr agent",
        ),
    ],
)
def test_launch_commands(fn, script, expected):
    assert flat(fn.run(script).stdout) == expected


def test_failed_step_launches_nothing(fn):
    """With SSH off, a failed pull fails the agent's run, whose output shows;
    the client cleanup still runs and the listing taken after it fails runs no
    prune."""
    result = fn.run("SANDBOX_TEST_FAIL=pull sandbox codex")
    assert result.returncode == 50
    assert "codex" not in result.stdout.splitlines()
    assert "pulling image failed" in result.stderr.splitlines()
    log = fn.lines()
    assert log[-2].startswith("ps -aq --filter label=ai-coding-sandbox.client=")
    assert log[-1] == IMAGES


# The policy copy the proxy applies.


def test_launch_reports_policy_changes_and_keeps_an_exact_copy(fn):
    """Each launch lists the entries added and removed since the copy the last
    launch made, then replaces the copy byte for byte; the state folder stays
    out of Git."""
    subprocess.run(["git", "init", "-q", str(fn.project)], check=True)
    policy = fn.project / ".sandbox" / "egress-policy.yaml"
    copy = fn.project / ".sandbox" / "state" / "egress-policy.yaml"

    def changes(text):
        policy.write_text(text)
        result = fn.run("sandbox")
        lines = result.stderr.splitlines()
        assert copy.read_bytes() == policy.read_bytes()
        return lines[1:]

    https = "# names\nhttps:\n  - api.example.com # the API\n"
    assert changes(https) == ["  + https api.example.com"]
    assert changes(https) == []
    assert changes("ssh:\n  - api.example.com\n") == [
        "  + ssh api.example.com",
        "  - https api.example.com",
    ]
    assert (fn.project / ".sandbox" / "state" / ".gitignore").read_text() == "*\n"
    assert run(
        ["git", "-C", str(fn.project), "status", "--porcelain"]
    ).stdout.split() == [
        "??",
        ".sandbox/",
    ]


@pytest.mark.parametrize("kind", ["tracked", "linked folder", "linked copy"])
def test_tracked_or_linked_state_stops_the_launch_before_compose(fn, kind):
    subprocess.run(["git", "init", "-q", str(fn.project)], check=True)
    sandbox = fn.project / ".sandbox"
    state = sandbox / "state"
    elsewhere = fn.folder / "elsewhere"
    elsewhere.mkdir()
    if kind == "linked folder":
        state.symlink_to(elsewhere)
    else:
        state.mkdir()
        if kind == "linked copy":
            (state / "egress-policy.yaml").symlink_to(elsewhere / "policy")
        else:
            (state / "egress-policy.yaml").write_text("https:\n")
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(fn.project),
                    "add",
                    "-f",
                    ".sandbox/state/egress-policy.yaml",
                ],
                check=True,
            )
    result = fn.run("sandbox")
    assert result.returncode != 0
    assert ("git rm -r --cached .sandbox/state" in result.stderr) == (kind == "tracked")
    assert [line for line in fn.lines() if line.startswith("compose")] == []


# Pruning released images.

RELEASED = "ghcr.io/bryanwieg/ai-coding-sandbox@sha256:aaa ghcr.io/bryanwieg/ai-coding-sandbox@sha256:eee"


def test_session_end_removes_unused_untagged_images(fn):
    """Untagged released images that neither the project nor a container uses
    go; tagged ones stay."""
    result = fn.run(f"SANDBOX_TEST_IMAGES='{RELEASED}' SANDBOX_TEST_PULLED=1 sandbox")
    assert fn.removed.read_text().split() == [
        "ghcr.io/bryanwieg/ai-coding-sandbox@sha256:ccc"
    ]
    assert "removed 1 superseded sandbox images" in result.stderr


def test_prune_keeps_images_of_a_dev_project(fn):
    fn.run(
        f"SANDBOX_TEST_IMAGES='{RELEASED} ai-coding-sandbox-dev:agent' sandbox-prune"
    )
    assert fn.removed.read_text() == ""


# Initializing a project.


def staged(repo):
    return run(
        ["git", "-C", str(repo), "diff", "--cached", "--name-only"]
    ).stdout.split()


@pytest.fixture
def repo(fn):
    path = fn.folder / "repo"
    (path / "sub").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    return path


def test_repository_subfolder_is_not_initialized(fn, repo):
    result = fn.run("SANDBOX_TEST_INIT=1 sandbox", cwd=repo / "sub")
    assert result.returncode != 0
    assert "no .sandbox/env here" in result.stderr
    assert not (repo / ".sandbox").exists()
    assert not (repo / "sub" / ".sandbox").exists()


def test_failed_init_launches_nothing(fn, repo):
    result = fn.run("SANDBOX_TEST_INIT=1 SANDBOX_TEST_FAIL=init sandbox", cwd=repo)
    assert result.returncode == 49
    assert "claude" not in result.stdout.splitlines()
    assert staged(repo) == []


def test_repository_root_is_initialized_and_staged(fn, repo):
    result = fn.run("SANDBOX_TEST_INIT=1 sandbox", cwd=repo)
    output = result.stdout.splitlines()
    assert "sandbox-init-config" in output
    assert output[-1] == "claude"
    assert "staged .sandbox/" in result.stderr
    assert staged(repo) == [".sandbox/.gitignore", ".sandbox/egress-policy.yaml"]


def test_folder_outside_a_work_tree_is_initialized_without_staging(fn):
    """A folder outside any work tree, such as one holding several
    repositories, is initialized without staging."""
    workspace = fn.folder / "workspace"
    subprocess.run(["git", "init", "-q", str(workspace / "repo")], check=True)
    result = fn.run("SANDBOX_TEST_INIT=1 sandbox", cwd=workspace)
    assert result.stdout.splitlines()[-1] == "claude"
    assert (workspace / ".sandbox" / "env").is_file()
    assert "staged" not in result.stderr
    assert (
        run(["git", "-C", str(workspace / "repo"), "status", "--porcelain"]).stdout
        == ""
    )


def test_repository_ignoring_sandbox_folder_is_not_staged(fn):
    ignored = fn.folder / "ignored"
    subprocess.run(["git", "init", "-q", str(ignored)], check=True)
    (ignored / ".gitignore").write_text(".sandbox/\n")
    result = fn.run("SANDBOX_TEST_INIT=1 sandbox", cwd=ignored)
    assert result.stdout.splitlines()[-1] == "claude"
    assert "ignored by Git here" in result.stderr
    assert staged(ignored) == []


def test_sandbox_init_runs_the_init_image(fn):
    output = flat(fn.run("sandbox-init --reference /ref").stdout)
    project = fn.project
    assert re.fullmatch(
        re.escape("run --rm --pull=always -it --network none --read-only ")
        + ".* --cap-drop ALL .* "
        + re.escape(
            f"-v {project}:/project -e HOST_PWD={project} "
            "ghcr.io/bryanwieg/ai-coding-sandbox:init-latest sandbox-init-config --reference /ref "
        ),
        output,
    ), output


def test_sandbox_init_takes_another_image(fn):
    output = flat(
        fn.run("SANDBOX_INIT_IMAGE=local-init:test sandbox-init --force").stdout
    )
    assert re.fullmatch(
        r"run --rm --pull=always .* local-init:test sandbox-init-config --force ",
        output,
    ), output


# Updating an installed copy.

UPDATED = "sandbox: updated the shell functions from file://{} and loaded them into this shell."
RELOADED = "sandbox: loaded the shell functions updated since this shell started."
UNCHECKED = "sandbox: could not check for shell function updates; continuing with the installed copy."


class Installed:
    """An installed copy of the functions, with a source-url record next to it."""

    def __init__(self, fn):
        self.fn = fn
        self.folder = fn.folder / "installed"
        self.copy = self.folder / "sandbox.sh"
        self.changed = fn.folder / "upstream-changed.sh"
        lines = []
        for line in CHECKOUT.read_text().splitlines(keepends=True):
            lines.append(line)
            if line == "sandbox() {\n":
                lines.append("    echo updated-launcher >&2\n")
                lines.append('    echo updated-launcher >> "$SANDBOX_TEST_LOG"\n')
        self.changed.write_text("".join(lines))

    def install(self, url):
        shutil.rmtree(self.folder, ignore_errors=True)
        self.folder.mkdir()
        shutil.copy(CHECKOUT, self.copy)
        (self.folder / "source-url").write_text(url + "\n")

    def run(self, script):
        return self.fn.run(script, functions=self.copy)

    def holds(self, source):
        """The copy holds SOURCE, and no temporary file is left next to it."""
        return self.copy.read_bytes() == source.read_bytes() and sorted(
            p.name for p in self.folder.iterdir()
        ) == ["sandbox.sh", "source-url"]


@pytest.fixture
def installed(fn):
    return Installed(fn)


def test_launch_updates_then_reruns_before_pulling(fn, installed):
    """The first launch updates, then reruns with the new definitions before it
    pulls images; the second finds nothing to update."""
    installed.install(f"file://{installed.changed}")
    result = installed.run("sandbox && sandbox")
    assert flat(result.stdout) == PLAIN + PLAIN
    errors = result.stderr.splitlines()
    assert errors.count(UPDATED.format(installed.changed)) == 1
    assert errors.count("updated-launcher") == 2
    assert installed.holds(installed.changed)
    log = fn.lines()
    first_pull = next(
        i for i, line in enumerate(log) if " --pull missing --build " in line
    )
    assert log.index("updated-launcher") < first_pull


def test_rerun_keeps_the_launch_arguments(installed):
    installed.install(f"file://{installed.changed}")
    assert (
        flat(installed.run("sandbox claude bash").stdout)
        == f"{LAUNCH}{AGENT}claude bash "
    )
    assert installed.holds(installed.changed)


def test_current_copy_launches_quietly(installed):
    installed.install(f"file://{CHECKOUT}")
    result = installed.run("sandbox")
    assert flat(result.stdout) == PLAIN
    assert not [
        line for line in result.stderr.splitlines() if line.startswith("sandbox:")
    ]
    assert installed.holds(CHECKOUT)


def test_copy_replaced_after_loading_is_loaded(installed):
    """A copy another terminal or install.sh replaced after this shell loaded it
    is loaded too, even when the check itself fails."""
    installed.install(f"file://{CHECKOUT}")
    replace = (
        f"cp '{installed.changed}' '{installed.copy}'; "
        f"printf '%s\\n' 'file://{installed.changed}' > '{installed.folder}/source-url'; sandbox"
    )
    result = installed.run(replace)
    assert flat(result.stdout) == PLAIN
    errors = result.stderr.splitlines()
    assert errors.count(RELOADED) == 1
    assert errors.count("updated-launcher") == 1
    assert "updated the shell functions from" not in result.stderr
    assert installed.holds(installed.changed)


def test_failed_check_keeps_the_copy(fn, installed):
    installed.install(f"file://{fn.folder}/missing")
    result = installed.run("sandbox")
    assert flat(result.stdout) == PLAIN
    assert result.stderr.rstrip("\n") == UNCHECKED
    assert installed.holds(CHECKOUT)


@pytest.mark.parametrize("bad", ["wrong", "unparsable"])
def test_bad_download_never_replaces_the_copy(fn, installed, bad):
    upstream = fn.folder / f"upstream-{bad}.sh"
    if bad == "wrong":
        upstream.write_text("echo not the functions\n")
    else:
        upstream.write_text(CHECKOUT.read_text() + "fi\n")
    installed.install(f"file://{upstream}")
    result = installed.run("sandbox")
    assert flat(result.stdout) == PLAIN
    assert result.stderr.rstrip("\n") == (
        f"sandbox: file://{upstream} is not valid sandbox shell functions; keeping the installed copy."
    )
    assert installed.holds(CHECKOUT)


def test_checkout_copy_never_updates(fn):
    """A checkout copy has no record: it never updates and requests nothing."""
    curl_bin = fn.folder / "curl-bin"
    curl_bin.mkdir()
    curl_log = fn.folder / "curl-log"
    curl_log.write_text("")
    (curl_bin / "curl").write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" >> "{curl_log}"\n')
    (curl_bin / "curl").chmod(0o755)
    result = fn.run("sandbox", path=curl_bin)
    assert flat(result.stdout) == PLAIN
    assert not [
        line for line in result.stderr.splitlines() if line.startswith("sandbox:")
    ]
    assert curl_log.read_text() == ""
