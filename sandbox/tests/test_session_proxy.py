"""The session-proxy image on an internal network, with a fake upstream
instead of the Internet: base names are allowed and others denied; project
additions apply only once approved for that project folder; comment edits keep
the approval and new names lose it; hosts pins route to their address; https,
http and ssh entries allow only their own port and method; an approved
unrestricted policy allows every destination; invalid policies fall back to
the base policy; the proxy records the project policy hash it applied, reloads
an approved change in place keeping its connections, and stops with the
session group, even with an open CONNECT tunnel."""

import time

import pytest

from conftest import SANDBOX, docker, docker_name, wait_until
from lifecycle import Lifecycle, build, wait_status

pytestmark = [pytest.mark.docker, pytest.mark.timeout(600)]

IMAGE = "ai-coding-sandbox-session-proxy:test"
BUSYBOX = "busybox:1.37"
FOLDER = "/projects/demo"
ALLOWED = "allowed"  # any status but 403
DETACHED_STARTED = (
    "until [ -s /tmp/detached.pid ] && pid=$(cat /tmp/detached.pid) &&"
    ' kill -0 "$pid" && pgrep -fx "sleep 600" | grep -Fxq "$pid"; do sleep 0.1; done'
)
FAKE = "https:\n  - fake.example\nhosts:\n  fake.example: {upstream}\n"


@pytest.fixture(scope="module")
def network(label, run_id):
    """The proxy image, the lifecycle broker an agent holds, an internal
    network and a fake upstream on it serving pinned-ok on every tested port."""
    result = docker(
        "build --quiet --target session-proxy --tag {tag} {context}",
        tag=IMAGE,
        context=SANDBOX,
    )
    assert result.returncode == 0, result.stderr
    build()
    broker = Lifecycle(f"{run_id}-proxy-broker", label)
    broker.start()
    broker.hold(IMAGE)
    name = f"{run_id}-proxy-net"
    assert (
        docker(
            "network create --internal --label {label} {name}", label=label, name=name
        ).returncode
        == 0
    )
    servers = " && ".join(
        f"httpd -p {port} -h /w" for port in (22, 2222, 2223, 80, 8443, 8888)
    )
    upstream = docker(
        "run -d --label {label} --network {name} {busybox} sh -c {script}",
        label=label,
        name=name,
        busybox=BUSYBOX,
        script=f"mkdir /w && echo pinned-ok > /w/index.html && {servers} && httpd -f -p 443 -h /w",
    )
    assert upstream.returncode == 0, upstream.stderr
    address = docker(
        "inspect -f {format} {container}",
        format=f'{{{{(index .NetworkSettings.Networks "{name}").IPAddress}}}}',
        container=upstream.stdout.strip(),
    )
    return {
        "name": name,
        "upstream": address.stdout.strip(),
        "broker": broker,
        "label": label,
        "run_id": run_id,
    }


class Proxy:
    """The proxy for one test, with its own project policy file and trust
    volume, created empty like the real one."""

    def __init__(self, network, folder):
        self.network = network["name"]
        self.upstream = network["upstream"]
        self.broker = network["broker"]
        self.label = network["label"]
        self.name = f"{network['run_id']}-proxy"
        self.trust_volume = f"{network['run_id']}-trust-{folder.name}"
        self.policy = folder / "egress-policy.yaml"
        self.policy.write_text("")
        created = docker(
            "volume create --label {label} {name}",
            label=self.label,
            name=self.trust_volume,
        )
        assert created.returncode == 0, created.stderr

    def write(self, text):
        """Replace the policy, keeping the file the proxy mounts; {upstream}
        stands for the fake upstream's address."""
        self.policy.write_text(text.format(upstream=self.upstream))

    def append(self, text):
        with self.policy.open("a") as policy:
            policy.write(text)

    def start(self, folder=FOLDER, broker=None):
        """(Re)start the proxy for project FOLDER and wait for squid."""
        docker("rm -f -v {name}", name=self.name)
        started = docker(
            "run -d --name {name} --label {label} --network {network} --network-alias egress-proxy"
            " --user 13:13 --read-only --cap-drop ALL --security-opt no-new-privileges"
            " --tmpfs /run --tmpfs /tmp:mode=1777 {mount}"
            " --tmpfs /var/log/squid:uid=13,gid=13,mode=0755 --tmpfs /var/spool/squid:uid=13,gid=13,mode=0755"
            " -v {policy}:/etc/squid/project-policy.yaml:ro -v {trust}:/trust:ro -e HOST_PWD={folder} {image}",
            name=self.name,
            label=self.label,
            network=self.network,
            mount=(broker or self.broker).mount("services"),
            policy=self.policy,
            trust=self.trust_volume,
            folder=folder,
            image=IMAGE,
        )
        assert started.returncode == 0, started.stderr
        squid = 'test -r /tmp/squid.pid && kill -0 "$(cat /tmp/squid.pid)"'
        running = lambda: self.exec("sh -c {script}", script=squid).returncode == 0
        assert wait_until(running, 30), self.logs()[-2000:]

    def exec(self, command, **values):
        return docker("exec {name} " + command, name=self.name, **values)

    def logs(self):
        result = docker("logs {name}", name=self.name)
        return result.stdout + result.stderr

    def trust(self, answer, *args, folder=FOLDER):
        """Run the trust command for FOLDER with ANSWER on its input."""
        result = docker(
            "run --rm -i --label {label} --network none --user 0:0 --read-only --cap-drop ALL"
            " --security-opt no-new-privileges -v {policy}:/etc/squid/project-policy.yaml:ro"
            " -v {trust}:/trust -e HOST_PWD={folder} --entrypoint sandbox-trust {image} {args}",
            input=f"{answer}\n",
            label=self.label,
            policy=self.policy,
            trust=self.trust_volume,
            folder=folder,
            image=IMAGE,
            args=list(args),
        )
        return result.returncode, result.stdout + result.stderr

    def approve(self):
        status, output = self.trust("", "--yes")
        assert status == 0 and "Approved." in output, output

    def client(self, script, detach=False):
        """Run SCRIPT in a busybox client on the network; returns its output
        (with DETACH, its container)."""
        return docker(
            "run {mode} --label {label} --network {network} {busybox} sh -c {script}",
            mode="-d" if detach else "--rm",
            label=self.label,
            network=self.network,
            busybox=BUSYBOX,
            script=script,
        ).stdout.strip()

    def status(self, host, port=443):
        """The proxy's status code for CONNECT to HOST:PORT, or None."""
        request = f"CONNECT {host}:{port} HTTP/1.1\\r\\nHost: {host}:{port}\\r\\n\\r\\n"
        return status_code(
            self.client(f"printf '{request}' | nc -w 5 egress-proxy 3128 | head -n 1")
        )

    def http_status(self, host, port=80):
        """The proxy's status code for a plain HTTP GET of http://HOST:PORT/."""
        request = f"GET http://{host}:{port}/ HTTP/1.0\\r\\n\\r\\n"
        return status_code(
            self.client(
                f"(printf '{request}'; sleep 2) | nc -w 5 egress-proxy 3128 | head -n 1"
            )
        )

    def tunnel(self, host):
        """The last line of / fetched from HOST through a CONNECT tunnel."""
        connect = f"CONNECT {host}:443 HTTP/1.1\\r\\nHost: {host}:443\\r\\n\\r\\n"
        script = f"(printf '{connect}'; sleep 1; printf 'GET / HTTP/1.0\\r\\n\\r\\n'; sleep 2) | nc egress-proxy 3128"
        lines = self.client(script).splitlines()
        return lines[-1] if lines else None

    def applied(self):
        return self.exec("cat /tmp/applied-policy").stdout.strip()

    def inspect(self, container, field):
        return docker(
            "inspect -f {format} {container}",
            format=f"{{{{.State.{field}}}}}",
            container=container,
        ).stdout

    def mismatches(self, checks):
        """The (description, actual) of each (description, expected, method,
        host, port) check whose status differs; ALLOWED is any but 403."""
        wrong = []
        for description, expected, method, host, port in checks:
            actual = method(host, port)
            if actual != expected and not (
                expected == ALLOWED and actual not in (None, "403")
            ):
                wrong.append((description, actual))
        return wrong


def status_code(line):
    fields = line.replace("\r", "").split()
    return fields[1] if len(fields) > 1 else None


@pytest.fixture
def proxy(network, exec_tmp):
    return Proxy(network, exec_tmp)


def test_the_base_policy(proxy):
    proxy.start()
    s = proxy.status
    assert not proxy.mismatches(
        [
            ("a base name is allowed", ALLOWED, s, "api.anthropic.com", 443),
            ("a base domain is allowed", ALLOWED, s, "anthropic.com", 443),
            (
                "subdomains of a base domain are allowed",
                ALLOWED,
                s,
                "docs.anthropic.com",
                443,
            ),
            (
                "lookalikes of a base domain are denied",
                "403",
                s,
                "anthropic.com.example.org",
                443,
            ),
            ("only the Go module hosts of golang.org", "403", s, "golang.org", 443),
            ("only GitHub's bucket of S3", "403", s, "other.s3.amazonaws.com", 443),
            ("only the listed Ubuntu hosts", "403", s, "ubuntu.com", 443),
            ("only the PyPI index host of pypi.org", "403", s, "upload.pypi.org", 443),
            (
                "only the storage host of googleapis.com",
                "403",
                s,
                "www.googleapis.com",
                443,
            ),
            (
                "only the Marketplace host of visualstudio.com",
                "403",
                s,
                "visualstudio.com",
                443,
            ),
            (
                "arbitrary Read the Docs subdomains are denied",
                "403",
                s,
                "example.readthedocs.io",
                443,
            ),
            ("SSH to gitlab.com is in the base policy", ALLOWED, s, "gitlab.com", 22),
            ("base SSH names do not cover subdomains", "403", s, "docs.gitlab.com", 22),
            ("a name outside the policy is denied", "403", s, "example.org", 443),
        ]
    )
    assert proxy.applied() == "", "the proxy applied the base policy only"


def test_an_addition_applies_once_approved(proxy):
    proxy.write(FAKE)
    proxy.start()
    assert proxy.status("fake.example") == "403", (
        "an unapproved addition is not applied"
    )
    assert "Not approved" in proxy.trust("n")[1]
    proxy.start()
    assert proxy.status("fake.example") == "403", (
        "declining leaves the addition unapproved"
    )
    assert "Approved." in proxy.trust("y")[1]
    proxy.start()
    # The approved addition applies and its hosts pin routes to the address.
    assert proxy.tunnel("fake.example") == "pinned-ok"
    policy_hash = proxy.exec("sandbox-policy hash /etc/squid/project-policy.yaml")
    assert proxy.applied() == policy_hash.stdout.strip() != ""


def test_approval_is_tied_to_the_project_folder(proxy):
    proxy.write(FAKE)
    proxy.approve()
    proxy.start("/projects/other")
    assert proxy.status("fake.example") == "403"


def test_a_comment_edit_keeps_the_approval(proxy):
    proxy.write(FAKE)
    proxy.approve()
    proxy.append("# a comment\n")
    proxy.start()
    assert proxy.status("fake.example") == "200"
    assert "already approved" in proxy.trust("y")[1]


def test_a_new_name_withdraws_the_approval(proxy):
    proxy.write(FAKE)
    proxy.approve()
    proxy.append("ssh:\n  - new.example\n")
    proxy.start()
    assert proxy.status("fake.example") == "403"
    # The trust command shows what changed since the last approval.
    assert "+ ssh new.example" in proxy.trust("n")[1]


def test_an_invalid_policy_falls_back_to_the_base_policy(proxy):
    proxy.write(FAKE)
    proxy.approve()
    proxy.append("bogus line\n")
    proxy.start()
    assert "invalid; using the base policy only" in proxy.logs()
    assert proxy.status("fake.example") == "403"
    assert proxy.status("api.anthropic.com") not in (None, "403")
    assert "Fix the project egress policy" in proxy.trust("y")[1]
    assert proxy.trust("", "--yes")[0] != 0, (
        "automatic approval accepted an invalid policy"
    )


def test_ssh_entries_allow_only_their_ports(proxy):
    proxy.write(
        "ssh:\n  - standard.example\n  - custom.example:2222\n  - other.example:2223\n  - {upstream}:2222\n"
        "hosts:\n  standard.example: {upstream}\n  custom.example: {upstream}\n"
        "  other.example: {upstream}\n  unlisted.example: {upstream}\n"
    )
    proxy.approve()
    proxy.start()
    s = proxy.status
    assert not proxy.mismatches(
        [
            ("a bare SSH name allows port 22", "200", s, "standard.example", 22),
            (
                "an approved custom SSH port is allowed",
                "200",
                s,
                "custom.example",
                2222,
            ),
            (
                "an IPv4 SSH endpoint allows its approved port",
                "200",
                s,
                proxy.upstream,
                2222,
            ),
            (
                "a custom SSH entry does not allow port 22",
                "403",
                s,
                "custom.example",
                22,
            ),
            (
                "SSH hosts do not inherit each other's ports",
                "403",
                s,
                "custom.example",
                2223,
            ),
            (
                "an unlisted host cannot use an approved SSH port",
                "403",
                s,
                "unlisted.example",
                2222,
            ),
            ("SSH approval does not grant HTTPS", "403", s, "custom.example", 443),
        ]
    )
    proxy.write(
        proxy.policy.read_text().replace("custom.example:2222", "custom.example:2223")
    )
    proxy.start()
    assert proxy.status("custom.example", 2223) == "403", (
        "changing an SSH port withdraws approval"
    )


def test_web_entries_allow_only_their_ports_and_methods(proxy):
    proxy.write(
        "https:\n  - tls.example:8443\nhttp:\n  - plain.example\n  - alt.example:8888\n"
        "hosts:\n  tls.example: {upstream}\n  plain.example: {upstream}\n  alt.example: {upstream}\n"
    )
    proxy.approve()
    proxy.start()
    s, h = proxy.status, proxy.http_status
    assert not proxy.mismatches(
        [
            (
                "an https entry allows CONNECT to its custom port",
                "200",
                s,
                "tls.example",
                8443,
            ),
            (
                "a bare http name allows plain HTTP on port 80",
                "200",
                h,
                "plain.example",
                80,
            ),
            (
                "an http entry allows plain HTTP on its custom port",
                "200",
                h,
                "alt.example",
                8888,
            ),
            ("http approval does not grant CONNECT", "403", s, "alt.example", 8888),
            ("https approval does not grant plain HTTP", "403", h, "tls.example", 8443),
            (
                "base https names do not allow plain HTTP",
                "403",
                h,
                "api.anthropic.com",
                80,
            ),
        ]
    )
    proxy.write("http_8888:\n  - alt.example\n")
    proxy.start()
    assert proxy.http_status("alt.example", 8888) == "403", (
        "a retired http_8888 entry is not applied"
    )


def test_an_approved_unrestricted_policy_allows_every_destination(proxy):
    proxy.write("unrestricted: true\nhosts:\n  anything.example: {upstream}\n")
    proxy.start()
    assert proxy.status("anything.example", 2223) == "403", (
        "unapproved, it allows nothing extra"
    )
    assert "WARNING: this policy is unrestricted" in proxy.trust("n")[1]
    proxy.approve()
    proxy.start()
    assert proxy.status("anything.example", 2223) == "200"
    assert proxy.http_status("anything.example", 8443) == "200"


def test_a_policy_that_adds_nothing_needs_no_approval(proxy):
    proxy.write("# only comments\n")
    assert "adds nothing" in proxy.trust("y")[1]


def test_a_reload_applies_the_policy_in_place(proxy):
    # A running proxy rereads the approved policy in place, keeping its
    # process and open connections; an unapproved change reloads to the base
    # policy.
    proxy.write(FAKE)
    proxy.approve()
    proxy.start()
    started = proxy.inspect(proxy.name, "StartedAt")
    before = proxy.applied()
    held = proxy.client("sleep 600 | nc egress-proxy 3128", detach=True)
    time.sleep(2)
    proxy.write(
        FAKE.replace("hosts:", "  - reload.example\nhosts:")
        + "  reload.example: {upstream}\n"
    )
    proxy.approve()
    assert proxy.exec("sandbox-proxy-config --reload").returncode == 0
    time.sleep(1)
    assert proxy.tunnel("reload.example") == "pinned-ok", (
        "the newly approved entry and its pin apply"
    )
    assert proxy.applied() not in ("", before), (
        "the reload records the newly applied policy"
    )
    assert proxy.inspect(proxy.name, "StartedAt") == started
    assert proxy.inspect(held, "Running").strip() == "true"
    docker("rm -f {container}", container=held)
    proxy.append("  - unapproved.example\n")
    assert proxy.exec("sandbox-proxy-config --reload").returncode == 0
    time.sleep(1)
    assert proxy.status("fake.example") == "403"
    assert proxy.applied() == "", (
        "a reload to the base policy records an empty applied policy"
    )


@pytest.fixture
def fresh_broker(network, request):
    broker = Lifecycle(
        f"{network['run_id']}-proxy-{docker_name(request)}", network["label"]
    )
    broker.start()
    return broker


def test_the_proxy_drains_with_an_open_tunnel(proxy, fresh_broker):
    proxy.write(FAKE)
    proxy.approve()
    proxy.start(broker=fresh_broker)
    connect = (
        "CONNECT fake.example:443 HTTP/1.1\\r\\nHost: fake.example:443\\r\\n\\r\\n"
    )
    tunnel = proxy.client(
        f"(printf '{connect}'; sleep 60) | nc egress-proxy 3128 > /tmp/reply",
        detach=True,
    )
    opened = docker(
        "exec {container} timeout 10 sh -c {script}",
        container=tunnel,
        script='until grep -q "^HTTP/1\\.[01] 200 " /tmp/reply; do sleep 0.1; done',
    )
    assert opened.returncode == 0, "the CONNECT tunnel did not open before the drain"
    # The wrapper escalates to SIGKILL after 5 s; the proxy's exit is measured
    # apart from the time Docker takes to stop the broker.
    drained, status, elapsed = fresh_broker.drain_awaiting(proxy.name, 10)
    assert (drained, status) == (True, 0)
    assert elapsed <= 4


def test_a_detached_process_does_not_keep_the_proxy_alive(proxy, fresh_broker):
    fresh_broker.hold(IMAGE)
    proxy.start(broker=fresh_broker)
    detached = 'trap "" TERM; echo $$ > /tmp/detached.pid; exec sleep 600'
    docker("exec -d {name} setsid sh -c {script}", name=proxy.name, script=detached)
    started = proxy.exec("timeout 10 sh -c {script}", script=DETACHED_STARTED)
    assert started.returncode == 0, "the detached proxy process did not start"
    drained, status, elapsed = fresh_broker.drain_awaiting(proxy.name, 12)
    assert (drained, status) == (True, 0)
    assert elapsed <= 12


def test_the_proxy_exits_after_the_last_agent_leaves(proxy, fresh_broker):
    fresh_broker.hold(IMAGE)
    proxy.start(broker=fresh_broker)
    fresh_broker.release()
    assert wait_status(proxy.name, 15) == 0
