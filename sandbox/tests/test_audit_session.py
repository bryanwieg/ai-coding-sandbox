"""The audit builds images explicitly. Its session helper must reuse those
images even when the development overlay requests a build on every run."""

import os
import re

import pytest

from conftest import SANDBOX, docker, run

pytestmark = [pytest.mark.docker, pytest.mark.timeout(300)]

AUDIT = (SANDBOX / "bin" / "audit-sandbox").read_text()
COMPOSE = """services:
  claude:
    image: {image}
    pull_policy: build
    build: {{context: .}}
    network_mode: none
    user: "65534:65534"
    read_only: true
    cap_drop: [ALL]
    security_opt: ["no-new-privileges:true"]
"""


@pytest.fixture
def project(tmp_path, run_id):
    """A Compose project whose only service uses a prebuilt busybox image
    and asks for a build; the build context has no Dockerfile, so any
    unintended rebuild fails at once."""
    name = f"{run_id}-audit"
    busybox = re.search(r"^busybox=(\S+)", AUDIT, re.MULTILINE).group(1)
    if docker("image inspect {image}", image=busybox).returncode != 0:
        assert docker("pull {image}", image=busybox).returncode == 0
    docker("image tag {image} {name}:prebuilt", image=busybox, name=name)
    (tmp_path / ".sandbox").mkdir()
    (tmp_path / ".sandbox" / "env").write_text("")
    (tmp_path / "compose.yaml").write_text(COMPOSE.format(image=f"{name}:prebuilt"))
    env = {
        **os.environ,
        "COMPOSE_FILE": str(tmp_path / "compose.yaml"),
        "COMPOSE_PROJECT_NAME": name,
    }
    env["COMPOSE_PROFILES"] = ""
    yield tmp_path, env
    run(
        [
            "docker",
            "compose",
            "--env-file",
            ".sandbox/env",
            "down",
            "--volumes",
            "--remove-orphans",
        ],
        cwd=tmp_path,
        env=env,
    )
    docker("image rm {name}:prebuilt", name=name)


def test_the_audit_session_reuses_its_prebuilt_image(project):
    folder, env = project
    # The audit's own helper, without the full, network-dependent audit.
    helper = re.search(
        r"^session\(\) \{$.*?^\}$", AUDIT, re.MULTILINE | re.DOTALL
    ).group(0)
    result = run(
        ["sh", "-c", f"{helper}\nsession claude 'echo audit-image-reused'"],
        cwd=folder,
        env=env,
    )
    assert "audit-image-reused" in result.stdout.splitlines(), (
        result.stdout + result.stderr
    )
