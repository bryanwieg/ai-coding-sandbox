"""The session's lifecycle broker for image tests: a broker container, its
volume, and an agent container that holds the session open."""

import threading
import time

from conftest import SANDBOX, docker, wait_until

IMAGE = "ai-coding-sandbox-session-lifecycle:test"
BROKER = "/usr/local/bin/sandbox-lifecycle"


def build():
    result = docker(
        "build --quiet --target session-lifecycle --tag {tag} {context}",
        tag=IMAGE,
        context=SANDBOX,
    )
    assert result.returncode == 0, result.stderr


class Lifecycle:
    """A broker container NAME with the volume NAME-lifecycle, both labelled
    LABEL for the run's cleanup."""

    def __init__(self, name, label):
        self.name = name
        self.label = label

    def start(self):
        volume = f"{self.name}-lifecycle"
        assert (
            docker(
                "volume create --label {label} {volume}",
                label=self.label,
                volume=volume,
            ).returncode
            == 0
        )
        started = docker(
            "run -d --name {name} --label {label} --network none --read-only --cap-drop ALL"
            " --security-opt no-new-privileges --user 13:13 --tmpfs /tmp:uid=13,gid=13,mode=0700"
            " -v {volume}:/run/sandbox-lifecycle {image}",
            name=self.name,
            label=self.label,
            volume=volume,
            image=IMAGE,
        )
        assert started.returncode == 0, started.stderr
        assert wait_until(lambda: self.broker("ready").returncode == 0, 10), (
            f"broker {self.name} is not ready"
        )

    def broker(self, command):
        return docker(
            "exec {name} {broker} {command}",
            name=self.name,
            broker=BROKER,
            command=command,
        )

    def mount(self, subpath):
        """The docker run arguments that mount SUBPATH of the broker volume."""
        source = f"src={self.name}-lifecycle,dst=/run/sandbox-lifecycle,readonly,volume-subpath={subpath}"
        return ["--mount", f"type=volume,{source}"]

    def status(self):
        """The broker's status fields, or None when it does not answer."""
        result = self.broker("status")
        if result.returncode != 0:
            return None
        return dict(
            line.split("=", 1) for line in result.stdout.splitlines() if "=" in line
        )

    def field(self, key):
        return (self.status() or {}).get(key)

    def hold(self, image):
        """Start an agent container that keeps the session active."""
        held = docker(
            "run -d --name {name}-hold --label {label} --network none --read-only --user 1000:1000"
            " {mount} --entrypoint {broker} {image} run claude -- sleep 86400",
            name=self.name,
            label=self.label,
            mount=self.mount("agents"),
            broker=BROKER,
            image=image,
        )
        assert held.returncode == 0, held.stderr
        assert wait_until(lambda: self.field("state") == "active", 5), self.status()

    def release(self):
        docker("rm -f {name}-hold", name=self.name)

    def drain(self):
        """Stop the broker and wait for it to exit; true when it did."""
        if self.broker("stop").returncode != 0:
            return False
        return docker("wait {name}", name=self.name, timeout=30).returncode == 0

    def drain_awaiting(self, container, seconds):
        """Drain the broker while waiting up to SECONDS for CONTAINER to exit.
        Returns whether the drain succeeded, the container's exit status (None
        when it did not exit in time) and the seconds it took to exit."""
        drained = []
        drain = threading.Thread(target=lambda: drained.append(self.drain()))
        began = time.monotonic()
        drain.start()
        status = wait_status(container, seconds)
        elapsed = time.monotonic() - began
        drain.join()
        return drained[0], status, elapsed


def wait_status(container, seconds):
    """CONTAINER's exit status once it exits within SECONDS, else None."""
    result = docker("wait {container}", container=container, timeout=seconds)
    return int(result.stdout) if result.returncode == 0 else None
