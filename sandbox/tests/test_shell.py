"""Interactive bash keeps its history in /tmp with the session's read-only
home, also for the runtime UID the entrypoint supplies; Python's sqlite3
module loads."""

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
