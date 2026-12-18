"""The tools image's SSH agent sidecar with throwaway keys: unlock refuses keys
with loose permissions and loads keys with or without a passphrase; a client
with only the socket can use the keys. The sidecar serves through key expiry and
stops with its broker. Needs ssh-keygen on the host."""

import os
import shutil
import time

import pytest

from conftest import docker, docker_name, run, target_image
from lifecycle import Lifecycle, build

pytestmark = [
    pytest.mark.docker,
    pytest.mark.timeout(300),
]

IMAGE = "ai-coding-sandbox-tools:test"
# What compose.session.yaml's ssh-agent entrypoint passes sandbox-lifecycle.
ENTRYPOINT = ["run", "ssh-agent", "--", "/usr/local/bin/sandbox-ssh-agent"]
USER = f"{os.getuid()}:{os.getgid()}"
PASSPHRASE = "test-passphrase"
HARDENED = "--network none --user {user} --read-only --cap-drop ALL --security-opt no-new-privileges"


@pytest.fixture(scope="module")
def image():
    if not shutil.which("ssh-keygen"):
        pytest.skip("needs ssh-keygen on the host")
    target_image("session-tools", IMAGE)
    build()
    return IMAGE


@pytest.fixture(scope="module")
def broker(image, label, run_id):
    """A broker whose session an agent holds open."""
    held = Lifecycle(f"{run_id}-ssh-broker", label)
    held.start()
    held.hold(image)
    return held


class Agent:
    """An ssh-agent sidecar with the ssh profile's settings, its keys in
    FOLDER/keys and a scripted passphrase in FOLDER/askpass."""

    def __init__(self, name, label, folder):
        self.name = name
        self.label = label
        self.keys = folder / "keys"
        self.askpass = folder / "askpass"
        self.keys.mkdir(mode=0o700)
        for comment, passphrase in (
            ("protected", PASSPHRASE),
            ("free", ""),
            ("loose", PASSPHRASE),
        ):
            made = run(
                ["ssh-keygen", "-q", "-t", "ed25519", "-N", passphrase, "-C", comment]
                + ["-f", str(self.keys / comment)]
            )
            assert made.returncode == 0, made.stderr
        (self.keys / "loose").chmod(0o644)
        corrupt = self.keys / "corrupt"
        corrupt.write_text(
            "-----BEGIN OPENSSH PRIVATE KEY-----\nnot-a-key\n"
            "-----END OPENSSH PRIVATE KEY-----\n"
        )
        corrupt.chmod(0o600)
        self.askpass.mkdir()
        script = self.askpass / "pass"
        script.write_text(f"#!/bin/sh\necho {PASSPHRASE}\n")
        script.chmod(0o755)

    def start(self, broker):
        socket = f"{self.name}-socket"
        assert (
            docker(
                "volume create --label {label} {socket}",
                label=self.label,
                socket=socket,
            ).returncode
            == 0
        )
        started = docker(
            "run -d --name {name} --label {label} "
            + HARDENED
            + " -v {keys} -v {socket}"
            " {mount} --entrypoint /usr/local/bin/sandbox-lifecycle {image} {command}",
            name=self.name,
            label=self.label,
            user=USER,
            keys=f"{self.keys}:/keys:ro",
            socket=f"{socket}:/run/ssh-agent",
            mount=broker.mount("services"),
            image=IMAGE,
            command=ENTRYPOINT,
        )
        assert started.returncode == 0, started.stderr

    def unlock(self, *options, if_needed=False):
        """Run sandbox-ssh-unlock with the scripted passphrase; OPTIONS are
        extra docker run options."""
        return docker(
            "run --rm --label {label} "
            + HARDENED
            + " -v {keys} -v {socket} -v {askpass}"
            " -e SSH_ASKPASS=/askpass/pass -e SSH_ASKPASS_REQUIRE=force {options}"
            " --entrypoint sandbox-ssh-unlock {image} {mode}",
            label=self.label,
            user=USER,
            keys=f"{self.keys}:/keys:ro",
            socket=f"{self.name}-socket:/run/ssh-agent:ro",
            askpass=f"{self.askpass}:/askpass:ro",
            options=list(options),
            image=IMAGE,
            mode=["--if-needed"] if if_needed else [],
            input="",
        )

    def client(self, script):
        """Run SCRIPT as an agent-side client that has only the socket."""
        return docker(
            "run --rm --label {label} --network none --user {user} -v {socket}"
            " -e SSH_AUTH_SOCK=/run/ssh-agent/agent.sock --entrypoint sh {image} -c {script}",
            label=self.label,
            user=USER,
            socket=f"{self.name}-socket:/run/ssh-agent:ro",
            image=IMAGE,
            script=script,
        )


@pytest.fixture
def agent(image, label, run_id, request, exec_tmp):
    exec_tmp.chmod(0o755)
    return Agent(f"{run_id}-ssh-{docker_name(request)}", label, exec_tmp)


def output_of(result):
    return (result.stdout + result.stderr).strip()


def test_unlock_loads_the_good_keys_once(agent, broker):
    agent.start(broker)
    first = agent.unlock(if_needed=True)
    assert first.returncode == 0, output_of(first)
    assert "Refusing loose: readable by group or others" in output_of(first)
    again = agent.unlock(if_needed=True)
    assert again.returncode == 0, output_of(again)
    assert output_of(again) == "SSH keys are already unlocked."
    listed = output_of(agent.client("ssh-add -l"))
    assert " protected " in listed and " free " in listed, listed
    assert " loose " not in listed and " corrupt " not in listed, listed


def test_keys_expire_while_the_sidecar_serves(agent, broker):
    agent.start(broker)
    unlocked = agent.unlock("-e", "SANDBOX_SSH_KEY_LIFETIME=3s")
    assert unlocked.returncode == 0, output_of(unlocked)
    time.sleep(5)
    empty = agent.client('ssh-add -l; test "$?" -eq 1')
    assert empty.returncode == 0, output_of(empty)
    running = docker(
        "inspect -f {format} {name}", format="{{.State.Running}}", name=agent.name
    )
    assert running.stdout.strip() == "true"


def test_the_sidecar_drains_with_its_broker(agent, label, run_id):
    own = Lifecycle(f"{run_id}-ssh-drain-broker", label)
    own.start()
    agent.start(own)
    ready = docker(
        "exec {name} timeout 10 sh -c {script}",
        name=agent.name,
        script="until test -S /run/ssh-agent/agent.sock; do sleep 0.1; done",
    )
    assert ready.returncode == 0, output_of(ready)
    drained, status, _ = own.drain_awaiting(agent.name, 10)
    assert status == 0
    assert agent.client("test ! -e /run/ssh-agent/agent.sock").returncode == 0
    assert drained


def test_unlock_fails_without_a_loadable_key(agent, broker):
    agent.start(broker)
    for key in agent.keys.iterdir():
        key.unlink()
    assert agent.unlock().returncode != 0
