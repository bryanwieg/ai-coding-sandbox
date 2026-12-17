"""The initializer image, without either agent: sandbox-init-config writes the
project's .sandbox files owned by the runner, and only an explicit build
target builds."""

import os

import pytest

from conftest import SANDBOX, docker

pytestmark = [
    pytest.mark.docker,
    pytest.mark.host_run_pending,
    pytest.mark.timeout(600),
]

IMAGE = "ai-coding-sandbox-init:test"


@pytest.mark.usefixtures("owner_keeping_daemon")
def test_the_initializer_writes_the_project_files(exec_tmp):
    uid, gid = os.getuid(), os.getgid()
    project = exec_tmp / "project"
    project.mkdir()
    exec_tmp.chmod(0o755)
    # Even a root test runner must exercise non-root initialization; UID 7777
    # needs a project it can write, which the root runner can clean up.
    if uid == 0:
        uid = gid = 7777
        project.chmod(0o777)
    built = docker(
        "build --quiet --target session-init --tag {tag} {context}",
        tag=IMAGE,
        context=SANDBOX,
    )
    assert built.returncode == 0, built.stderr
    result = docker(
        "run --rm --network none --read-only --tmpfs /tmp --cap-drop ALL"
        " --security-opt no-new-privileges --user {user} -v {mount}"
        " -e HOST_PWD=/example/project {image} sandbox-init-config --reference /example",
        user=f"{uid}:{gid}",
        mount=f"{project}:/project",
        image=IMAGE,
        input="",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    folder = project / ".sandbox"
    for name in ("env", "agent.env"):
        info = (folder / name).stat()
        assert (info.st_uid, info.st_gid, info.st_mode & 0o777) == (uid, gid, 0o600)
    assert "agent.env" in (folder / ".gitignore").read_text().splitlines()
    env = (folder / "env").read_text().splitlines()
    for line in (
        "COMPOSE_PROJECT_NAME=project",
        "SANDBOX_REFERENCE=/example",
        f"SANDBOX_UID={uid}",
        f"SANDBOX_GID={gid}",
    ):
        assert line in env


def test_an_untargeted_build_is_refused():
    result = docker("build --quiet {context}", context=SANDBOX)
    assert result.returncode != 0
    assert "Name an image with --target" in result.stdout + result.stderr
