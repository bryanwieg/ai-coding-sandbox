"""The rootless session daemon: UID and group checks, broker admission and
drain, ephemeral and persistent data, container stop timeouts, the
bind-mountable daemon socket and anonymous-volume cleanup. Needs a Docker
host that can run the rootless daemon."""

import pytest

from conftest import docker, docker_name, write_stub
from lifecycle import Lifecycle, wait_status
from lifecycle import build as build_lifecycle
from session_daemon import IMAGE, Daemon, build

pytestmark = [
    pytest.mark.docker,
    pytest.mark.host_run_pending,
    pytest.mark.timeout(600),
]

# Holds rm after its first deletion, so that even a fast volume is mid-wipe at
# the drain.
SLOW_RM = """set -eu
/bin/rm -f "$2/first"
while [ ! -e /wipe-test/resume ]; do sleep 0.05; done
exec /bin/rm "$@"
"""
NO_DATA = "test ! -e /data/docker"


def dangling_volumes():
    return set(docker("volume ls -q --filter dangling=true").stdout.split())


@pytest.fixture(scope="module")
def dangling_before():
    """The anonymous volumes left over before the module's daemons ran."""
    return dangling_volumes()


@pytest.fixture(scope="module")
def setup(dangling_before, label, run_id):
    """The daemon image, a broker an agent holds open and an internal network."""
    build()
    build_lifecycle()
    broker = Lifecycle(f"{run_id}-daemon-broker", label)
    broker.start()
    broker.hold(IMAGE)
    network = f"{run_id}-daemon-net"
    created = docker(
        "network create --internal --label {label} {network}",
        label=label,
        network=network,
    )
    assert created.returncode == 0, created.stderr
    return broker, network


@pytest.fixture
def daemons(setup, label, run_id, request):
    """Makes daemons on the module's network, by default admitted by its
    broker; removes them after the test."""
    broker, network = setup
    made = []

    def make(admitted_by=broker):
        name = f"{run_id}-daemon-{docker_name(request)}"
        made.append(Daemon(name, label, network, admitted_by))
        return made[-1]

    yield make
    for daemon in made:
        daemon.remove()


@pytest.fixture
def own_broker(label, run_id, request):
    broker = Lifecycle(f"{run_id}-daemon-{docker_name(request)}-broker", label)
    broker.start()
    return broker


def has_no_data(daemon):
    return (
        docker(
            "run --rm -v {data} --entrypoint sh {image} -c {script}",
            data=f"{daemon.name}-data:/data:ro",
            image=IMAGE,
            script=NO_DATA,
        ).returncode
        == 0
    )


@pytest.mark.parametrize("uid", [1000, 65533])
def test_the_rootless_daemon_builds_over_tls(daemons, uid):
    daemon = daemons()
    daemon.start(uid, uid)
    assert daemon.ready(), daemon.logs()[-2000:]
    info = daemon.client("info", "--format", "{{.SecurityOptions}}")
    assert "rootless" in info.stdout, info.stderr
    assert daemon.build("scratch-test")


def test_the_daemon_socket_admits_group_zero_and_nested_mounts(daemons, exec_tmp):
    """Containers that bind-mount /var/run/docker.sock manage this same
    daemon: they list containers, start nested ones, and those bind-mount the
    project at the same path with files owned by the user. Container root owns
    the socket, so the test image's non-root user needs group 0 and is refused
    without it. The test image, loaded into the daemon, supplies the CLI
    offline."""
    project = exec_tmp / "project"
    project.mkdir()
    project.chmod(0o777)
    daemon = daemons()
    daemon.start(1000, 1000, "-v", f"{project}:/workspace")
    assert daemon.ready(), daemon.logs()[-2000:]
    assert daemon.load(IMAGE)
    socket = ["run", "--rm", "-v", "/var/run/docker.sock:/var/run/docker.sock"]
    listed = daemon.client(
        *socket,
        "--group-add",
        "0",
        "--entrypoint",
        "docker",
        IMAGE,
        "ps",
        "--format",
        "{{.Image}}",
    )
    assert IMAGE in listed.stdout.splitlines(), listed.stderr
    assert daemon.client(*socket, "--entrypoint", "docker", IMAGE, "ps").returncode != 0
    nested = daemon.client(
        *socket,
        *("--user", "0:0", "-e", "DOCKER_HOST=unix:///var/run/docker.sock"),
        *("--entrypoint", "docker", IMAGE, "run", "--rm", "--user", "0:0"),
        *("-v", "/workspace:/workspace", "--entrypoint", "sh", IMAGE),
        *("-c", "echo nested-ok > /workspace/nested"),
    )
    assert nested.returncode == 0, nested.stderr
    written = project / "nested"
    assert written.read_text().strip() == "nested-ok"
    assert written.stat().st_uid == 1000


def test_a_uid_other_than_the_gid_runs_with_a_notice(daemons):
    daemon = daemons()
    daemon.start(4242, 4242, "-e", "SANDBOX_GID=20")
    assert daemon.ready(), daemon.logs()[-2000:]
    assert "your group 20 differs" in daemon.logs()


@pytest.mark.parametrize(
    ("uid", "gid", "message"),
    [(4242, 20, "run with group 4242"), (300, 300, "UID 300 is not supported")],
    ids=["group-other-than-uid", "unsupported-uid"],
)
def test_the_daemon_refuses(daemons, uid, gid, message):
    daemon = daemons()
    daemon.start(uid, gid)
    assert daemon.exited(20)
    assert message in daemon.logs()


def test_the_services_socket_refuses_the_daemon(setup, label):
    """Admission is checked before the daemon script starts."""
    broker, _ = setup
    refused = docker(
        "run -d --label {label} --network none --read-only --cap-drop ALL"
        " --security-opt no-new-privileges {mount} {image}",
        label=label,
        mount=broker.mount("services"),
        image=IMAGE,
    )
    assert refused.returncode == 0, refused.stderr
    assert wait_status(refused.stdout.strip(), 5) == 75


def test_a_drain_during_the_startup_wipe_finishes_it(
    daemons, own_broker, exec_tmp, label
):
    wipe = exec_tmp / "startup-wipe"
    wipe.mkdir(mode=0o755)
    exec_tmp.chmod(0o755)
    write_stub(wipe, "rm", SLOW_RM)
    write_stub(
        wipe, "dockerd-entrypoint.sh", "echo daemon-entrypoint-started\nexit 99\n"
    )
    daemon = daemons(admitted_by=own_broker)
    docker(
        "volume create --label {label} {volume}",
        label=label,
        volume=f"{daemon.name}-data",
    )
    filled = docker(
        "run --rm -v {data} --entrypoint sh {image} -ec {script}",
        data=f"{daemon.name}-data:/home/rootless/.local/share/docker",
        image=IMAGE,
        script='mkdir "$XDG_DATA_HOME/docker"\ncd "$XDG_DATA_HOME/docker"\n'
        "touch first\nseq 1 8192 | xargs touch\n",
    )
    assert filled.returncode == 0, filled.stderr
    daemon.start(
        1000,
        1000,
        *("-v", f"{wipe}:/wipe-test:ro"),
        *(
            "-e",
            "PATH=/wipe-test:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        ),
    )
    waiting = docker(
        "exec {name} timeout 10 sh -c {script}",
        name=daemon.name,
        script='while [ -e "$XDG_DATA_HOME/docker/first" ]; do sleep 0.05; done',
    )
    assert waiting.returncode == 0, waiting.stderr
    assert own_broker.broker("stop").returncode == 0
    (wipe / "resume").touch()
    assert wait_status(daemon.name, 30) == 0
    assert "daemon-entrypoint-started" not in daemon.logs().splitlines()
    assert has_no_data(daemon)


def test_an_ephemeral_daemon_is_wiped_at_drain(daemons, own_broker):
    daemon = daemons(admitted_by=own_broker)
    daemon.start(1000, 1000)
    assert daemon.ready(), daemon.logs()[-2000:]
    assert daemon.build("wipe-test")
    drained, status, _ = own_broker.drain_awaiting(daemon.name, 30)
    assert status == 0, "the daemon did not exit 0 within 30 seconds of the drain"
    assert drained
    daemon.remove()
    assert has_no_data(daemon)


def test_an_ephemeral_daemon_gives_containers_two_seconds_to_stop(daemons):
    daemon = daemons()
    daemon.start(1000, 1000)
    assert daemon.ready(), daemon.logs()[-2000:]
    processes = docker("exec {name} ps -o args", name=daemon.name).stdout.splitlines()
    dockerd = [line for line in processes if line.startswith("dockerd ")]
    assert any("--shutdown-timeout=2" in line for line in dockerd), dockerd


def test_an_unknown_data_retention_is_refused(daemons):
    daemon = daemons()
    daemon.start(1000, 1000, "-e", "SANDBOX_DOCKER_DATA=forever")
    assert daemon.exited(20)
    assert "SANDBOX_DOCKER_DATA must be ephemeral or persistent" in daemon.logs()


def test_persistent_data_survives_until_an_ephemeral_start(daemons, own_broker):
    """Persistent data survives a broker drain and a restart, and switching
    back to ephemeral wipes it at the next start."""
    persistent = ("-e", "SANDBOX_DOCKER_DATA=persistent")
    first = daemons(admitted_by=own_broker)
    first.start(1000, 1000, *persistent)
    assert first.ready(), first.logs()[-2000:]
    assert first.build("keep-test")
    assert own_broker.drain()
    assert wait_status(first.name, 5) == 0
    first.remove()
    restarted = daemons()
    restarted.start(1000, 1000, *persistent)
    assert restarted.ready(), restarted.logs()[-2000:]
    assert restarted.client("image", "inspect", "keep-test").returncode == 0
    restarted.remove()
    restarted.start(1000, 1000)
    assert restarted.ready(), restarted.logs()[-2000:]
    assert restarted.client("info").returncode == 0
    assert restarted.client("image", "inspect", "keep-test").returncode != 0


def test_no_anonymous_volumes_are_left_behind(setup, dangling_before, label):
    """Runs last in the module: the daemons above leave no anonymous volume."""
    own = set(docker("volume ls -q --filter label={label}", label=label).stdout.split())
    leaked = dangling_volumes() - dangling_before - own
    assert not leaked
