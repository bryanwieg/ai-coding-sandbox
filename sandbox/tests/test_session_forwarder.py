"""The tools image's forwarder against a real session daemon: a single port
and a range reach containers in the daemon from the host, extra TCP slots and
UDP slots do too, idle UDP clients expire without stopping the relay, unset
ports exit cleanly, invalid values and more than 100 ports in all are refused,
and the forwarder exits when its broker drains. Needs a Docker host that can
run the rootless daemon."""

import os
import socket
import time
import urllib.request

import pytest

from conftest import docker, docker_name, target_image, wait_until
from lifecycle import Lifecycle
from lifecycle import build as build_lifecycle
from session_daemon import Daemon
from session_daemon import build as build_daemon

pytestmark = [
    pytest.mark.docker,
    pytest.mark.timeout(600),
]

IMAGE = "ai-coding-sandbox-tools:test"
# What compose.session.yaml's publish entrypoint passes sandbox-lifecycle.
ENTRYPOINT = ["run", "publish", "--", "/usr/local/bin/sandbox-forward"]
BUSYBOX = "busybox:1.37"
BASE = 20000 + os.getpid() % 10000
UDP_BASE = BASE + 10


@pytest.fixture(scope="module")
def setup(label, run_id):
    """The images, a broker an agent holds open, the internal and publish
    networks, and a daemon serving HTTP on BASE to BASE+2 and UDP echo on
    UDP_BASE and UDP_BASE+1."""
    build_daemon()
    target_image("session-tools", IMAGE)
    build_lifecycle()
    broker = Lifecycle(f"{run_id}-forwarder-broker", label)
    broker.start()
    broker.hold(IMAGE)
    internal, publish = f"{run_id}-forwarder-internal", f"{run_id}-forwarder-publish"
    for options in (
        ["--internal", internal],
        ["-o", "com.docker.network.bridge.enable_ip_masquerade=false", publish],
    ):
        created = docker(
            "network create --label {label} {options}", label=label, options=options
        )
        assert created.returncode == 0, created.stderr
    daemon = Daemon(f"{run_id}-forwarder-daemon", label, internal, broker)
    daemon.start(1000, 1000)
    assert wait_until(lambda: daemon.client("info").returncode == 0, 60), (
        "the session daemon did not become ready"
    )
    if docker("image inspect {image}", image=BUSYBOX).returncode != 0:
        assert docker("pull {image}", image=BUSYBOX).returncode == 0
    assert daemon.load(BUSYBOX) and daemon.load(IMAGE)
    for port in (BASE, BASE + 1, BASE + 2):
        served = daemon.client(
            *("run", "-d", "-p", f"{port}:8080", BUSYBOX, "sh", "-c"),
            f"mkdir /w && echo reply-{port} > /w/index.html && httpd -f -p 8080 -h /w",
        )
        assert served.returncode == 0, served.stderr
    # UDP echo services, using the tools image's socat.
    for port in (UDP_BASE, UDP_BASE + 1):
        served = daemon.client(
            *("run", "-d", "-p", f"{port}:9000/udp", "--entrypoint", "socat", IMAGE),
            *("UDP-LISTEN:9000,fork,reuseaddr", f"SYSTEM:echo udp-reply-{port}"),
        )
        assert served.returncode == 0, served.stderr
    return broker, internal, publish


class Forwarder:
    def __init__(self, name):
        self.name = name

    def state(self, field):
        result = docker(
            "inspect -f {format} {name}",
            format=f"{{{{.State.{field}}}}}",
            name=self.name,
        )
        return result.stdout.strip()

    def exit_code(self, seconds=10):
        """The exit code once it stops running within SECONDS, else None."""
        if not wait_until(lambda: self.state("Running") != "true", seconds):
            return None
        return int(self.state("ExitCode"))

    def logs(self):
        result = docker("logs {name}", name=self.name)
        return result.stdout + result.stderr


@pytest.fixture
def forwarders(setup, label, run_id, request):
    """Starts forwarders with the published-port settings; removes them after
    the test."""
    broker, internal, publish = setup
    made = []

    def start(ports, *options, admitted_by=broker):
        """Start a forwarder with SANDBOX_PUBLISH_PORTS=PORTS; OPTIONS are
        extra docker create options."""
        forwarder = Forwarder(f"{run_id}-forwarder-{docker_name(request)}")
        made.append(forwarder)
        created = docker(
            "create --name {name} --label {label} --network {publish} --user 65534:65534"
            " --read-only --cap-drop ALL --security-opt no-new-privileges"
            " -e SANDBOX_PUBLISH_PORTS={ports} {mount} {options}"
            " --entrypoint /usr/local/bin/sandbox-lifecycle {image} {command}",
            name=forwarder.name,
            label=label,
            publish=publish,
            ports=ports,
            mount=admitted_by.mount("services"),
            options=list(options),
            image=IMAGE,
            command=ENTRYPOINT,
        )
        assert created.returncode == 0, created.stderr
        docker(
            "network connect {network} {name}", network=internal, name=forwarder.name
        )
        assert docker("start {name}", name=forwarder.name).returncode == 0
        return forwarder

    yield start
    for forwarder in made:
        docker("rm -f -v {name}", name=forwarder.name)


def fetch(port):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as reply:
            return reply.read().decode().strip()
    except OSError:
        return None


def udp_fetch(port):
    """Send a datagram to 127.0.0.1:PORT and return the reply, or None."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
        udp.settimeout(5)
        udp.sendto(b"ping\n", ("127.0.0.1", port))
        try:
            return udp.recv(512).decode().strip()
        except OSError:
            return None


def publish(ports, protocol=""):
    return ["-p", f"127.0.0.1:{ports}:{ports}{protocol}"]


def test_a_single_port_reaches_its_container(forwarders):
    forwarders(str(BASE), *publish(BASE))
    time.sleep(2)
    assert fetch(BASE) == f"reply-{BASE}"


def test_every_port_of_a_range_reaches_its_container(forwarders):
    ports = f"{BASE + 1}-{BASE + 2}"
    forwarders(ports, *publish(ports))
    time.sleep(2)
    assert [fetch(BASE + 1), fetch(BASE + 2)] == [
        f"reply-{BASE + 1}",
        f"reply-{BASE + 2}",
    ]


def test_extra_tcp_and_udp_slots(forwarders):
    """UDP children expire after 2 idle seconds while the listener keeps
    serving."""
    udp_ports = f"{UDP_BASE}-{UDP_BASE + 1}"
    forwarder = forwarders(
        "",
        *("-e", f"SANDBOX_PUBLISH_PORTS_2={BASE}"),
        *("-e", f"SANDBOX_PUBLISH_UDP_PORTS_3={udp_ports}"),
        *("-e", "SANDBOX_FORWARD_UDP_IDLE=2"),
        *publish(BASE),
        *publish(udp_ports, "/udp"),
    )
    time.sleep(2)
    assert fetch(BASE) == f"reply-{BASE}"
    assert [udp_fetch(UDP_BASE), udp_fetch(UDP_BASE + 1)] == [
        f"udp-reply-{UDP_BASE}",
        f"udp-reply-{UDP_BASE + 1}",
    ]
    time.sleep(5)
    assert forwarder.state("Running") == "true", forwarder.logs()[-2000:]
    assert udp_fetch(UDP_BASE) == f"udp-reply-{UDP_BASE}", forwarder.logs()[-2000:]


def test_unset_ports_exit_cleanly(forwarders):
    assert forwarders("").exit_code() == 0


@pytest.mark.parametrize("value", ["70000", "9-5"])
def test_an_invalid_value_is_refused(forwarders, value):
    assert forwarders(value).exit_code() == 1


def test_more_than_100_ports_across_slots_are_refused(forwarders):
    forwarder = forwarders("30000-30060", "-e", "SANDBOX_PUBLISH_UDP_PORTS=30000-30039")
    assert forwarder.exit_code() == 1
    assert "at most 100 ports" in forwarder.logs()


def test_a_100_port_range_is_accepted(forwarders):
    forwarder = forwarders("30000-30099")
    time.sleep(2)
    assert forwarder.state("Running") == "true", forwarder.logs()[-2000:]


def test_the_forwarder_exits_when_its_broker_drains(forwarders, label, run_id):
    own = Lifecycle(f"{run_id}-forwarder-drain-broker", label)
    own.start()
    ports = f"{BASE + 1}-{BASE + 2}"
    forwarder = forwarders(ports, *publish(ports), admitted_by=own)
    time.sleep(2)
    assert forwarder.state("Running") == "true", "the forwarder exited before the drain"
    drained, status, _ = own.drain_awaiting(forwarder.name, 10)
    assert status == 0, forwarder.logs()[-2000:]
    assert drained
