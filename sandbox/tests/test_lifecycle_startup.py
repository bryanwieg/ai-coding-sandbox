"""The broker's startup window with real Compose services: a service's join
renews it, and the same broker admits a session after the first window."""

import time

import pytest

from conftest import docker, wait_until

pytestmark = [pytest.mark.docker, pytest.mark.timeout(300)]

# Seconds; the released Compose file never sets it, so sessions keep 120.
WINDOW = 40


def broker_start(group):
    """The broker's container and when it started."""
    container = group.compose("ps", "-a", "-q", "lifecycle").stdout.strip()
    started = docker(
        "inspect -f {format} {container}",
        format="{{.State.StartedAt}}",
        container=container,
    )
    return container, started.stdout.strip()


def remaining(group):
    return int(group.status()["remaining"])


def test_a_service_join_renews_the_startup_window(session_group):
    group = session_group(startup_seconds=WINDOW)
    up = group.compose("up", "-d", "--pull", "never", "lifecycle", "egress-proxy")
    assert up.returncode == 0, up.stderr
    original = broker_start(group)
    joined = wait_until(
        lambda: (group.status() or {}).get("services") == "egress-proxy", 15
    )
    assert joined, group.status()
    early = remaining(group)
    first_window_ends = time.monotonic() + early
    assert WINDOW - 15 <= early <= WINDOW

    # Near the window's end, with room for the proxy to stop and start.
    time.sleep(max(0, first_window_ends - 12 - time.monotonic()))
    before_restart = remaining(group)
    assert before_restart < early
    restarted = group.compose("restart", "--no-deps", "egress-proxy")
    assert restarted.returncode == 0, restarted.stderr

    def renewed():
        status = group.status() or {}
        left = int(status.get("remaining", 0))
        return (
            status.get("services") == "egress-proxy"
            and left >= WINDOW - 10
            and left > before_restart
        )

    assert wait_until(renewed, 10), group.status()

    time.sleep(max(0, first_window_ends + 2 - time.monotonic()))
    assert broker_start(group) == original
    assert group.status()["state"] == "starting"

    session = group.session(group.held("startup-window-admitted"))
    admitted = wait_until(
        lambda: session.poll() is not None or group.agent_joined(), 60
    )
    assert admitted and session.poll() is None, session.communicate()[0]
    (group.folder / "startup-window-admitted").touch()
    output = session.communicate(timeout=60)[0]
    assert session.returncode == 0, output
    assert broker_start(group) == original
