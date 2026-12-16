"""The Compose session's bind mounts, without agent state or sidecars: the
project is writable, its .sandbox folder is not, and the reference is mounted
read-only when one is set. An unrelated reference has no project mountpoint
beneath it: nesting the writable project inside that read-only mount
reproduces the runc failure."""

import json
import os
import subprocess

import pytest

from conftest import SANDBOX, docker, run

pytestmark = [
    pytest.mark.docker,
    pytest.mark.host_run_pending,
    pytest.mark.timeout(300),
]

IMAGE = "busybox:1.37"
COMPOSE_FILE = SANDBOX / "compose.session.yaml"
CHECKS = """
test "$PWD" = /workspace/sandbox-reference-test
touch project-marker && rm project-marker
! touch .sandbox/env 2>/dev/null
if [ -n "$SANDBOX_REFERENCE" ]; then
    grep -rq "reference marker" /reference
    ! touch /reference/new-file 2>/dev/null
else
    test ! -d /reference
    test ! -s /reference
fi
"""


def session_service(project, reference):
    """The codex service's user, hardening and bind mounts as Compose renders
    them for PROJECT and REFERENCE, on the busybox image without a network."""
    env = os.environ | {
        "SANDBOX_UID": str(os.getuid()),
        "SANDBOX_GID": str(os.getgid()),
        "SANDBOX_REFERENCE": reference,
        "PWD": str(project),
    }
    rendered = run(
        docker_compose(COMPOSE_FILE, "sandbox-reference-test")
        + ["--profile", "*", "config", "--format", "json"],
        cwd=project,
        env=env,
    )
    assert rendered.returncode == 0, rendered.stderr
    codex = json.loads(rendered.stdout)["services"]["codex"]
    service = {
        key: codex.get(key)
        for key in ("user", "read_only", "cap_drop", "security_opt", "working_dir")
    }
    service |= {
        "image": IMAGE,
        "network_mode": "none",
        "environment": {"SANDBOX_REFERENCE": codex["environment"]["SANDBOX_REFERENCE"]},
        "volumes": [volume for volume in codex["volumes"] if volume["type"] == "bind"],
    }
    return {"services": {"session": service}}


def docker_compose(file, project):
    return ["docker", "compose", "-f", str(file), "-p", project]


@pytest.fixture(scope="module")
def busybox():
    if docker("image inspect {image}", image=IMAGE).returncode != 0:
        pulled = docker("pull {image}", image=IMAGE)
        assert pulled.returncode == 0, pulled.stderr


@pytest.mark.usefixtures("busybox")
@pytest.mark.parametrize("reference", ["unrelated", "enclosing", "none"])
def test_the_session_mounts(exec_tmp, run_id, reference):
    # Readable by the container's user also on a rootless daemon, which shows
    # the runner's folders as root's.
    exec_tmp.chmod(0o755)
    project = exec_tmp / "project"
    (project / ".sandbox" / "ssh").mkdir(parents=True)
    (project / ".sandbox" / "env").touch(mode=0o600)
    (exec_tmp / "unrelated").mkdir()
    (exec_tmp / "unrelated" / "marker").write_text("reference marker\n")
    source = {"unrelated": exec_tmp / "unrelated", "enclosing": exec_tmp, "none": ""}
    compose_file = exec_tmp / "compose.json"
    compose_file.write_text(
        json.dumps(session_service(project, str(source[reference])))
    )
    compose = docker_compose(compose_file, f"{run_id}-reference")
    try:
        result = run(
            [*compose, "run", "--rm", "-T", "session", "sh", "-ceu", CHECKS],
            stdin=subprocess.DEVNULL,
        )
    finally:
        run([*compose, "down", "--remove-orphans"])
    assert result.returncode == 0, result.stdout + result.stderr
