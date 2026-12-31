"""Interactive bash keeps its history in /tmp with the session's read-only
home, also for the runtime UID the entrypoint supplies; Python's sqlite3
module loads."""

import re
import shlex

import pytest

from conftest import in_container

pytestmark = [pytest.mark.docker, pytest.mark.timeout(120)]


@pytest.mark.parametrize("user", ["1000:1000", "7777:7777"])
def test_bash_history_and_sqlite(agent_image, user):
    result = in_container(
        agent_image,
        """set -eu
        test "$HISTFILE" = /tmp/.bash_history
        bash -c 'set -o history; history -s probe; history -w' </dev/null
        grep -qx probe /tmp/.bash_history
        python3 -c 'import sqlite3'
        """,
        user=user,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("user", ["1000:1000", "7777:7777"])
@pytest.mark.parametrize("mode", ["-c", "-lc"])
def test_agent_clis_in_command_shell(agent_image, user, mode):
    check = """set -eu
    test "$(id -u)" -ne 0
    for tool in claude codex; do
        command -v "$tool"
        "$tool" --version
    done
    python3 -c 'import shutil; assert all(shutil.which(t) for t in ("claude", "codex"))'
    """
    result = in_container(
        agent_image,
        'test "$SHELL" = /bin/bash || exit 1\nexec "$SHELL" '
        + shlex.join([mode, check]),
        user=user,
    )
    assert result.returncode == 0, result.stderr
    claude_path, claude_version, codex_path, codex_version = result.stdout.splitlines()
    assert claude_path == "/usr/local/bin/claude"
    assert re.fullmatch(r"\d+\.\d+\.\d+.* \(Claude Code\)", claude_version)
    assert codex_path == "/usr/local/bin/codex"
    assert re.fullmatch(r"codex-cli \d+\.\d+\.\d+.*", codex_version)
