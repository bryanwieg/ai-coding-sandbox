"""The session state services and entrypoint, in the agent base image:
sandbox-initialize-state's if-needed ownership, sandbox-migrate-state copying
old state only into empty volumes, and the entrypoint's broker membership and
Docker variables."""

import json
import os
import subprocess

import pytest

from conftest import SANDBOX, docker, docker_args, docker_name, run, wait_until
from lifecycle import Lifecycle, build, wait_status

pytestmark = [pytest.mark.docker, pytest.mark.timeout(300)]

IMAGE = "ai-coding-sandbox-base:test"
USER = f"{os.getuid()}:{os.getgid()}"
STATE = "SANDBOX_STATE_DIR=/state SANDBOX_STATE_OWNER=7777:7777"
DOCKER_VARIABLES = {
    "DOCKER_HOST": "tcp://docker:2376",
    "DOCKER_TLS_VERIFY": "1",
    "DOCKER_CERT_PATH": "/run/docker-certs",
    "SANDBOX_DOCKER_SOCKET": "/var/run/docker.sock",
}


@pytest.fixture(scope="module")
def image():
    result = docker(
        "build --quiet --target base --tag {tag} {context}", tag=IMAGE, context=SANDBOX
    )
    assert result.returncode == 0, result.stderr
    build()
    return IMAGE


@pytest.fixture(scope="module")
def broker(image, label, run_id):
    """A broker whose session an agent holds open."""
    held = Lifecycle(f"{run_id}-state", label)
    held.start()
    held.hold(image)
    return held


@pytest.fixture
def fresh_broker(image, label, run_id, request):
    broker = Lifecycle(f"{run_id}-state-{docker_name(request)}", label)
    broker.start()
    return broker


def as_root(script):
    """Run SCRIPT with the capabilities the Compose services add, on tmpfs
    paths; returns its combined output and status."""
    args = docker_args(
        "run --rm --user 0:0 --read-only --cap-drop ALL --cap-add CHOWN --cap-add FOWNER"
        " --cap-add DAC_OVERRIDE --security-opt no-new-privileges:true --network none"
        " --tmpfs /state --tmpfs /from --tmpfs /to --tmpfs /certs:mode=0755 --tmpfs /cache"
        " --entrypoint sh {image} -c {script}",
        image=IMAGE,
        script=script,
    )
    result = run(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    return result.stdout, result.returncode


def session(label, command, detach=False, **values):
    """Run a claude session whose Docker variables point at a daemon; COMMAND
    and VALUES add to the docker run arguments as docker() takes them."""
    variables = [
        argument
        for name, value in DOCKER_VARIABLES.items()
        for argument in ("-e", f"{name}={value}")
    ]
    return docker(
        "run {mode} --label {label} --user {user} --network none -e SANDBOX_AGENT=claude"
        " -e SANDBOX_SESSION=1 {variables} " + command,
        mode="-d" if detach else "--rm",
        label=label,
        user=USER,
        variables=variables,
        **values,
    )


@pytest.mark.parametrize(
    ("script", "expected"),
    [
        pytest.param(
            f"""touch /state/inner && chown 4321:4321 /state/inner && chown 7777:7777 /state &&
            {STATE} SANDBOX_STATE_CHOWN=if-needed sandbox-initialize-state >/dev/null && stat -c %u /state/inner""",
            "4321",
            id="if-needed skips an owned volume",
        ),
        pytest.param(
            f"""touch /state/inner && chown 4321:4321 /state/inner && chown 0:0 /state &&
            {STATE} SANDBOX_STATE_CHOWN=if-needed sandbox-initialize-state >/dev/null &&
            stat -c %u:%g /state /state/inner""",
            "7777:7777\n7777:7777",
            id="if-needed fixes a root-owned volume",
        ),
        pytest.param(
            f"""touch /state/inner && chown 4321:4321 /state/inner && chown 7777:7777 /state &&
            {STATE} sandbox-initialize-state >/dev/null && stat -c %u /state/inner""",
            "7777",
            id="the default normalizes everything",
        ),
        # Agents mount the daemon's client/ certificate folder, so it must exist
        # before the daemon ever runs, writable by the daemon; existing
        # certificates are kept.
        pytest.param(
            f"""touch /state/inner && chown 7777:7777 /state &&
            {STATE} SANDBOX_STATE_CHOWN=if-needed SANDBOX_DOCKER_CERTS_DIR=/certs sandbox-initialize-state >/dev/null &&
            stat -c %a /certs /certs/client && touch /certs/client/cert.pem &&
            {STATE} SANDBOX_DOCKER_CERTS_DIR=/certs sandbox-initialize-state >/dev/null &&
            test -f /certs/client/cert.pem && echo kept""",
            "1777\n1777\nkept",
            id="client certificate folder",
        ),
        # The cache volume gets the same owner, with the same if-needed rule.
        pytest.param(
            f"""chown 7777:7777 /state && mkdir /cache/go && chown 0:0 /cache /cache/go &&
            {STATE} SANDBOX_STATE_CHOWN=if-needed SANDBOX_OWNED_DIRS=/cache sandbox-initialize-state >/dev/null &&
            stat -c %u:%g /cache /cache/go && chown 4321:4321 /cache/go &&
            {STATE} SANDBOX_STATE_CHOWN=if-needed SANDBOX_OWNED_DIRS=/cache sandbox-initialize-state >/dev/null &&
            stat -c %u /cache/go""",
            "7777:7777\n7777:7777\n4321",
            id="cache volume ownership",
        ),
        pytest.param(
            "mkdir -p /to/codex && SANDBOX_STATE_OWNER=7777:7777 sandbox-migrate-state",
            "No old codex state to migrate.\nMigration finished: 0 volume(s) changed.",
            id="migration handles only the mounted agent",
        ),
    ],
)
def test_state_initialization(image, script, expected):
    output, status = as_root(script)
    assert (output.strip(), status) == (expected, 0)


def test_migration_copies_old_state_with_its_paths_and_modes(image):
    demo = "claude/projects/-workspace-src-demo"
    output, status = as_root(
        f"""mkdir -p /from/{demo} /from/codex /to/claude /to/codex &&
        echo memory > /from/{demo}/MEMORY.md && chmod 600 /from/{demo}/MEMORY.md &&
        chown -R 1000:1000 /from/claude && SANDBOX_STATE_OWNER=7777:7777 sandbox-migrate-state &&
        stat -c "%u:%g %a" /to/{demo}/MEMORY.md && cat /to/{demo}/MEMORY.md"""
    )
    assert status == 0, output
    lines = output.splitlines()
    for line in (
        "Migrated the claude state.",
        "No old codex state to migrate.",
        "7777:7777 600",
        "memory",
    ):
        assert line in lines, output


def test_migration_leaves_a_volume_with_state_unchanged(image):
    output, _ = as_root(
        """mkdir -p /from/claude /to/claude /to/codex && echo old > /from/claude/a && echo new > /to/claude/a &&
        SANDBOX_STATE_OWNER=7777:7777 sandbox-migrate-state && cat /to/claude/a"""
    )
    assert "already has state" in output
    assert output.splitlines()[-1] == "new"


def test_merge_adds_missing_state_without_overwriting(image):
    # A merge adds missing conversations, memory and history, never overwrites
    # a file, keeps the current settings, and names what it leaves out.
    project = "claude/projects/-workspace-a"
    old_history = "".join(
        json.dumps(entry) + "\\n"
        for entry in (
            {"display": "b", "timestamp": 2},
            {"display": "a", "timestamp": 1},
        )
    )
    new_history = "".join(
        json.dumps(entry) + "\\n"
        for entry in (
            {"display": "c", "timestamp": 3},
            {"display": "a", "timestamp": 1},
        )
    )
    output, status = as_root(
        f"""mkdir -p /from/{project}/memory /from/claude/skills/old-skill /to/{project} /to/codex &&
        echo old-session > /from/{project}/s1.jsonl && echo old-memory > /from/{project}/memory/MEMORY.md &&
        echo old-copy > /from/{project}/s2.jsonl && echo current > /to/{project}/s2.jsonl &&
        echo old-settings > /from/claude/settings.json && echo current-settings > /to/claude/settings.json &&
        printf '{old_history}' > /from/claude/history.jsonl && printf '{new_history}' > /to/claude/history.jsonl &&
        chown -R 1000:1000 /from/claude &&
        SANDBOX_STATE_OWNER=7777:7777 SANDBOX_MIGRATE_MODE=merge sandbox-migrate-state &&
        cat /to/{project}/s1.jsonl /to/{project}/memory/MEMORY.md /to/{project}/s2.jsonl /to/claude/settings.json &&
        jq -r .display /to/claude/history.jsonl | tr -d "\\n" && echo &&
        stat -c %u:%g /to/{project}/memory/MEMORY.md"""
    )
    assert status == 0, output
    lines = output.splitlines()
    for line in (
        "projects: added 2 file(s), kept 1 existing.",
        "History: 3 prompt(s).",
        "old-session",
        "old-memory",
        "current",
        "current-settings",
        "abc",
        "7777:7777",
    ):
        assert line in lines, output
    assert "Not merged: skills/ (old-skill" in output
    assert "old-copy" not in lines


def test_an_unreadable_history_leaves_the_current_history(image):
    setup = """mkdir -p /from/claude /to/claude && echo x > /from/claude/a && echo y > /to/claude/a &&
        printf '{"display":"y"}\\n' > /to/claude/history.jsonl"""
    output, _ = as_root(
        f"""{setup} && printf 'not json\\n{{"display":"x"}}\\n' > /from/claude/history.jsonl &&
        SANDBOX_STATE_OWNER=1:1 SANDBOX_MIGRATE_MODE=merge sandbox-migrate-state; cat /to/claude/history.jsonl"""
    )
    assert '{"display":"y"}' in output.splitlines()
    _, status = as_root(
        f"""{setup} && printf 'not json\\n' > /from/claude/history.jsonl &&
        SANDBOX_STATE_OWNER=1:1 SANDBOX_MIGRATE_MODE=merge sandbox-migrate-state"""
    )
    assert status != 0


def test_sessions_without_a_daemon_clear_the_docker_variables(broker, label):
    names = "".join(f"${{{name}+x}}" for name in DOCKER_VARIABLES)
    result = session(
        label,
        "{mount} {image} sh -c {script}",
        mount=broker.mount("agents"),
        image=IMAGE,
        script=f'test -z "{names}"',
    )
    assert result.returncode == 0, result.stderr


def test_sessions_with_a_daemon_keep_the_docker_variables(broker, label):
    script = "".join(
        f'test "${name}" = {value}\n' for name, value in DOCKER_VARIABLES.items()
    )
    result = session(
        label,
        "{mount} --add-host docker:127.0.0.1 {image} sh -eu -c {script}",
        mount=broker.mount("agents"),
        image=IMAGE,
        script=script,
    )
    assert result.returncode == 0, result.stderr


def test_a_session_joins_and_leaves_the_broker_idle(fresh_broker, label):
    # Only this agent joins the fresh broker, so its exit starts the idle window.
    agent = session(
        label,
        "{mount} {image} sleep 4",
        detach=True,
        mount=fresh_broker.mount("agents"),
        image=IMAGE,
    )
    assert agent.returncode == 0, agent.stderr
    assert wait_until(lambda: fresh_broker.field("agents") == "claude", 5, 0.1)
    assert fresh_broker.field("state") == "active"
    assert wait_status(agent.stdout.strip(), 10) == 0
    assert wait_until(lambda: fresh_broker.field("state") == "idle", 1, 0.1), (
        "not idle within a second"
    )


def test_a_detached_process_does_not_keep_the_agent_alive(fresh_broker, label):
    agent = session(
        label,
        "--init {mount} {image} sh -c {script} sh {detached}",
        detach=True,
        mount=fresh_broker.mount("agents"),
        image=IMAGE,
        script='setsid sh -c "$1" & exec sleep 600',
        detached='trap "" TERM; echo $$ > /tmp/detached.pid; exec sleep 601',
    )
    container = agent.stdout.strip()
    started = docker(
        "exec {container} timeout 10 sh -c {script}",
        container=container,
        script='until [ -s /tmp/detached.pid ] && kill -0 "$(cat /tmp/detached.pid)"; do sleep 0.1; done',
    )
    assert started.returncode == 0, "the detached agent process did not start"
    # The entrypoint joins before running the command that wrote the PID.
    assert fresh_broker.field("agents") == "claude"
    drained, status, elapsed = fresh_broker.drain_awaiting(container, 17)
    assert (drained, status) == (True, 143)
    assert elapsed <= 17


def test_a_session_without_a_broker_exits_1_and_names_the_error(label):
    container = session(label, "{image} true", detach=True, image=IMAGE).stdout.strip()
    assert wait_status(container, 15) == 1
    assert (
        "cannot reach the lifecycle broker"
        in docker("logs {container}", container=container).stderr
    )


def test_a_command_runs_outside_a_session_without_a_broker(image):
    result = docker(
        "run --rm --network none -e SANDBOX_AGENT=claude {image} echo x", image=IMAGE
    )
    assert result.stdout == "x\n"


def test_the_session_returns_the_command_status(broker, label):
    result = session(
        label,
        "{mount} {image} sh -c 'exit 7'",
        mount=broker.mount("agents"),
        image=IMAGE,
    )
    assert result.returncode == 7


def test_plugins_write_below_xdg_config_home_with_a_read_only_home(image):
    # Both agents share Claude's state folder for it.
    result = docker(
        "run --rm --network none --read-only --cap-drop ALL --security-opt no-new-privileges:true"
        " --user {user} --tmpfs /tmp:mode=1777 --tmpfs {state} -e SANDBOX_AGENT=claude -e HOME=/home/agent"
        " -e CLAUDE_CONFIG_DIR=/state/claude -e CODEX_HOME=/state/codex {image} sh -ceu {script}",
        user=USER,
        state=f"/state:uid={os.getuid()},gid={os.getgid()}",
        image=IMAGE,
        script="""test "$XDG_CONFIG_HOME" = /state/claude/xdg
        mkdir -p "$XDG_CONFIG_HOME/plugin"
        printf "key,name\\ntest,task\\n" > "$XDG_CONFIG_HOME/plugin/test.csv"
        test -s "$XDG_CONFIG_HOME/plugin/test.csv"
        ! touch "$HOME/xdg-test" 2>/dev/null""",
    )
    assert result.returncode == 0, result.stderr


def test_the_entrypoint_keeps_an_explicit_xdg_config_home(image):
    result = docker(
        "run --rm --network none --read-only --tmpfs /tmp:mode=1777 --user {user} -e SANDBOX_AGENT=claude"
        " -e HOME=/home/agent -e XDG_CONFIG_HOME=/tmp/custom-xdg {image} sh -c {script}",
        user=USER,
        image=IMAGE,
        script='printf "%s" "$XDG_CONFIG_HOME"',
    )
    assert result.stdout == "/tmp/custom-xdg"
