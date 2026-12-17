"""The rootless session daemon for image tests: a daemon container with the
session's runtime settings, reachable as "docker" on a network, and a Docker
CLI client of it over TLS."""

import io
import subprocess
import tarfile

from conftest import SANDBOX, docker, docker_args, run, wait_until

IMAGE = "ai-coding-sandbox-session-daemon:test"


def build():
    result = docker(
        "build --quiet --target session-daemon --tag {tag} {context}",
        tag=IMAGE,
        context=SANDBOX,
    )
    assert result.returncode == 0, result.stderr


def build_context():
    """A tar build context of an image holding one marker file."""
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as archive:
        for name, text in (
            ("Dockerfile", b"FROM scratch\nCOPY marker /marker\n"),
            ("marker", b"marker\n"),
        ):
            info = tarfile.TarInfo(name)
            info.size = len(text)
            archive.addfile(info, io.BytesIO(text))
    return data.getvalue()


class Daemon:
    """A session daemon container NAME on NETWORK, admitted by BROKER, with the
    volumes NAME-data and NAME-certs; all labelled LABEL. Daemons on one
    network run one at a time: each takes the alias "docker"."""

    def __init__(self, name, label, network, broker):
        self.name = name
        self.label = label
        self.network = network
        self.broker = broker
        self.uid = None

    def start(self, uid, gid, *options):
        """Start the daemon as UID:GID; OPTIONS are extra docker run options."""
        self.uid = uid
        for volume in (f"{self.name}-data", f"{self.name}-certs"):
            if docker("volume inspect {volume}", volume=volume).returncode != 0:
                docker(
                    "volume create --label {label} {volume}",
                    label=self.label,
                    volume=volume,
                )
        started = docker(
            "run -d --name {name} --hostname docker --label {label} {mount}"
            " --network {network} --network-alias docker --user {user} --read-only"
            " --cap-drop ALL --cap-add SETUID --cap-add SETGID"
            " --security-opt seccomp=unconfined --security-opt systempaths=unconfined"
            " --security-opt label=disable --device /dev/net/tun --tmpfs {run}"
            " --tmpfs /tmp:mode=1777 --tmpfs /var/lib/docker -v {data} -v {certs}"
            " -e XDG_RUNTIME_DIR=/run/user/{uid} {options} {image}",
            name=self.name,
            label=self.label,
            mount=self.broker.mount("daemon"),
            network=self.network,
            user=f"{uid}:{gid}",
            run=f"/run:uid={uid},gid={gid},mode=0755",
            data=f"{self.name}-data:/home/rootless/.local/share/docker",
            certs=f"{self.name}-certs:/certs",
            uid=uid,
            options=list(options),
            image=IMAGE,
        )
        assert started.returncode == 0, started.stderr

    def ready(self, seconds=60):
        """Whether the daemon answers on its socket and has written the client
        key within SECONDS."""
        socket = f"unix:///run/user/{self.uid}/docker.sock"
        script = f"docker --host {socket} info >/dev/null 2>&1 && test -s /certs/client/key.pem"
        return wait_until(
            lambda: (
                docker(
                    "exec {name} sh -c {script}", name=self.name, script=script
                ).returncode
                == 0
            ),
            seconds,
        )

    def exited(self, seconds):
        """Whether the daemon stops running within SECONDS."""
        return wait_until(lambda: self.state("Running") != "true", seconds)

    def state(self, field):
        result = docker(
            "inspect -f {format} {name}",
            format=f"{{{{.State.{field}}}}}",
            name=self.name,
        )
        return result.stdout.strip()

    def logs(self):
        result = docker("logs {name}", name=self.name)
        return result.stdout + result.stderr

    def remove(self):
        docker("rm -f {name}", name=self.name)

    def client_args(self, *args):
        """The arguments that run the Docker CLI with ARGS as a TLS client."""
        return docker_args(
            "run --rm -i --label {label} --network {network} --user {user} -v {certs}"
            " -e DOCKER_HOST=tcp://docker:2376 -e DOCKER_TLS_VERIFY=1"
            " -e DOCKER_CERT_PATH=/certs/client -e DOCKER_CONFIG=/tmp/docker"
            " --entrypoint docker {image} {args}",
            label=self.label,
            network=self.network,
            user=f"{self.uid}:{self.uid}",
            certs=f"{self.name}-certs:/certs:ro",
            image=IMAGE,
            args=list(args),
        )

    def client(self, *args):
        return run(self.client_args(*args), stdin=subprocess.DEVNULL)

    def build(self, tag):
        """Build the marker image as TAG in the daemon; true when it did."""
        result = run(
            self.client_args("build", "--quiet", "--tag", tag, "-"),
            input=build_context(),
            text=False,
        )
        return result.returncode == 0

    def load(self, image):
        """Copy IMAGE from the host daemon into this one; true when it did."""
        save_args = docker_args("save {image}", image=image)
        with subprocess.Popen(save_args, stdout=subprocess.PIPE) as save:
            loaded = run(self.client_args("load", "-q"), stdin=save.stdout)
        return save.returncode == 0 and loaded.returncode == 0
