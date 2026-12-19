"""The host launcher's functions (sandbox, sandbox-status, sandbox-stop) on a
real session group, and the group's own stop after its last session."""

import pytest

from conftest import docker, wait_until

pytestmark = [pytest.mark.docker, pytest.mark.timeout(300)]

# wait is interruptible, so the shell handles TERM while sleep runs.
TERM_RECORDED = (
    'trap "touch host-stop-term; exit 0" TERM; touch host-stop-ready; sleep 60 & wait'
)


def started(group, session, ready):
    """Wait until the broker lists the agent and READY holds."""
    up = wait_until(
        lambda: session.poll() is not None or (group.agent_joined() and ready()), 120
    )
    assert up and session.poll() is None, session.communicate()[0]


def test_sandbox_status_lists_the_session(session_group):
    group = session_group()
    session = group.session(TERM_RECORDED)
    started(group, session, (group.folder / "host-stop-ready").exists)
    status = group.host("sandbox-status")
    assert "agents=claude" in status.stdout.splitlines(), status.stdout + status.stderr


def test_sandbox_stop_ends_the_session_and_removes_the_group(session_group):
    group = session_group()
    session = group.session(TERM_RECORDED)
    started(group, session, (group.folder / "host-stop-ready").exists)
    # A finished one-off that nothing removed is the group's to remove too.
    one_off = group.compose("run", "-d", "--pull", "never", "claude", "true")
    assert one_off.returncode == 0, one_off.stderr
    finished = docker("wait {container}", container=one_off.stdout.strip(), timeout=30)
    assert finished.stdout.strip() == "0", finished.stderr
    stopped = group.host("sandbox-stop", timeout=40)
    assert stopped.returncode == 0, stopped.stderr
    assert group.containers() == []
    assert (group.folder / "host-stop-term").exists(), "the agent missed TERM"
    session.wait(timeout=30)


def test_the_watcher_stops_an_orphaned_launch(session_group):
    group = session_group()
    launcher = group.launch("sandbox", "claude", "sleep", "300")
    client = "label=ai-coding-sandbox.client"
    started(group, launcher, lambda: bool(group.containers(client)))
    orphan = group.containers(client)
    launcher.kill()
    launcher.wait()
    assert wait_until(lambda: not group.containers(client), 30), orphan
    stopped = group.host("sandbox-stop")
    assert stopped.returncode == 0, stopped.stderr
    assert group.running() == []


def test_the_group_stops_after_its_last_session(session_group):
    group = session_group()
    session = group.session(":")
    output = session.communicate(timeout=120)[0]
    assert session.returncode == 0, output
    # The broker's idle window is 2 s; its services then drain and stop.
    assert wait_until(lambda: not group.running(), 60), group.running()
