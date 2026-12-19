"""audit-sandbox builds its images unless --no-build says CI already tagged them."""

import os
import shutil

import pytest

from conftest import SANDBOX, run, write_stub


@pytest.mark.parametrize(("options", "builds"), [([], True), (["--no-build"], False)])
def test_audit_builds_images_only_without_no_build(exec_tmp, options, builds):
    root = exec_tmp / "root"
    (root / "bin").mkdir(parents=True)
    (root / "image").mkdir()
    audit = root / "bin" / "audit-sandbox"
    shutil.copy(SANDBOX / "bin" / "audit-sandbox", audit)
    audit.chmod(0o755)
    write_stub(root / "bin", "check-sandbox", "exit 0")
    write_stub(root / "image", "sandbox-init-config", 'mkdir -p "$SANDBOX_INIT_DIR/.sandbox"')
    (exec_tmp / "stubs").mkdir()
    log = exec_tmp / "docker.log"
    write_stub(exec_tmp / "stubs", "docker", f'echo "[$COMPOSE_FILE] $*" >> {log}')
    run(
        [str(audit), "--no-docker", *options],
        env={"PATH": f"{exec_tmp / 'stubs'}:{os.environ['PATH']}", "HOME": str(exec_tmp)},
    )
    calls = log.read_text().splitlines()
    assert any(" build --quiet " in f" {call} " for call in calls) is builds
    # The host launcher always passes --build, so without builds the sessions
    # must not load the overlay that defines them.
    sessions = [call for call in calls if " run --pull never " in call]
    assert sessions
    assert all(("compose.dev.yaml" in call) is builds for call in sessions)
