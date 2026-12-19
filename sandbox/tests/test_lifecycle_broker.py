"""A session group through its broker's restart, recreation and explicit stop,
with real Compose services from compose.session.yaml."""

import pytest

from conftest import docker, wait_until

pytestmark = [pytest.mark.docker, pytest.mark.timeout(300)]


def started(group, script):
    """A session running SCRIPT, once the broker lists its agent."""
    session = group.session(script)
    joined = wait_until(lambda: session.poll() is not None or group.agent_joined(), 120)
    assert joined and session.poll() is None, session.communicate()[0]
    return session


def release(group, session, marker):
    """End a held session through its MARKER; it must exit 0."""
    (group.folder / marker).touch()
    output = session.communicate(timeout=60)[0]
    assert session.returncode == 0, output


def test_a_broker_restart_keeps_the_session(session_group):
    group = session_group()
    session = started(group, group.held("restart-checked"))
    restarted = group.compose("restart", "--no-deps", "lifecycle")
    assert restarted.returncode == 0, restarted.stderr
    # The agent rejoins the restarted broker and its command keeps running.
    assert wait_until(group.agent_joined, 30), group.status()
    assert session.poll() is None, session.communicate()[0]
    release(group, session, "restart-checked")


def test_a_broker_recreation_keeps_the_session_and_its_services(session_group):
    group = session_group()
    session = started(group, group.held("recreation-checked"))
    broker = group.compose("ps", "-q", "lifecycle").stdout.strip()
    agent = group.containers("label=com.docker.compose.service=claude")
    services = group.status()["services"].split()
    assert broker and len(agent) == 1 and services
    recreated = group.compose(
        "up", "-d", "--no-deps", "--force-recreate", "--pull", "never", "lifecycle"
    )
    assert recreated.returncode == 0, recreated.stderr

    def rejoined():
        status = group.status() or {}
        return (
            group.compose("ps", "-q", "lifecycle").stdout.strip() not in ("", broker)
            and status.get("agents") == "claude"
            and set(services) <= set(status.get("services", "").split())
        )

    assert wait_until(rejoined, 30), group.status()
    state = docker(
        "inspect -f {format} {agent}", format="{{.State.Running}}", agent=agent
    )
    assert state.stdout.strip() == "true"
    release(group, session, "recreation-checked")


def test_a_broker_stop_drains_the_session_and_the_services(session_group):
    group = session_group()
    session = started(group, "exec sleep 60")
    stopped = group.compose("exec", "-T", "lifecycle", "sandbox-lifecycle", "stop")
    assert stopped.returncode == 0, stopped.stderr
    drained = wait_until(lambda: session.poll() is not None and not group.running(), 30)
    assert drained, (session.poll(), group.running())
