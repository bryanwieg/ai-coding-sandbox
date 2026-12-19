"""check-sandbox rejects a released lifecycle service that sets the test-only startup window."""

import shutil

from conftest import REPO, SANDBOX, run


def check(root):
    return run([str(root / "bin" / "check-sandbox")])


def test_check_sandbox_rejects_startup_variable_in_released_compose(exec_tmp):
    root = exec_tmp / "sandbox"
    shutil.copytree(SANDBOX, root, ignore=shutil.ignore_patterns(".tmp", "__pycache__"))
    shutil.copy(REPO / "install.sh", exec_tmp / "install.sh")
    assert check(root).returncode == 0

    compose = root / "compose.session.yaml"
    text = compose.read_text()
    anchor = "    restart: on-failure\n"
    start = text.index("\n  lifecycle:\n")
    at = text.index(anchor, start) + len(anchor)
    compose.write_text(
        text[:at] + '    environment: {SANDBOX_LIFECYCLE_STARTUP_SECONDS: "10"}\n' + text[at:]
    )
    assert check(root).returncode != 0
