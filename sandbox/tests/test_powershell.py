"""PowerShell in the agent image starts with a read-only home and noexec
/tmp, with no remote host or network."""

import pytest

from conftest import in_container

pytestmark = [pytest.mark.docker, pytest.mark.timeout(300)]


def test_version_matches_the_sdk_package(agent_image):
    # Compared with the package the pinned SDK image supplies, so Dependabot
    # can update the image without a second version pin drifting.
    result = in_container(
        agent_image,
        """set -eu
        ls /usr/share/powershell/.store/powershell.linux.x64/
        pwsh -NoProfile -Command '$PSVersionTable.PSVersion.ToString()'
        """,
    )
    assert result.returncode == 0, result.stderr
    *packages, version = result.stdout.split()
    assert packages == [version]


def test_xdg_state_is_writable_and_scoped_to_its_process(agent_image):
    result = in_container(
        agent_image,
        """set -eu
        parent_xdg_config_home=${XDG_CONFIG_HOME-}
        for launch in 1 2; do
            pwsh -NoProfile -Command '
                foreach ($name in "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_CONFIG_HOME") {
                    $path = [Environment]::GetEnvironmentVariable($name)
                    if (!$path.StartsWith("/tmp/")) { throw "Unexpected ${name}: $path" }
                    [IO.File]::WriteAllText((Join-Path $path "startup-test"), "ok")
                }
            '
        done
        test ! -e "$HOME/.cache"
        test -z "${XDG_CACHE_HOME:-}${XDG_DATA_HOME:-}"
        test "${XDG_CONFIG_HOME-}" = "$parent_xdg_config_home"
        """,
    )
    assert result.returncode == 0, result.stderr
