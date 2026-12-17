"""VS Code's Dev Containers attach installs its server under ~/.vscode-server
and its helpers under ~/.vscode-remote-containers; both must land, executable,
in the project's cache volume while the home stays read-only."""

import pytest

from conftest import CACHE, LOCKED, docker, in_container

pytestmark = [pytest.mark.docker, pytest.mark.timeout(120)]


def test_attach_folders_resolve_into_the_cache(agent_image):
    result = in_container(
        agent_image,
        """set -eu
        test "$(id -u)" -ne 0
        test ! -w "$HOME"
        test "$(readlink "$HOME/.vscode-server")" = /cache/vscode/server
        test "$(readlink "$HOME/.vscode-remote-containers")" = /cache/vscode/remote-containers
        /usr/local/libexec/sandbox/init.d/06-vscode
        # Attach creates nested folders through the links and runs the server there.
        mkdir -p "$HOME/.vscode-server/bin/commit" "$HOME/.vscode-remote-containers/dist"
        cp /bin/true "$HOME/.vscode-server/bin/commit/server"
        "$HOME/.vscode-server/bin/commit/server"
        test -x /cache/vscode/server/bin/commit/server
        test -d /cache/vscode/remote-containers/dist
        """,
        CACHE,
    )
    assert result.returncode == 0, result.stderr


def test_runtime_uid_resolves_without_the_entrypoint(agent_image):
    # docker exec, as attach uses, skips the entrypoint and its NSS records.
    result = in_container(
        agent_image,
        """set -eu
        getent passwd 7777 | cut -d: -f1,6
        getent group 7777 | cut -d: -f1
        id -un
        ssh -G example.com </dev/null >/dev/null
        test ! -w /etc/passwd
        """,
        user="7777:7777",
        entrypoint=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["agent:/home/agent", "agent", "agent"]


def test_sessions_keep_one_record_for_the_runtime_uid(agent_image):
    result = docker(
        "run --rm {locked} --user 7777:7777 {image} getent passwd agent",
        locked=LOCKED,
        image=agent_image,
    )
    assert result.returncode == 0, result.stderr
    assert [line.split(":")[2] for line in result.stdout.splitlines()] == ["7777"]
