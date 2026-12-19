"""A disposable session group for Docker tests: a Compose project from
compose.session.yaml plus generated overlays, driven through the host
launcher's functions."""

import json
import os
import re
import shlex
import subprocess
from pathlib import Path

from conftest import AGENT_IMAGE, SANDBOX, docker, run, target_image

LAUNCHER = SANDBOX / "shell" / "sandbox.sh"
STARTUP_VARIABLE = "SANDBOX_LIFECYCLE_STARTUP_SECONDS"
# The services the tests start, with the Dockerfile target and the test tag of
# each; the others sit behind profiles the tests never enable.
SERVICE_TARGETS = {
    "lifecycle": ("session-lifecycle", "ai-coding-sandbox-session-lifecycle:test"),
    "egress-proxy": ("session-proxy", "ai-coding-sandbox-session-proxy:test"),
    "claude": ("agent", AGENT_IMAGE),
    "state-init": ("agent", AGENT_IMAGE),
}
STATE_VOLUMES = ("claude-state", "codex-state")
# Runs the remaining arguments with the launcher's functions loaded.
SOURCED = '. "$1" && shift && "$@"'


class SessionGroup:
    """The Compose project NAME, lower-cased, of the project in FOLDER, with its
    own state volumes; STARTUP_SECONDS, when given, sets the lifecycle broker's
    startup window."""

    def __init__(self, name, folder, startup_seconds=None):
        self.project = re.sub(r"[^a-z0-9_-]+", "-", name.lower()).strip("-_")
        self.folder = Path(folder)
        config = self.folder / ".sandbox"
        init = run(
            [SANDBOX / "image" / "sandbox-init-config"],
            input="\n\n",
            env={
                **os.environ,
                "SANDBOX_INIT_DIR": str(self.folder),
                "HOST_PWD": str(self.folder),
            },
        )
        assert init.returncode == 0, init.stderr
        overlays = {
            "images": {"services": _images()},
            "volumes": {"volumes": self._volumes()},
        }
        if startup_seconds is not None:
            environment = {STARTUP_VARIABLE: str(startup_seconds)}
            overlays["startup"] = {
                "services": {"lifecycle": {"environment": environment}}
            }
        files = [str(SANDBOX / "compose.session.yaml")]
        for overlay, content in overlays.items():
            path = config / f"test-{overlay}.yaml"
            path.write_text(json.dumps(content))
            files.append(str(path))
        self.env = {
            **os.environ,
            "COMPOSE_PATH_SEPARATOR": ",",
            "COMPOSE_FILE": ",".join(files),
            "COMPOSE_PROJECT_NAME": self.project,
            "COMPOSE_PROFILES": "",
        }

    def _volumes(self):
        """Create the group's state volumes; their external overlay entries."""
        volumes = {}
        for volume in STATE_VOLUMES:
            name = f"{self.project}-{volume}"
            created = docker("volume create {name}", name=name)
            assert created.returncode == 0, created.stderr
            volumes[volume] = {"name": name, "external": True}
        return volumes

    def _shell(self, args):
        return ["bash", "-c", SOURCED, "bash", str(LAUNCHER), *args]

    def host(self, *args, timeout=None):
        """Run ARGS, such as `sandbox-stop`, with the launcher's functions; a
        run that outlives TIMEOUT seconds is killed and exits 124."""
        return run(
            self._shell(args),
            cwd=self.folder,
            env=self.env,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
        )

    def launch(self, *args):
        """Start ARGS as host() runs them; output goes to the Popen's stdout."""
        return subprocess.Popen(
            self._shell(args),
            cwd=self.folder,
            env=self.env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )

    def session(self, script):
        """Start a claude session that runs SCRIPT, without a terminal and
        with the images as they are; its output goes to the Popen's stdout."""
        run_session = "docker compose --env-file .sandbox/env run --pull never --rm -T"
        return self.launch(*run_session.split(), "claude", "sh", "-ceu", script)

    def compose(self, *args):
        """Run `docker compose ARGS` for this group."""
        return run(
            ["docker", "compose", "--env-file", ".sandbox/env", *args],
            cwd=self.folder,
            env=self.env,
        )

    def status(self):
        """The broker's status fields, or None when it does not answer."""
        result = self.compose("exec", "-T", "lifecycle", "sandbox-lifecycle", "status")
        if result.returncode != 0:
            return None
        return dict(
            line.split("=", 1) for line in result.stdout.splitlines() if "=" in line
        )

    def agent_joined(self):
        """Whether the broker lists the claude agent."""
        return (self.status() or {}).get("agents") == "claude"

    def running(self, *services):
        """The running containers of SERVICES, or of every service."""
        listed = self.compose(
            "--profile", "*", "ps", "-a", "-q", "--status", "running", *services
        )
        assert listed.returncode == 0, listed.stderr
        return listed.stdout.split()

    def containers(self, *filters):
        """Every container of the project, running or not, matching FILTERS."""
        selectors = [f"label=com.docker.compose.project={self.project}", *filters]
        options = [option for value in selectors for option in ("--filter", value)]
        return docker("ps -aq {options}", options=options).stdout.split()

    def held(self, marker):
        """A session script that exits 0 once MARKER exists in the project."""
        quoted = shlex.quote(marker)
        return (
            f"for _ in $(seq 300); do [ ! -e {quoted} ] || exit 0; sleep 1; done;"
            f' echo "timed out waiting for "{quoted} >&2; exit 1'
        )

    def close(self):
        """Remove the group's containers, networks and state volumes, if any are
        left; sandbox-stop keeps the volumes."""
        selector = f"label=com.docker.compose.project={self.project}"
        listed = docker("ps -aq --filter {selector}", selector=selector)
        if containers := listed.stdout.split():
            docker("rm -f -v {containers}", containers=containers)
        networks = docker("network ls -q --filter {selector}", selector=selector)
        if names := networks.stdout.split():
            docker("network rm {names}", names=names)
        state = [f"{self.project}-{volume}" for volume in STATE_VOLUMES]
        docker("volume rm --force {state}", state=state)


def _images():
    """The images overlay's services: each test image, never pulled or built."""
    return {
        service: {"image": target_image(target, tag), "pull_policy": "never"}
        for service, (target, tag) in SERVICE_TARGETS.items()
    }
