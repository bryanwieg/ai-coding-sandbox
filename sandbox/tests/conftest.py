"""Shared fixtures for the sandbox tests.

Host tests need Python 3, pytest and pytest-timeout. Tests that drive Docker
carry the `docker` marker: `pytest -m 'not docker'` runs the host tests only.
"""

import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import pytest

SANDBOX = Path(__file__).resolve().parents[1]
REPO = SANDBOX.parent
# Folders a container mounts or a stub runs from: /tmp is noexec in sandbox
# sessions and the session's Docker daemon cannot mount it.
EXEC_TMP = SANDBOX / "tests" / ".tmp"


AGENT_IMAGE = "ai-coding-sandbox-agent:test"
# Options every image test's container runs with: as in a session, the root
# filesystem is read-only, /tmp is noexec and no capability is kept.
LOCKED = shlex.split(
    "--network none --read-only --cap-drop ALL --security-opt no-new-privileges:true"
    " --tmpfs /tmp:rw,noexec,nosuid,nodev,mode=1777"
)
# A tmpfs with exec standing in for the project's cache volume.
CACHE = ["--tmpfs", "/cache:rw,exec,nosuid,nodev,mode=1777"]
# The --image REF of each Dockerfile TARGET, set when pytest configures the run;
# helpers without a pytest request read it here.
IMAGES = {}


def pytest_addoption(parser):
    parser.addoption(
        "--image",
        action="append",
        default=[],
        metavar="[TARGET=]REF",
        help="image the image tests use for Dockerfile TARGET (default agent) "
        "instead of building it from the checkout; repeatable",
    )


def pytest_configure(config):
    config.addinivalue_line("markers", "docker: the test needs a Docker daemon")
    pairs = (value.partition("=") for value in config.getoption("--image"))
    IMAGES.update(
        (target, ref) if sep else ("agent", target) for target, sep, ref in pairs
    )


def run(args, **kwargs):
    """Run a command with text output, captured unless stdout or stderr is given;
    never raises on a non-zero exit. A command that outlives a given timeout
    is killed and exits 124, as with timeout(1)."""
    if "stdout" not in kwargs and "stderr" not in kwargs:
        kwargs.setdefault("capture_output", True)
    kwargs.setdefault("text", True)
    try:
        return subprocess.run(args, check=False, **kwargs)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(args, 124, "", "timed out")


def docker_args(command, /, **values):
    """The arguments of `docker COMMAND`. COMMAND is split like a shell line
    after each {name} in it is replaced by its value, which stays one argument
    (a list value: one argument per item)."""
    quoted = {
        name: shlex.join(map(str, value))
        if isinstance(value, list)
        else shlex.quote(str(value))
        for name, value in values.items()
    }
    return ["docker", *shlex.split(command.format(**quoted))]


def docker(command, /, input=None, timeout=None, **values):
    """Run `docker COMMAND` as docker_args builds it, like run()."""
    return run(docker_args(command, **values), input=input, timeout=timeout)


def rootless():
    """Whether the Docker daemon is rootless, as in a sandbox session: it shows
    the runner's files as root's inside containers."""
    info = docker("info --format {format}", format="{{.SecurityOptions}}")
    return "name=rootless" in info.stdout


@pytest.fixture
def owner_keeping_daemon():
    """Skip the test on a rootless daemon, whose file owners its checks cannot
    tell apart from a real problem."""
    if rootless():
        pytest.skip(
            "needs a Docker daemon that keeps file owners (a host daemon or CI)"
        )


def target_image(target, tag):
    """TAG, holding the --image REF given for Dockerfile TARGET, pulled if
    missing, or else TARGET built from the checkout."""
    ref = IMAGES.get(target)
    if ref is None:
        build = docker(
            "build --quiet --target {target} --tag {tag} {context}",
            target=target,
            tag=tag,
            context=SANDBOX,
        )
        assert build.returncode == 0, build.stderr
        return tag
    if docker("image inspect {ref}", ref=ref).returncode != 0:
        pull = docker("pull --quiet {ref}", ref=ref)
        assert pull.returncode == 0, pull.stderr
    tagged = docker("image tag {ref} {tag}", ref=ref, tag=tag)
    assert tagged.returncode == 0, tagged.stderr
    return tag


@pytest.fixture(scope="session")
def agent_image():
    """The agent image under test, got once per run."""
    return target_image("agent", AGENT_IMAGE)


def in_container(image, script, options=(), user="", entrypoint=True):
    """Run SCRIPT with sh in a locked-down container of IMAGE, as USER when
    given, through the image's entrypoint unless ENTRYPOINT is false."""
    command = "run --rm -i {locked} {options}"
    command += " --user {user}" if user else ""
    command += " {image} sh -s" if entrypoint else " --entrypoint sh {image} -s"
    return docker(
        command,
        input=script,
        locked=LOCKED,
        options=list(options),
        user=user,
        image=image,
    )


def docker_name(request):
    """The test's full name, parameters included, as Docker names allow it:
    distinct for each test and parameter, and the same for every container or
    volume one test makes, so a restarted daemon finds its data again."""
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", request.node.name).strip("-")


@pytest.fixture(scope="session")
def run_id():
    """A name unique to this run, for its containers, volumes and networks."""
    return f"sandbox-pytest-{os.getpid()}"


@pytest.fixture(scope="session")
def label(run_id):
    """The label of every container, volume and network the run creates; they
    are removed at the end of the run."""
    yield f"sandbox-pytest={run_id}"
    selector = f"label=sandbox-pytest={run_id}"
    for kind, list_all, remove in (
        ("container", "-a", "-f -v"),
        ("volume", "", ""),
        ("network", "", ""),
    ):
        names = docker(
            f"{kind} ls {list_all} -q --filter {{selector}}", selector=selector
        ).stdout.split()
        if names:
            docker(f"{kind} rm {remove} {{names}}", names=names)


@pytest.fixture(scope="session")
def exec_tmp_factory():
    """Makes temporary folders like exec_tmp's, kept until the end of the run."""
    EXEC_TMP.mkdir(exist_ok=True)
    made = []

    def make():
        made.append(Path(tempfile.mkdtemp(dir=EXEC_TMP, prefix="test.")))
        return made[-1]

    yield make
    for path in made:
        shutil.rmtree(path, ignore_errors=True)


def wait_until(predicate, seconds, delay=1.0):
    """Call PREDICATE every DELAY seconds until it is true or SECONDS have
    passed; returns its last result."""
    deadline = time.monotonic() + seconds
    while not (result := predicate()) and time.monotonic() < deadline:
        time.sleep(delay)
    return result


@pytest.fixture
def exec_tmp():
    """A temporary folder that stubs can run from and containers can mount."""
    EXEC_TMP.mkdir(exist_ok=True)
    path = Path(tempfile.mkdtemp(dir=EXEC_TMP, prefix="test."))
    yield path
    shutil.rmtree(path, ignore_errors=True)


@pytest.fixture
def session_group(exec_tmp, run_id, request):
    """Makes the test's session group (see session_group.py), given a broker
    startup window or none; the group is removed after the test."""
    # session_group imports this module's helpers, so it loads on first use.
    from session_group import SessionGroup

    groups = []

    def make(startup_seconds=None):
        name = f"{run_id}-{docker_name(request)}"
        groups.append(SessionGroup(name, exec_tmp, startup_seconds))
        return groups[-1]

    yield make
    for group in groups:
        group.close()


def write_stub(folder, name, body):
    """Write an executable shell stub NAME in FOLDER and return its path."""
    path = Path(folder) / name
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)
    return path
